"""Local tests for the WeBridge conversation and transport contracts."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from zipfile import ZipFile
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
TEST_STAGE = os.environ.get('WEBRIDGE_TEST_STAGE') or os.environ.get('WEBRIGE_TEST_STAGE')
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'vendor'))
from acp_client import TurnInterrupted, desktop_launcher, find_harness, workspaces
from conversation import ConversationService, Store, TurnControl, PREVIEW
from webridge import config_for_bridge, start_http
from media_features import choose_sticker, choose_voice, sync_voice
from reply_format import wechat_bubbles


class ArchivePaths(unittest.TestCase):
    """Use native Windows long paths only for the fixture and independent verification."""

    def setUp(self):
        base = Path(tempfile.gettempdir()).resolve()
        if os.name == 'nt':
            base = Path('\\\\?\\' + str(base))
        temp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(temp.cleanup)
        self.disk = Path(temp.name)
        self.root = Path(str(self.disk).removeprefix('\\\\?\\'))
        self.source = self.root / 'GB123.pdf'
        (self.disk / self.source.name).write_bytes(b'fixture')
        self.rule = dict(archiveFolder=str(self.root / 'archive'), archiveRules='标准=GB')
        (self.disk / 'archive').mkdir()

    def archive(self, chat='group-a', name='GB123.pdf'):
        from attachments import archive_attachment
        return archive_attachment(dict(path=str(self.source), name=name), self.root, self.rule, 'local', chat)

    def test_long_target_preserves_categories_deduplication_and_group_isolation(self):
        nested = Path('archive') / ('长文件夹' * 16) / ('文档' * 22)
        directory = self.disk / nested
        directory.mkdir(parents=True)
        self.rule['archiveFolder'] = str(self.root / nested)
        filename = 'GB-' + '中文资料' * 27 + '.pdf'
        self.assertEqual(self.archive(name=filename), 'archived')
        self.assertEqual(self.archive(name='改名.pdf'), 'duplicate')
        self.assertEqual(self.archive(chat='group-b', name=filename), 'archived')
        files = list(directory.glob('*/标准/*/' + filename))
        self.assertEqual(len(files), 2)
        self.assertGreater(len(str(files[0])), 260)
        self.assertTrue(all(f.read_bytes() == b'fixture' for f in files))
        self.assertFalse(list(directory.rglob('*.tmp')))

    def test_long_source_and_configured_root(self):
        deep = Path(*(['深层目录' * 12] * 6))
        (self.disk / deep / 'cache').mkdir(parents=True)
        (self.disk / deep / 'cache' / 'GB123.pdf').write_bytes(b'long source')
        (self.disk / deep / 'files').mkdir()
        self.root = self.root / deep
        self.source = self.root / 'cache' / 'GB123.pdf'
        self.rule['archiveFolder'] = str(self.root / 'files')
        self.assertGreater(len(str(self.root)), 260)
        self.assertEqual(self.archive(), 'archived')
        self.assertEqual(self.archive(), 'duplicate')
        saved, = (self.disk / deep / 'files').glob('*/标准/*/GB123.pdf')
        self.assertEqual(saved.read_bytes(), b'long source')

    def test_invalid_root_and_cache_escape_are_rejected(self):
        for invalid in (str(self.root / 'archive' / '..'), 'relative', r'\\server\share\archive',
                        r'\\?\C:\untrusted', r'\\.\C:\untrusted'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.rule['archiveFolder'] = invalid
                self.archive()
        self.rule['archiveFolder'] = str(self.root / 'archive')
        self.root = self.root / 'archive'
        with self.assertRaises(ValueError):
            self.archive()
        self.assertFalse(list((self.disk / 'archive').iterdir()))

    def test_partial_copy_is_removed_and_retry_works(self):
        nested = Path('archive') / ('年度报告' * 16) / ('资料' * 22)
        directory = self.disk / nested
        directory.mkdir(parents=True)
        self.rule['archiveFolder'] = str(self.root / nested)
        with patch('attachments.shutil.copyfileobj', side_effect=OSError('interrupted')):
            with self.assertRaisesRegex(OSError, 'interrupted'):
                self.archive()
        self.assertFalse([f for f in directory.rglob('*') if f.is_file()])
        self.assertEqual(self.archive(), 'archived')


class HarnessDiscovery(unittest.TestCase):
    def test_session_resume_only_replaces_an_explicitly_missing_session(self):
        from queue import Queue
        from unittest.mock import Mock, call
        from acp_client import AcpClient, Harness, SessionResumeError

        for error, expired in (
            ({'message': 'Session not found: old-session'}, True),
            ({'message': 'Transport error while loading session'}, False),
            ({'message': 'Timeout', 'data': {'code': 'network_error'}}, False),
        ):
            with self.subTest(error=error):
                engine = Harness(self.root, threading.Event(), Mock(), Mock())
                engine.ensure = Mock(return_value=(str(self.root), 'stamp'))
                client = object.__new__(AcpClient)
                client.sequence = 0
                client.frames = Queue()
                client.frames.put({'id': 1, 'error': error})
                client.frames.put({'id': 2, 'result': {'sessionId': 'new-session'}})
                client.control = None
                client.stopping = threading.Event()
                client.write = Mock()
                client.inline_images = True
                client.last_tools = 0
                client.prompt = Mock(return_value='回复')
                client.close = Mock()
                engine.client = client
                context = Mock(return_value='只包含该微信聊天的历史')
                remember = Mock()
                previous = Mock(return_value='old-session')
                if expired:
                    self.assertEqual(engine.execute({}, '', previous, remember, '原消息', context), '回复')
                    remember.assert_called_once_with('stamp', 'new-session')
                    context.assert_called_once_with(new=True)
                    self.assertEqual(client.prompt.call_count, 1)
                    self.assertEqual(client.prompt.call_args.args[0], 'new-session')
                    self.assertEqual(client.write.call_args_list, [
                        call(id=1, method='session/resume',
                             params={'cwd': str(self.root), 'mcpServers': [], 'sessionId': 'old-session'}),
                        call(id=2, method='session/new', params={'cwd': str(self.root), 'mcpServers': []}),
                    ])
                else:
                    with self.assertRaises(SessionResumeError):
                        engine.execute({}, '', previous, remember, '原消息', context)
                    self.assertEqual(client.write.call_count, 1)
                    remember.assert_not_called()
                    client.prompt.assert_not_called()

    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.local = self.root / 'Local AppData'
        self.community = self.root / 'Custom install' / 'DSH Desktop.exe'
        self.community_cli = self.community.parent / 'resources/app/lib/desktop-cli.js'
        self.community_core = self.community.parent / 'resources/app/node_modules/@deepseek-ai/dsh/lib/bin.js'
        for path in (self.community, self.community_cli, self.community_core):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        self.enterContext(patch.dict(os.environ, {'LOCALAPPDATA': str(self.local),
                                                  'ProgramFiles': str(self.root / 'Program Files')}))

    def test_custom_dsh_desktop_uses_its_packaged_cli(self):
        with patch('acp_client.dsh_desktop_shortcuts') as shortcuts:
            self.assertEqual(find_harness(str(self.community)), str(self.community))
        shortcuts.assert_not_called()
        self.assertEqual(desktop_launcher(self.community),
                         [str(self.community), '--expose-internals', str(self.community_cli)])

    def test_unpacked_dsh_uses_node_for_the_nested_sandbox_runner(self):
        from acp_client import harness_command
        runtime = self.root / 'node.exe'
        self.assertEqual(harness_command(self.community, runtime), desktop_launcher(self.community))
        runtime.touch()
        self.assertEqual(harness_command(self.community, runtime),
                         [str(runtime), '--expose-internals', str(self.community_cli)])

    def test_community_shortcut_requires_both_runtime_files(self):
        broken = self.root / 'Incomplete install' / 'DSH Desktop.exe'
        broken.parent.mkdir()
        broken.touch()
        with patch('acp_client.dsh_desktop_shortcuts', return_value=[str(broken), str(self.community)]):
            self.assertEqual(find_harness(), str(self.community))
            self.community_core.unlink()
            self.assertEqual(find_harness(), '')

    def test_official_default_still_uses_its_asar_cli(self):
        official = self.local / 'Programs/DeepSeek Harness/DeepSeek Harness.exe'
        archive = official.parent / 'resources/app.asar'
        archive.parent.mkdir(parents=True)
        archive.touch()
        official.touch()
        with patch('acp_client.dsh_desktop_shortcuts', return_value=[str(self.community)]) as shortcuts:
            self.assertEqual(find_harness(), str(official))
        shortcuts.assert_not_called()
        cli = archive / 'dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js'
        self.assertEqual(desktop_launcher(official), [str(official), '--expose-internals', str(cli)])

    def test_dsh_authentication_errors_distinguish_api_keys_from_desktop_login(self):
        from acp_client import acp_error_message

        key_error = acp_error_message({'message': 'Credential is missing',
                                       'data': {'provider': 'deepseek-official', 'required': 'DEEPSEEK_API_KEY'}})
        self.assertIn('DSH 账号', key_error)
        self.assertIn('API Key', key_error)
        self.assertNotIn('登录状态不可用', key_error)
        self.assertIn('DSH 账号登录状态不可用',
                      acp_error_message({'message': 'Unauthorized', 'data': {'provider': 'deepseek-account'}}))
        self.assertIn('当前模型在 DSH 中不可用',
                      acp_error_message({'message': 'model_unavailable', 'data': {'provider': 'deepseek-account'}}))
        self.assertIn('请检查其运行和网络状态',
                      acp_error_message({'message': 'account is rate limited'}))


class DesktopDraftVerification(unittest.TestCase):
    def test_doubao_can_clear_an_older_owned_draft_after_recording_a_newer_one(self):
        from desktop_client import DesktopApp, draft_fingerprint

        with tempfile.TemporaryDirectory(dir=ROOT) as scratch:
            desktop = DesktopApp(Path(scratch), threading.Event(), None, None, key='doubao')
            first = 'WEBRIDGE-REQUEST-001122aabbcc\n第一条任务'
            second = 'WEBRIDGE-REQUEST-abcdef012345\n第二条任务'
            desktop.drafts.parent.mkdir(parents=True)
            desktop.drafts.write_text(json.dumps(dict(draft_fingerprint(first), submitted=False)), encoding='utf-8')
            self.assertTrue(desktop.remember_draft(second, submitted=True))
            self.assertTrue(desktop.owns_draft(first.replace('\n', '\r\n')))
            self.assertTrue(desktop.saved_draft(second)['submitted'])
            self.assertFalse(desktop.owns_draft(first + '用户手动补写'))
            self.assertNotIn('第一条任务', desktop.drafts.read_text(encoding='utf-8'))

    @unittest.skipUnless(os.name == 'nt', 'Requires Windows COM')
    def test_doubao_initializes_com_in_both_worker_threads(self):
        from concurrent.futures import ThreadPoolExecutor
        import ctypes
        from ctypes import wintypes
        from unittest.mock import Mock

        from acp_client import AcpError
        from desktop_client import DesktopApp
        import uiautomation  # Load the library before creating either worker thread.

        query = ctypes.windll.ole32.CoGetContextToken
        query.argtypes = [ctypes.POINTER(ctypes.c_size_t)]
        query.restype = wintypes.LONG

        def status():
            return query(ctypes.byref(ctypes.c_size_t())) & 0xffffffff

        def connect():
            self.assertEqual(status(), 0)
            raise AcpError('本地测试停止')

        with tempfile.TemporaryDirectory(dir=ROOT) as scratch:
            root = Path(scratch)
            engine = DesktopApp(root, threading.Event(), lambda *args, **kwargs: None, None, key='doubao')
            panel = Mock(connect=Mock(side_effect=connect))

            def read_models():
                self.assertEqual(status(), 0x800401f0)
                self.assertEqual(engine.catalog({'refreshDesktopOptions': True}, '')['message'], '本地测试停止')
                self.assertEqual(status(), 0x800401f0)

            def chat():
                self.assertEqual(status(), 0x800401f0)
                with self.assertRaisesRegex(AcpError, '本地测试停止'):
                    engine.execute({}, '', lambda _: None, lambda *_: None, '测试', lambda **_: '')
                self.assertEqual(status(), 0x800401f0)

            with (
                patch('desktop_client.installed_app', return_value=root / 'Doubao.exe'),
                patch('desktop_client._WRG_GUI_MUTEX_NAME', 'Local\\WebrigeComTest-' + root.name),
                patch('desktop_client.WindowsApp', return_value=panel),
            ):
                for task in (read_models, chat):
                    with ThreadPoolExecutor(max_workers=1) as worker:
                        worker.submit(task).result(timeout=4)
            self.assertEqual(panel.connect.call_count, 2)

    def test_doubao_placeholder_only_counts_as_empty_in_a_marked_editor(self):
        from unittest.mock import Mock
        from acp_client import AcpError
        from desktop_client import WindowsApp

        app = WindowsApp.__new__(WindowsApp)
        app.label, app.uia = '豆包', Mock()
        placeholder = '发消息，或输入 /'
        text = Mock(DocumentRange=Mock(GetText=Mock(return_value=placeholder + '\n')))
        paragraph = Mock(ClassName='is-empty is-editor-empty')
        editor = Mock(ClassName='tiptap ProseMirror', GetChildren=Mock(return_value=[paragraph]))
        editor.GetPattern.side_effect = lambda key: text if key == app.uia.PatternId.TextPattern else None
        self.assertEqual(app.check_empty_draft(editor, lambda _: False), '')

        # Identical text in a nonempty editor is still protected as a draft.
        paragraph.ClassName = ''
        with self.assertRaisesRegex(AcpError, '未发送草稿'):
            app.check_empty_draft(editor, lambda _: False)

    def test_doubao_rechecks_the_draft_after_restoring_focus(self):
        from unittest.mock import Mock
        from acp_client import AcpError
        from desktop_client import WindowsApp

        token = '0aba83e029a1'
        prompt = f'WEBRIDGE-REQUEST-{token}\n合成测试消息'
        for changed in (False, True):
            with self.subTest(changed=changed):
                app = WindowsApp.__new__(WindowsApp)
                app.label, app.uia = '豆包', Mock()
                app.document, app.paste, app.focus = Mock(), Mock(), Mock()
                editor = Mock()
                app.composer = Mock(return_value=(editor, None))
                app.editor_text = Mock(side_effect=['', prompt, prompt + ('用户补充' if changed else ''), prompt])
                app.focused = Mock(side_effect=[False, True, True])
                submit, remember = Mock(return_value=True), Mock(return_value=True)
                if changed:
                    with self.assertRaisesRegex(AcpError, '未核验'):
                        app.stage(prompt, token, (), lambda: True, submit, remember)
                    app.uia.SendKeys.assert_not_called()
                    submit.assert_not_called()
                else:
                    app.stage(prompt, token, (), lambda: True, submit, remember)
                    app.uia.SendKeys.assert_called_once_with('{Enter}', waitTime=0.15)
                    remember.assert_called_with(prompt, submitted=True)
                app.focus.assert_called_once_with(editor)

    def test_doubao_does_not_submit_a_draft_changed_during_final_checks(self):
        from unittest.mock import Mock
        from acp_client import AcpError
        from desktop_client import WindowsApp

        app = WindowsApp.__new__(WindowsApp)
        app.label, app.uia, app.document = '豆包', Mock(), Mock()
        app.composer = Mock(return_value=(Mock(), None))
        app.paste_text = Mock()
        app.focused = Mock(return_value=True)
        token = '001122334455'
        prompt = f'WEBRIDGE-REQUEST-{token}\n自动回复'
        app.editor_text = Mock(side_effect=['', prompt, prompt + '用户补充'])
        with self.assertRaisesRegex(AcpError, '草稿'):
            app.stage(prompt, token, (), lambda: True, lambda: True, Mock(return_value=True))
        app.uia.SendKeys.assert_not_called()

    def test_doubao_records_draft_ownership_before_an_interrupted_paste(self):
        from unittest.mock import Mock
        from desktop_client import WindowsApp

        app = WindowsApp.__new__(WindowsApp)
        app.label, app.uia, app.document = '豆包', Mock(), Mock()
        editor = Mock()
        app.composer = Mock(return_value=(editor, None))
        app.editor_text = Mock(return_value='')
        token = '0aba83e029a1'
        prompt = f'WEBRIDGE-REQUEST-{token}\n本机试聊'
        remember = Mock(return_value=True)

        def interrupt(_editor, _prompt):
            remember.assert_called_once_with(prompt)
            raise TurnInterrupted()

        app.paste = Mock(side_effect=interrupt)
        with self.assertRaises(TurnInterrupted):
            app.stage(prompt, token, (), lambda: True, Mock(), remember)
        app.uia.SendKeys.assert_not_called()


class WeChatSendVerification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Keep native extensions loaded across isolated bridge module imports.
        import wechatauto.uia_driver

    def test_native_provider_rechecks_same_handle_after_a_message(self):
        from importlib import import_module
        from unittest.mock import Mock
        import win32process
        import uiautomation as auto
        bridge = str(ROOT / 'transport-source/bridge')
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules, {'engine': Mock()}):
            native = import_module('native_gui')
            gui = native.NativeWeChatGUI.__new__(native.NativeWeChatGUI)
            gui.main_hwnd, gui.pid, gui._uia = 42, 17, Mock()
            root = Mock(NativeWindowHandle=42, ProcessId=17)
            anchor = Mock(return_value=root)
            with patch.object(win32process, 'GetWindowThreadProcessId', return_value=(1, 17)) as pid, \
                 patch.object(native.uia_boot, 'tree_state', side_effect=['shell', 'ok', 'ok', 'ok']) as inspect, \
                 patch.object(auto, 'ControlFromHandle') as handle, \
                 patch.object(native, 'WeChatUIA', side_effect=lambda hwnd: Mock(hwnd=hwnd, _anchor=anchor)):
                self.assertIsNone(gui._get_uia())
                self.assertIsNone(gui._uia)
                anchor.assert_called_once_with(42)
                uia = gui._get_uia()
                self.assertIs(uia._win, root)
                self.assertIs(inspect.call_args.kwargs['root'], uia._win)
                handle.assert_not_called()
                self.assertIsNot(gui._get_uia(), uia)
                pid.side_effect = [(1, 17), (1, 19)]
                self.assertIsNone(gui._get_uia())
                self.assertIsNone(gui._uia)
                self.assertFalse(gui.calibrate_layout())

    def test_native_provider_waits_only_for_the_bound_window_and_never_trusts_event_alone(self):
        from importlib import import_module
        from unittest.mock import Mock
        import win32process
        import uiautomation as auto
        bridge = str(ROOT / 'transport-source/bridge')
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules, {'engine': Mock()}):
            native = import_module('native_gui')
            gui = native.NativeWeChatGUI.__new__(native.NativeWeChatGUI)
            gui.main_hwnd, gui.pid, gui._uia = 42, 17, Mock()
            with patch.object(win32process, 'GetWindowThreadProcessId', return_value=(1,17)) as pid, \
                    patch.object(native.uia_boot, 'tree_state', return_value='shell'), \
                    patch.object(native, 'wait_for_provider', return_value=False) as provider, \
                    patch.object(native, 'WeChatUIA') as driver:
                driver.return_value._anchor.return_value = Mock(NativeWindowHandle=42, ProcessId=17)
                self.assertIsNone(gui._get_uia(refresh=True))
                self.assertIsNone(gui._get_uia(refresh=True))
                provider.assert_called_once()
                gui._last_provider_request = None
                def switch(*args):
                    pid.return_value = (1, 99)
                    return True
                provider.side_effect = switch
                self.assertIsNone(gui._get_uia(refresh=True))
                self.assertIsNone(gui._uia)

    def test_native_warmup_excludes_wrong_account_and_keeps_controls_on_the_owning_thread(self):
        from contextlib import nullcontext
        from importlib import import_module
        from unittest.mock import Mock
        import uiautomation as auto
        bridge = str(ROOT / 'transport-source/bridge')
        engine = Mock(WEBRIGE_NATIVE_UIA=True, SEND_STATE={})
        runtime = Mock(ACCOUNT={'verified': True, 'pid':17,'hwnd':42},
                       gui_lock=threading.RLock(), UIA_CACHE={'u':Mock()}, gui=None)
        runtime.foreground_is_moments.return_value = False
        gui = runtime.new_window_driver.return_value
        gui.main_hwnd, gui.pid = 42,17
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules, {'engine': engine}), \
                patch.object(auto,'UIAutomationInitializerInThread',return_value=nullcontext()):
            loop = import_module('loop_mixin')
            with patch.object(loop,'G',engine):
                runtime.account_send_allowed.return_value = False
                loop.LoopMixin.warmup_native_chat(runtime)
                runtime.new_window_driver.assert_not_called()
                runtime.account_send_allowed.return_value = True
                gui._get_uia.return_value._win.NativeWindowHandle = 99
                loop.LoopMixin.warmup_native_chat(runtime)
                runtime.uia_activity.set.assert_not_called()
                gui._get_uia.return_value._win.NativeWindowHandle = 42
                loop.LoopMixin.warmup_native_chat(runtime)
                runtime.uia_activity.set.assert_called_once()
                self.assertIsNone(gui._uia)
                self.assertIsNone(runtime.UIA_CACHE['u'])
                gui.last_uia_state = 'shell'
                gui._get_uia.side_effect = [None, gui._get_uia.return_value]
                gui.wake_chat_controls.side_effect = lambda allowed: allowed()
                loop.LoopMixin.warmup_native_chat(runtime)
                gui.wake_chat_controls.assert_called_once()
                self.assertEqual(runtime.uia_activity.set.call_count, 2)

    def test_chat_wake_requires_one_account_and_only_toggles_back_after_hiding(self):
        from importlib import import_module
        from unittest.mock import Mock
        import win32api, win32gui, win32process
        bridge = str(ROOT / 'transport-source/bridge')
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules, {'engine': Mock()}):
            native = import_module('native_gui')
            boot = native.uia_boot
            gui = native.NativeWeChatGUI.__new__(native.NativeWeChatGUI)
            gui.main_hwnd, gui.pid, gui.last_uia_state = 42, 17, 'shell'
            allowed = Mock(return_value=True)
            with patch.object(win32gui, 'IsWindow', return_value=True), \
                    patch.object(win32gui, 'GetForegroundWindow', return_value=42) as foreground, \
                    patch.object(win32process, 'GetWindowThreadProcessId', return_value=(1,17)), \
                    patch.object(win32api, 'GetAsyncKeyState', return_value=0) as key, \
                    patch.object(boot, 'low_integrity', return_value=False), \
                    patch.object(boot, '_iter_windows', return_value=[{'hwnd':42}]), \
                    patch.object(boot, 'account_window_candidates', return_value=[(42,17),(81,55)]) as accounts, \
                    patch.object(boot,'_send_hotkey', return_value=True) as toggle, \
                    patch.object(boot,'_wechat_hidden',side_effect=lambda _: toggle.call_count == 1), \
                    patch.object(boot,'tree_state',side_effect=lambda *a,**kw: 'ok' if toggle.call_count == 2 else 'shell'):
                self.assertFalse(gui.wake_chat_controls(allowed))
                accounts.return_value = [(42,17)]
                foreground.return_value = 87
                self.assertFalse(gui.wake_chat_controls(allowed))
                foreground.return_value = 42
                key.return_value = 0x8000
                self.assertFalse(gui.wake_chat_controls(allowed))
                key.return_value = 0
                self.assertFalse(gui.wake_chat_controls(lambda: False))
                toggle.assert_not_called()
                self.assertTrue(gui.wake_chat_controls(allowed))
                self.assertEqual(toggle.call_count, 2)
                self.assertFalse(gui.wake_chat_controls(allowed))
                self.assertEqual(toggle.call_count, 2)

    def test_native_watch_only_wakes_for_the_verified_window_and_can_fall_back_to_a_timeout(self):
        from contextlib import contextmanager
        from importlib import import_module
        from unittest.mock import Mock
        import uiautomation as auto
        import win32process
        bridge = str(ROOT / 'transport-source/bridge')
        activity = threading.Event()
        root = Mock(NativeWindowHandle=42, ProcessId=17)
        account = {'hwnd': 42, 'pid': 17, 'verified': True}
        seen = []

        @contextmanager
        def watch(element, callback):
            seen.append(element)
            callback.set()
            yield True
            seen.append('removed')

        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules, {'engine': Mock()}):
            native = import_module('native_gui')
            with patch.object(win32process, 'GetWindowThreadProcessId', return_value=(1,17)), \
                    patch.object(auto, 'ControlFromHandle', return_value=root), \
                    patch.object(native, 'provider_events', watch):
                def wait():
                    return native.wait_for_chat_activity((42,17), account, activity, timeout=0)
                account['verified'] = False
                self.assertFalse(wait())
                account['verified'] = True
                root.ProcessId = 29
                self.assertFalse(wait())
                root.ProcessId = 17
                self.assertTrue(wait())
                self.assertTrue(wait())
                self.assertEqual(seen, [root, 'removed'])
                activity.clear()
                with patch.object(auto, 'ControlFromHandle', side_effect=OSError()):
                    self.assertFalse(wait())

    def test_chat_activity_wakes_a_cold_heartbeat_without_waiting_twenty_seconds(self):
        from importlib import import_module
        from unittest.mock import Mock
        bridge = str(ROOT / 'transport-source/bridge')
        engine = Mock(WEBRIGE_NATIVE_UIA=True, WEBRIGE_REQUIRE_WINDOW_OWNERSHIP=True, SEND_STATE={})
        engine.uia_boot.tree_state.side_effect = ['shell', 'ok']
        runtime = Mock(bot_url='http://localhost/webhook/wechat', ACCOUNT={'verified': True, 'hwnd': 42, 'pid': 17})
        runtime.uia_activity = threading.Event()
        runtime.uia_activity.set()
        runtime.foreground_is_moments.return_value = False
        runtime.selected_window_ready.return_value = runtime.wechat_window_alive.return_value = True
        engine.time.sleep.side_effect = [None, StopIteration()]
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules, {'engine': engine}):
            loop = import_module('loop_mixin')
            with patch.object(loop, 'G', engine), self.assertRaises(StopIteration):
                loop.LoopMixin.bridge_heartbeat(runtime)
        self.assertEqual([call.kwargs['json']['uia'] for call in engine.LOCAL_HTTP.post.call_args_list], [False, True])
        self.assertFalse(runtime.uia_activity.is_set())
        self.assertEqual(engine.time.sleep.call_args_list[0].args, (0.25,))

    def test_zstd_mentions_prefer_account_ids_and_only_fall_back_at_start(self):
        from importlib import import_module
        from unittest.mock import Mock
        import zstandard

        bridge = str(ROOT / 'transport-source/bridge')
        with patch.object(sys, 'path', [bridge, *sys.path]):
            metadata = import_module('mention_meta')
            db = Mock()
            message = {'shard': 'message_0', 'local_id': 1}
            compressor = zstandard.ZstdCompressor(write_content_size=False)

            def check(xml, text, encoding='utf-8'):
                db._run_msg_query.return_value = [{'shard': 'message_0', 'source': compressor.compress(xml.encode(encoding))}]
                return metadata.group_addressed(db, 'group@chatroom', message, text, {'wxid_self'}, lambda: ['机器人'])

            self.assertTrue(check('<atuserlist>wxid_self</atuserlist>', '@群昵称 你好'))
            self.assertTrue(check('<atuserlist>wxid_self</atuserlist>', '@群昵称 你好', 'utf-16-le'))
            self.assertTrue(check(' ' * 10_000 + '<atuserlist>wxid_self</atuserlist>', '@群昵称 你好'))
            self.assertFalse(check('<atuserlist>wxid_self</atuserlist>' + ' ' * (4 * 1024 * 1024), '@群昵称 你好'))
            self.assertFalse(check('<atuserlist>wxid_other</atuserlist>', '@机器人 你好'))
            self.assertFalse(check('<atuserlist></atuserlist>', '@机器人 你好'))
            self.assertTrue(check('<msgsource/>', '＠机器人 你好'))
            self.assertFalse(check('<msgsource/>', '有人提到 @机器人 你好'))
            self.assertFalse(check('<msgsource/>', '@机器人甲 你好'))

    def test_newly_discovered_conversation_keeps_first_live_message(self):
        from importlib import import_module
        from unittest.mock import Mock

        bridge = str(ROOT / 'transport-source/bridge')
        chat = 'new@chatroom'
        with patch.object(sys, 'path', [bridge, *sys.path]):
            listener_module = import_module('live_listener')
            db = Mock()
            db.get_sessions.side_effect = [[], [{'username': chat}], [{'username': chat}]]
            db._run_msg_query.side_effect = lambda user, build: build([])
            db._shard_rows.return_value = [{'sort_seq': 9001}]
            message = {'sort_seq': 9001}
            db.get_new_messages.side_effect = [[message], []]
            listener = listener_module.LiveListener(db, 7, watermark_file='')
            listener.add_all(Mock())
            with patch.object(listener, '_dispatch') as dispatch:
                listener._poll_once()
                listener._poll_once()
            db._run_msg_query.assert_called_once()
            self.assertEqual([call.kwargs['since_seq'] for call in db.get_new_messages.call_args_list], [9000, 9001])
            dispatch.assert_called_once_with(chat, [message])

    def test_verified_uia_accepts_narrow_editor_but_not_generic_search_or_shell(self):
        from types import SimpleNamespace
        from importlib import import_module
        bridge = str(ROOT / 'transport-source/bridge')
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules):
            boot = import_module('uia_boot')
            def check(aid, kind='EditControl'):
                return boot.chat_control(SimpleNamespace(ClassName='Qt', AutomationId=aid, ControlTypeName=kind))
            self.assertTrue(check('MainView.chat_input_field'))
            self.assertTrue(check('MainView.session_list', 'ListControl'))
            self.assertFalse(check('chat_input_field', 'TextControl'))
            self.assertFalse(check('search_box'))
            self.assertFalse(check('another_chat_input_field'))
            self.assertFalse(check(''))

    def test_native_heartbeat_checks_controls_on_the_verified_window(self):
        from importlib import import_module
        from unittest.mock import Mock

        bridge = str(ROOT / 'transport-source/bridge')
        engine = Mock(WEBRIGE_NATIVE_UIA=True, WEBRIGE_REQUIRE_WINDOW_OWNERSHIP=True, SEND_STATE={})
        engine.uia_boot.tree_state.side_effect = ['ok', 'shell']
        runtime = Mock(bot_url='http://localhost/webhook/wechat',
                       ACCOUNT={'verified': True, 'hwnd': 42, 'pid': 17})
        runtime.foreground_is_moments.side_effect = [False, True, True, False]
        runtime.selected_window_ready.return_value = True
        runtime.wechat_window_alive.return_value = True
        ticks = iter(range(4))

        def next_tick(_):
            tick = next(ticks)
            if tick == 1:
                runtime.ACCOUNT.update(hwnd=44, pid=19)
            if tick == 3:
                raise StopIteration

        engine.time.sleep.side_effect = next_tick
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules, {'engine': engine}):
            loop = import_module('loop_mixin')
            with patch.object(loop, 'G', engine), self.assertRaises(StopIteration):
                loop.LoopMixin.bridge_heartbeat(runtime)
        payloads = [request.kwargs['json'] for request in engine.LOCAL_HTTP.post.call_args_list]
        self.assertEqual([(row['wechat_pid'], row['uia']) for row in payloads],
                         [(17, True), (17, True), (19, False), (19, False)])
        self.assertEqual([probe.args[0] for probe in engine.uia_boot.tree_state.call_args_list], [42, 44])

    def test_provider_search_reads_each_new_window_and_falls_back_for_old_controls(self):
        from importlib import import_module
        from types import SimpleNamespace
        from unittest.mock import Mock
        import uiautomation as auto
        from uiautomation.uiautomation import _AutomationClient
        bridge = str(ROOT / 'transport-source/bridge')
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules, {'engine': Mock()}):
            sender = import_module('sender_mixin')
            first, second = Mock(ClassName='main', ProcessId=17), Mock(ClassName='main', ProcessId=17)
            first.Element.FindAll.return_value.Length = 1
            second.Element.FindAll.side_effect = NotImplementedError()
            editor = Mock(ProcessId=17, ClassName='Edit', ControlTypeName='EditControl',
                          AutomationId='MainView.chat_input_field')
            upstream = SimpleNamespace(_win=first, _chat_input=Mock(return_value=editor))
            with patch.object(_AutomationClient, 'instance'), patch.object(auto.Control, 'CreateControlFromElement', return_value=editor):
                driver = sender.native_send_driver(upstream)
                self.assertIs(driver._chat_input(), editor)
                upstream._chat_input.assert_not_called()
                driver._win = second
                self.assertIs(driver._chat_input(), editor)
                upstream._chat_input.assert_called_once_with(second)
                editor.AutomationId = 'search_field'
                self.assertIsNone(driver._chat_input())
                self.assertIs(upstream._win, first)

    def test_direct_uia_query_matches_dotted_editor_and_session_without_history_walk(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        import uiautomation as auto
        from uiautomation.uiautomation import _AutomationClient
        import uia_boot
        from chat_controls import read_controls

        root = Mock(NativeWindowHandle=42, ProcessId=12, ClassName='mmui::MainWindow')
        root.Element.FindFirst.return_value = None
        def element(aid, name='EditControl', pid=12):
            return SimpleNamespace(ProcessId=pid, ClassName='Qt', AutomationId=aid, ControlTypeName=name)
        def inspect(*controls, pid=12):
            root.Element.FindAll.return_value = SimpleNamespace(Length=len(controls), GetElement=controls.__getitem__)
            return uia_boot.tree_state(42, account_window=True, verified=True, pid=pid, root=root)
        editor = element('MainView.room.chat_input_field')
        search = element('MainView.search')
        with patch.object(_AutomationClient, 'instance'), patch.object(auto.Control, 'CreateControlFromElement',
                side_effect=lambda e: e), patch.object(uia_boot, '_ensure_com', return_value=True):
            self.assertEqual(inspect(search, editor), 'ok')
            self.assertIs(read_controls(root, editor_only=True)[0], editor)
            self.assertEqual(inspect(element('MainView.session_list', 'ListControl')), 'ok')
            self.assertIsNone(read_controls(root, editor_only=True)[0])
            self.assertEqual(inspect(search, element('chat_input_field', pid=90)), 'shell')
            self.assertEqual(inspect(editor, element('chat_input_field')), 'shell')
            self.assertEqual(inspect(editor, pid=19), 'unreachable')
            root.ClassName = 'mmui::LoginWindow'
            self.assertEqual(inspect(editor), 'login')
            root.GetChildren.assert_not_called()

    def test_cached_window_and_editor_are_never_reused_if_reacquisition_fails(self):
        from importlib import import_module
        from unittest.mock import Mock
        import win32process
        bridge = str(ROOT / 'transport-source/bridge')
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules, {'engine': Mock()}):
            native = import_module('native_gui')
            gui = native.NativeWeChatGUI.__new__(native.NativeWeChatGUI)
            gui.main_hwnd, gui.pid = 42, 17
            root = Mock(NativeWindowHandle=42, ProcessId=17)
            with patch.object(win32process, 'GetWindowThreadProcessId',return_value=(1,17)), \
                    patch.object(native.uia_boot, 'tree_state',return_value='ok') as check, \
                    patch.object(native, 'WeChatUIA') as driver:
                anchor = driver.return_value._anchor
                anchor.side_effect = [root, None, OSError(), Mock(NativeWindowHandle=42,ProcessId=18),
                                      Mock(NativeWindowHandle=43,ProcessId=17)]
                self.assertIs(gui._get_uia()._win, root)
                for _ in range(4):
                    gui._uia = Mock()
                    self.assertIsNone(gui._get_uia(refresh=True))
                    self.assertIsNone(gui._uia)
                check.assert_called_once()

    def test_visible_login_and_another_hidden_account_cannot_claim_the_selected_account(self):
        from account_binding import owned_windows
        from unittest.mock import Mock
        boot = Mock()
        boot._iter_windows.return_value = [dict(hwnd=1,process_name='weixin.exe',foreground=True),
                                           dict(hwnd=2,process_name='weixin.exe',foreground=False)]
        boot.account_window_candidates.return_value = [(1,100),(2,200)]
        boot.is_login_window.side_effect = lambda h,p: h==1
        results, why = owned_windows(boot, lambda p: False)
        self.assertEqual(results, [])
        self.assertIn('登录页', why)
        self.assertEqual(owned_windows(boot, lambda p: p==200), ([(2,200)], ''))
        boot.account_window_candidates.return_value = [(1,200),(2,200)]
        match = Mock(return_value=True)
        self.assertEqual(owned_windows(boot, match), ([(2,200)], ''))
        match.assert_called_once_with(200)
        self.assertIn('无法核验', owned_windows(boot, lambda p: None)[1])

    def test_uia_check_can_run_without_a_bridge_and_does_not_follow_another_account(self):
        import diagnostics
        from types import SimpleNamespace
        with patch.object(diagnostics, '_hidden', return_value=SimpleNamespace(stdout='{"ok":true}')) as run:
            self.assertTrue(diagnostics.run_uia({}, 'test')['ok'])
            self.assertEqual(run.call_args.args[0][-4:], ['0', 'test', '', '0'])
            health = {'windowVerified':True,'windowHandle':42,'accountDir':'test','wechatPid':17}
            self.assertTrue(diagnostics.run_uia(health, 'test')['ok'])
            self.assertEqual(run.call_args.args[0][-4:], ['42', 'test', '', '17'])
            self.assertFalse(diagnostics.run_uia(health,'other')['ok'])
            self.assertFalse(diagnostics.run_uia({},'')['ok'])
            self.assertEqual(run.call_count, 2)

    def test_standalone_probe_distinguishes_list_from_editor_and_rejects_replaced_hwnd(self):
        from types import SimpleNamespace
        import diagnostics
        import uia_boot, win32gui, win32process, psutil, ctypes
        from unittest.mock import Mock
        import uiautomation as auto
        from uiautomation.uiautomation import _AutomationClient

        root = Mock(NativeWindowHandle=42, ProcessId=17, ClassName='mmui::MainWindow')
        def evidence(controls):
            root.Element.FindAll.return_value = SimpleNamespace(Length=len(controls), GetElement=controls.__getitem__)
            return diagnostics.uia_probe(0, 'test')
        sessions = SimpleNamespace(ProcessId=17, ClassName='mmui::ChatSessionList')
        editor = SimpleNamespace(ProcessId=17, ClassName='TextEdit', ControlTypeName='EditControl',
                                 AutomationId='chat_input_field')
        with patch('account_binding.owned_windows',return_value=([(42,17)], '')), \
                patch('account_binding.database_owner', return_value=True), \
                patch.object(psutil,'Process') as process, \
                patch.object(win32gui, 'IsWindow', return_value=True), \
                patch.object(win32process,'GetWindowThreadProcessId', return_value=(1,17)) as pid, \
                patch.object(ctypes.windll.user32, 'IsHungAppWindow',return_value=False), \
                patch.object(uia_boot,'_ensure_com',return_value=True), \
                patch.object(uia_boot,'is_wechat_account_window',return_value=True), \
                patch.object(_AutomationClient,'instance'), \
                patch.object(auto,'ControlFromHandle',return_value=root), \
                patch.object(auto.Control,'CreateControlFromElement',side_effect=lambda c:c):
            process.return_value.name.return_value = 'Weixin.exe'
            result = evidence([sessions])
            self.assertTrue(result['sessionList'])
            self.assertFalse(result['chatEditor'])
            self.assertIn('未找到唯一', result['detail'])
            result = evidence([editor])
            self.assertTrue(result['chatEditor'])
            self.assertFalse(result['sessionList'])
            self.assertEqual(evidence([editor,sessions])['ok'],True)
            pid.side_effect = [(1,17),(1,17),(1,55)]
            self.assertFalse(evidence([editor,sessions])['ok'])

    def test_direct_reader_sends_only_the_current_anchor_to_the_chat_driver(self):
        from importlib import import_module
        from unittest.mock import Mock
        from types import SimpleNamespace
        import uiautomation as auto
        from uiautomation.uiautomation import _AutomationClient
        import win32process
        import uia_boot
        bridge = str(ROOT / 'transport-source/bridge')
        with patch.object(sys,'path',[bridge,*sys.path]), patch.dict(sys.modules,{'engine':Mock()}):
            native = import_module('native_gui')
            sender = import_module('sender_mixin')
            gui = native.NativeWeChatGUI.__new__(native.NativeWeChatGUI)
            gui.main_hwnd, gui.pid = 42,17
            root = Mock(NativeWindowHandle=42, ProcessId=17, ClassName='mmui::MainWindow')
            editor = SimpleNamespace(ProcessId=17, ClassName='Qt', ControlTypeName='EditControl',
                                     AutomationId='MainView.chat_input_field', Name='测试会话')
            root.Element.FindAll.return_value = SimpleNamespace(Length=1, GetElement=lambda _:editor)
            with patch.object(win32process,'GetWindowThreadProcessId',return_value=(1,17)), \
                    patch.object(native.WeChatUIA,'_pid_from_hwnd',return_value=17), \
                    patch.object(auto,'InitializeUIAutomationInCurrentThread'), \
                    patch.object(auto,'SetGlobalSearchTimeout'), \
                    patch.object(uia_boot,'_ensure_com',return_value=True), \
                    patch.object(auto, 'ControlFromHandle', return_value=root) as anchor, \
                    patch.object(auto.Control,'CreateControlFromElement',side_effect=lambda c:c), \
                    patch.object(_AutomationClient,'instance'):
                provider = gui._get_uia(refresh=True)
                self.assertIsNotNone(provider)
                driver = sender.native_send_driver(provider)
                self.assertIs(driver._chat_input(), editor)
                anchor.assert_called_once_with(42)
                root.Element.FindAll.side_effect = OSError('control expired')
                self.assertIsNone(driver._chat_input())
                self.assertIsNone(gui._get_uia(refresh=True))
                self.assertIsNone(gui._uia)

    def test_native_file_delivery_waits_for_controls_and_never_replays_a_paste(self):
        from contextlib import nullcontext
        from importlib import import_module
        from unittest.mock import Mock
        bridge = str(ROOT / 'transport-source/bridge')
        engine = Mock(WEBRIGE_NATIVE_UIA=True, ROOT='root', os=os, SEND_STATE={})
        engine._SendStateScope.side_effect = lambda _: nullcontext()
        engine.resolve_sticker_target.return_value = ('friend', ['测试'])
        engine.sticker_alias_match.side_effect = lambda current, names: current in names
        engine.sticker_result.side_effect = lambda status, reason, **kw: dict(status=status, detail=reason, **kw)
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules, {'engine': engine}):
            files = import_module('sticker_mixin')
            sender = import_module('sender_mixin')
            for scenario in ('shell', 'ready', 'changed', 'uncertain'):
                with self.subTest(scenario=scenario), patch.object(sender, 'native_send_driver', side_effect=lambda u: u):
                    runtime = Mock(ACCOUNT={'hwnd': 42, 'verified': True}, send_lock=threading.Lock(),
                                   gui_lock=threading.Lock(), sticker_draft_quarantine={})
                    runtime.gui.main_hwnd = 42
                    desktop = engine.WindowsDesktop.return_value
                    desktop.foreground.side_effect = lambda hwnd: hwnd == 42
                    uia = Mock()
                    uia.current_chat.return_value = '测试'
                    runtime.gui._get_uia.side_effect = [None] * 4 if scenario == 'shell' else [None, uia]
                    if scenario == 'changed':
                        desktop.foreground.side_effect = [True, True, True, False]
                    engine.guarded_sticker_send.reset_mock()
                    engine.guarded_sticker_send.return_value = {
                        'status': 'unconfirmed' if scenario == 'uncertain' else 'confirmed'}
                    outcome = files.StickerMixin.send_sticker(runtime, 'test.docx', '测试', 'friend', job_id='job',
                                                             attachment_root='root', attachment_validate=Mock())
                    if scenario in ('shell', 'changed'):
                        engine.guarded_sticker_send.assert_not_called()
                        self.assertEqual(outcome['status'], 'failed' if scenario == 'shell' else 'cancelled')
                    else:
                        engine.guarded_sticker_send.assert_called_once()
                        self.assertTrue(engine.guarded_sticker_send.call_args.kwargs['strict_receipt'])
                        self.assertEqual(outcome['status'], 'unconfirmed' if scenario == 'uncertain' else 'confirmed')
                    self.assertEqual('friend' in runtime.sticker_draft_quarantine, scenario == 'uncertain')
                    self.assertTrue(all(c.kwargs.get('refresh') for c in runtime.gui._get_uia.call_args_list))

    def test_wechat_delivery_excludes_visual_and_background_fallbacks(self):
        from webridge import config_for_bridge
        settings = config_for_bridge({}, 'test')['wechat']
        self.assertFalse(settings['backgroundSend'])
        self.assertFalse(settings['keyboardFallback'])
        stage = Path(TEST_STAGE or ROOT / 'stage')
        if TEST_STAGE:
            self.assertFalse((stage / 'bridge/visual_reply.py').exists())
        for module in ('sender_mixin.py', 'sticker_mixin.py'):
            source = (ROOT / 'transport-source/bridge' / module).read_text('utf-8')
            self.assertNotIn('visual_reply', source)

    def test_reply_clipboard_uses_and_releases_a_private_owner_window(self):
        from importlib import import_module
        from types import SimpleNamespace
        from unittest.mock import Mock

        bridge = str(ROOT / 'transport-source/bridge')
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules):
            send_input = import_module('send_input')
            state = {'owner': None, 'sequence': 1}
            original = object()
            pythoncom = SimpleNamespace(OleInitialize=Mock(), OleGetClipboard=Mock(return_value=original),
                                        OleSetClipboard=Mock(), com_error=OSError)
            windows = SimpleNamespace(CreateWindowEx=Mock(return_value=123), DestroyWindow=Mock(), error=OSError)
            uninitialize = Mock()

            def open_clipboard(hwnd):
                state['owner'] = hwnd

            def write_clipboard(_text, _kind):
                if not state['owner']:
                    raise OSError('Clipboard owner required')
                state['sequence'] += 1

            clipboard = SimpleNamespace(GetClipboardSequenceNumber=lambda: state['sequence'],
                                        GetClipboardOwner=lambda: state['owner'],
                                        OpenClipboard=Mock(side_effect=open_clipboard),
                                        CloseClipboard=Mock(side_effect=lambda: state.update(sequence=state['sequence'] + 1)),
                                        EmptyClipboard=Mock(), SetClipboardText=Mock(side_effect=write_clipboard),
                                        CF_UNICODETEXT=13)
            with patch.dict(sys.modules, {
                'pythoncom': pythoncom, 'win32gui': windows, 'win32clipboard': clipboard,
                'win32con': SimpleNamespace(HWND_MESSAGE=-3),
                'ctypes': SimpleNamespace(windll=SimpleNamespace(ole32=SimpleNamespace(OleUninitialize=uninitialize))),
            }):
                with send_input.reply_clipboard('测试正文') as current:
                    self.assertTrue(current())
                    clipboard.OpenClipboard.assert_called_once_with(123)
                pythoncom.OleSetClipboard.assert_called_once_with(original)
                windows.DestroyWindow.assert_called_once_with(123)
                uninitialize.assert_called_once()
                pythoncom.OleSetClipboard.reset_mock()
                with send_input.reply_clipboard('测试正文') as current:
                    state['owner'] = 456
                    self.assertFalse(current())
                pythoncom.OleSetClipboard.assert_not_called()
                # A temporary lock can be retried before any input. A new
                # user copy during that wait must win without being cleared.
                clipboard.EmptyClipboard.reset_mock()
                clipboard.OpenClipboard.reset_mock()
                def busy_once(hwnd):
                    if clipboard.OpenClipboard.call_count == 1:
                        raise OSError('busy')
                    open_clipboard(hwnd)
                clipboard.OpenClipboard.side_effect = busy_once
                with patch.object(send_input.time, 'sleep'):
                    with send_input.reply_clipboard('测试正文') as current:
                        self.assertTrue(current())
                    self.assertEqual(clipboard.OpenClipboard.call_count, 2)
                    clipboard.EmptyClipboard.assert_called_once()
                clipboard.EmptyClipboard.reset_mock()
                clipboard.OpenClipboard.reset_mock()
                with patch.object(send_input.time, 'sleep', side_effect=lambda _: state.update(sequence=900)):
                    with self.assertRaises(send_input.ReplyClipboardError):
                        with send_input.reply_clipboard('测试正文'):
                            self.fail('must not overwrite a newer copy')
                clipboard.EmptyClipboard.assert_not_called()
                clipboard.OpenClipboard.side_effect = OSError('busy')
                clipboard.OpenClipboard.reset_mock()
                with patch.object(send_input.time, 'sleep'):
                    with self.assertRaises(send_input.ReplyClipboardError):
                        with send_input.reply_clipboard('测试正文'):
                            self.fail('must not paste when the clipboard is busy')
                self.assertEqual(clipboard.OpenClipboard.call_count, 4)
                clipboard.EmptyClipboard.assert_not_called()

    def test_native_window_discovery_checks_account_ownership_without_enumerating_dlls(self):
        from importlib import import_module
        from types import SimpleNamespace
        from unittest.mock import Mock

        bridge = str(ROOT / 'transport-source/bridge')
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules):
            module = Mock()
            module._iter_windows.return_value = [
                {'hwnd': 1, 'process_name': 'weixin.exe'},
                {'hwnd': 2, 'process_name': 'weixin.exe'},
                {'hwnd': 3, 'process_name': 'weixin-helper.exe'},
            ]
            module.account_window_candidates.side_effect = lambda _g, _p, handles: [(h, h + 10) for h in handles]
            sys.modules['engine'] = SimpleNamespace(WEBRIGE_NATIVE_UIA=True, uia_boot=module)
            account = import_module('account_mixin')
            runtime = account.AccountMixin()
            runtime.acct = 'test'
            runtime.foreground_is_moments = lambda: False
            runtime._window_account_matches = lambda pid: pid == 12
            with patch('wechatauto.uia_driver.WeChatUIA') as probe:
                _, _, matches = runtime._probe_wechat_windows()
                probe.return_value._wechat_hwnds.assert_not_called()
                probe.return_value._weixin_dll_module.assert_not_called()
            self.assertEqual(matches, [(2, 12)])

    def test_account_file_usage_requires_session_and_independent_database(self):
        from account_binding import database_owner
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            selected = Path(folder) / 'selected'
            other = Path(folder) / 'other'
            for profile in (selected, other):
                for file in ('session/session.db', 'contact/contact.db', 'message/message_0.db'):
                    item = profile / 'db_storage' / file
                    item.parent.mkdir(parents=True, exist_ok=True)
                    item.touch()
            def users(path):
                return {123} if selected in path.parents else {234}
            with patch('account_binding._file_users', side_effect=users):
                self.assertTrue(database_owner(123, selected))
                self.assertFalse(database_owner(234, selected))
                self.assertTrue(database_owner(234, other))
                self.assertFalse(database_owner(345, selected))
            with patch('account_binding._file_users', return_value={123}):
                self.assertIs(database_owner(123, selected), False)
            with patch('account_binding._file_users', side_effect=lambda path: users(path) if path.name=='session.db' else set()):
                self.assertIsNone(database_owner(123, selected))
            with patch('account_binding._file_users', side_effect=OSError):
                self.assertIsNone(database_owner(123, selected))

    def test_restored_window_refreshes_uia_before_input(self):
        from contextlib import nullcontext
        from importlib import import_module
        from types import SimpleNamespace
        from unittest.mock import Mock

        bridge = str(ROOT / 'transport-source/bridge')
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules):
            errors = import_module('send_state')
            engine = SimpleNamespace(
                log=Mock(), log_warn=Mock(), log_error=Mock(), safe_name=str,
                BACKGROUND_SEND=False, WEBRIGE_UIA_ONLY=True, WEBRIGE_NATIVE_UIA=True,
                SEND_STATE={}, time=time, _SendStateScope=lambda _: nullcontext(),
                ChatIdentityError=errors.ChatIdentityError, DraftDirtyError=errors.DraftDirtyError,
            )
            sys.modules['engine'] = engine
            sender = import_module('sender_mixin')
            operation = import_module('send_attempt')

            for restores, has_controls, title in ((True, True, 'ready'), (True, False, ''), (False, False, ''),
                                                   (True, True, 'late'), (True, True, 'wrong'),
                                                   (True, True, 'packaged'), (True, False, 'packaged')):
                with self.subTest(restores=restores, has_controls=has_controls, title=title):
                    runtime = sender.SenderMixin()
                    restored = False
                    engine.WEBRIGE_NATIVE_UIA = title != 'packaged'
                    refreshed = 0
                    uia = Mock(current_chat=Mock(return_value='测试群'), send_text=Mock(return_value=True))
                    uia._chat_input.return_value.GetValuePattern.return_value.Value = ''

                    def get_uia(refresh=False):
                        nonlocal refreshed
                        if restored and (refresh or title == 'packaged'):
                            refreshed += 1
                            if has_controls and (refreshed >= 2 or title == 'packaged'):
                                return uia
                        return None

                    def foreground(callback, *, require_foreground=False):
                        nonlocal restored
                        if not restores:
                            return False
                        self.assertTrue(require_foreground)
                        restored = True
                        return callback()

                    runtime.db = SimpleNamespace(account='account', wxid='me')
                    runtime.fail_streak = {}
                    runtime.gui = SimpleNamespace(_get_uia=Mock(side_effect=get_uia))
                    runtime.gui_lock = threading.RLock()
                    runtime.send_lock = threading.Lock()
                    runtime.UIA_CACHE = {'u': Mock() if title == 'packaged' else None}
                    runtime.chat_paused = runtime.is_self_chat = lambda *_: False
                    runtime.group_is_alive = runtime.account_send_allowed = lambda *_: True
                    runtime.send_policy_allows = runtime.sticker_quarantine_allows = lambda *_: True
                    runtime.wechat_window_alive = lambda: True
                    runtime.aliases_for = lambda _target, name: [name]
                    runtime.ui_chat_name = lambda _target, name: name
                    runtime.bind_gui_window = Mock()
                    runtime._require_chat_identity = Mock()
                    if title in ('late', 'wrong'):
                        runtime.open_cache = {}
                        uia.current_chat.return_value = '其他会话'
                        def open_once(keys):
                            if title == 'late':
                                uia.current_chat.return_value = '测试群'
                            return False
                        uia.open_chat.side_effect = open_once
                        def require_identity(driver, who, keys, where):
                            if driver.current_chat() != who:
                                raise errors.ChatIdentityError('未匹配')
                        runtime._require_chat_identity.side_effect = require_identity
                    runtime.force_send_foreground = foreground
                    runtime.with_window_on_top = Mock(side_effect=AssertionError('extra foreground attempt'))
                    runtime.keyboard_send = runtime.bg_send = Mock(side_effect=AssertionError('unexpected fallback'))
                    runtime.snapshot_win_state = lambda: {'hwnd': 100, 'fg': 100 if restored else 200}
                    runtime.send_verified_uia_text = lambda u, text, who, username, aliases, turn: turn.opaque(
                        'fixture_submit', lambda: u.send_text(text))
                    with patch.object(sender, '_WrgGuiMutex', side_effect=lambda _: nullcontext(SimpleNamespace(handle=1))), patch.object(
                            sender, 'native_send_driver', side_effect=lambda u: u):
                        self.assertEqual(runtime.send_text('测试回复', '测试群', 'test@chatroom'),
                                         has_controls and title != 'wrong')
                    runtime.keyboard_send.assert_not_called()
                    if title == 'packaged' and restores:
                        runtime.gui._get_uia.assert_called_once_with(refresh=False)
                    else:
                        self.assertTrue(all(c.kwargs.get('refresh') for c in runtime.gui._get_uia.call_args_list))
                    if title in ('late', 'wrong'):
                        uia.open_chat.assert_called_once_with(['测试群'])
                        uia.back_to_chat_tab.assert_not_called()
                    if title == 'wrong':
                        uia.send_text.assert_not_called()
                        self.assertEqual(operation.last_result().reason, 'uia_target_unverified')
                        continue
                    if has_controls:
                        uia.send_text.assert_called_once_with('测试回复')
                        runtime._require_chat_identity.assert_called_once()
                    else:
                        uia.send_text.assert_not_called()
                        self.assertEqual(operation.last_result().reason,
                                         'uia_unavailable' if restores else 'uia_foreground_unavailable')

    def test_native_uia_pastes_only_into_the_verified_chat_and_submits_after_readback(self):
        from contextlib import nullcontext
        from importlib import import_module
        from types import SimpleNamespace
        from unittest.mock import Mock, call

        from wechatauto.uia_driver import WeChatUIA

        bridge = str(ROOT / 'transport-source/bridge')
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules):
            errors = import_module('send_state')
            sys.modules['engine'] = SimpleNamespace(time=SimpleNamespace(sleep=Mock()),
                                                   DraftDirtyError=errors.DraftDirtyError)
            sender = import_module('sender_mixin')
            send_input = import_module('send_input')
            operation = import_module('send_attempt')
            text = '测试回包'
            for result in ('match', 'mismatch', 'focus_changed', 'click_focus', 'covered', 'click_ignored', 'draft',
                           'remounted', 'still_missing', 'draft_after_remount'):
                with self.subTest(result=result):
                    runtime = sender.SenderMixin()
                    runtime.ACCOUNT = {'hwnd': 100}
                    runtime.snapshot_win_state = lambda: {'hwnd': 100, 'fg': 100}
                    runtime.account_send_allowed = runtime.send_policy_allows = lambda *_: True
                    runtime._require_chat_identity = Mock()
                    editor = Mock(GetRuntimeId=Mock(return_value=[1]), GetParentControl=Mock(return_value=None))
                    wrong_editor = Mock(GetRuntimeId=Mock(return_value=[2]), GetParentControl=Mock(return_value=None))
                    value = SimpleNamespace(Value='保留草稿' if result in ('draft', 'draft_after_remount') else '')
                    editor.GetValuePattern.return_value = value
                    uia = Mock(_chat_input=Mock(return_value=editor))
                    if result in ('remounted', 'draft_after_remount'):
                        uia._chat_input.side_effect = [None, None, editor]
                    if result == 'still_missing':
                        uia._chat_input.return_value = None
                    needs_click = result in ('click_focus', 'covered', 'click_ignored')
                    focus = wrong_editor if needs_click else editor
                    editor.BoundingRectangle = SimpleNamespace(left=4, top=6, right=24, bottom=34,
                                                               width=lambda: 20, height=lambda: 28)

                    def click(*args, **kwargs):
                        nonlocal focus
                        if result == 'click_focus':
                            focus = editor

                    def keys(pressed, **_):
                        nonlocal focus
                        if pressed == '{Ctrl}v':
                            value.Value = '不同的正文' if result == 'mismatch' else text
                            if result == 'focus_changed':
                                focus = wrong_editor
                    auto = SimpleNamespace(GetFocusedControl=lambda: focus, SendKeys=Mock(side_effect=keys),
                                           Click=Mock(side_effect=click),
                                           ControlFromPoint=lambda x, y: wrong_editor if result == 'covered' else editor)
                    editor.SendKeys.side_effect = auto.SendKeys
                    turn = operation.SendOperation()
                    turn.reserve('uia')
                    with patch.dict(sys.modules, {'uiautomation': auto}), patch.object(
                            send_input, 'reply_clipboard', return_value=nullcontext(lambda: True)):
                        runtime.send_verified_uia_text(uia, text, '测试群', 'test@chatroom', ['测试群'], turn)
                    if result == 'still_missing':
                        self.assertEqual(uia._chat_input.call_count, 4)
                        self.assertEqual(turn.result.reason, 'wechat_editor_unverified')
                        auto.SendKeys.assert_not_called()
                        self.assertFalse(turn.effect_started)
                        continue
                    if result in ('draft', 'draft_after_remount'):
                        self.assertEqual(uia._chat_input.call_count, 1 if result == 'draft' else 3)
                        auto.SendKeys.assert_not_called()
                        self.assertEqual(turn.result.reason, 'wechat_draft_present')
                        self.assertEqual(value.Value, '保留草稿')
                        continue
                    if result in ('covered', 'click_ignored'):
                        auto.SendKeys.assert_not_called()
                        self.assertEqual(turn.result.reason, 'uia_editor_focus_unavailable')
                        self.assertFalse(turn.effect_started)
                    if result in ('click_focus', 'click_ignored'):
                        auto.Click.assert_called_once_with(14, 20, waitTime=0.05)
                    else:
                        auto.Click.assert_not_called()
                    if result in ('covered', 'click_ignored'):
                        continue
                    expected = [call('{Ctrl}v', waitTime=0.05)]
                    if result in ('match', 'click_focus', 'remounted'):
                        expected.append(call('{Enter}', waitTime=0.05))
                    self.assertEqual(auto.SendKeys.call_args_list, expected)
                    self.assertEqual(turn.result.status, 'submitted' if len(expected) == 2 else 'uncertain')


class SessionBindingVerification(unittest.TestCase):
    def test_upgrade_cancels_old_unsent_deliveries_with_unknown_scope(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as scratch:
            filename = Path(scratch) / 'sessions.sqlite3'
            with sqlite3.connect(filename) as old:
                old.execute('CREATE TABLE deliveries (id INTEGER PRIMARY KEY, turn INTEGER, account TEXT, '
                            'chat TEXT, body TEXT, state TEXT, purpose TEXT)')
                old.execute("INSERT INTO deliveries VALUES(1,1,'account','group@chatroom','test','queued','reply')")
                old.execute("INSERT INTO deliveries VALUES(2,1,'account','group@chatroom','','sent','reply')")
            old.close()
            store = Store(filename)
            try:
                self.assertEqual(store.delivery_status(1), 'cancelled')
                self.assertEqual(store.delivery_status(2), 'sent')
            finally:
                store.close()

    @patch('conversation.MESSAGE_SETTLE', 0.0)
    def test_store_migrates_and_scopes_native_bindings_to_each_chat(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as scratch:
            filename = Path(scratch) / 'sessions.sqlite3'
            with sqlite3.connect(filename) as old:
                old.execute('CREATE TABLE bindings (account TEXT, chat TEXT, signature TEXT, session TEXT, PRIMARY KEY(account,chat))')
                old.execute('INSERT INTO bindings VALUES (?,?,?,?)', ('account-a', 'owner-private', 'deepseek:scope', 'previous'))
            old.close()
            store = Store(filename)
            chats = ('owner-private', 'guest-private', 'group-a@chatroom', 'group-b@chatroom', 'group-c@chatroom')
            engines = ('deepseek', 'codex', 'doubao', 'workbuddy')
            try:
                for account in ('account-a', 'account-b'):
                    for chat in chats:
                        store.add(account, chat, 'message-1', 'sender-a', 'hello')
                        row = store.next(account)
                        if account == 'account-a' and chat == 'owner-private':
                            self.assertEqual(store.get_session(row, 'deepseek:scope'), 'previous')
                        for engine in engines:
                            store.keep_session(row, engine + ':scope', ':'.join((account, chat, engine)))
                        store.finish(row, 'ok', 'completed')
            finally:
                store.close()
            store = Store(filename)
            try:
                for account in ('account-a', 'account-b'):
                    for chat in chats:
                        store.add(account, chat, 'message-2', 'sender-b', 'follow up')
                        row = store.next(account)
                        for engine in engines:
                            self.assertEqual(store.get_session(row, engine + ':scope'), ':'.join((account, chat, engine)))
                        store.finish(row, 'ok', 'completed')
                store.forget('account-a', 'group-a@chatroom')
                self.assertIsNone(store.get_session({'account': 'account-a', 'chat': 'group-a@chatroom'}, 'doubao:scope'))
                self.assertEqual(store.get_session({'account': 'account-b', 'chat': 'group-a@chatroom'}, 'doubao:scope'),
                                 'account-b:group-a@chatroom:doubao')
            finally:
                store.close()

    @patch('conversation.MESSAGE_SETTLE', 0.0)
    def test_reconnect_keeps_history_other_engines_and_other_chats(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as scratch:
            root = Path(scratch)
            store = Store(root / 'sessions.sqlite3')
            try:
                settings = root / 'settings.json'
                settings.write_text(json.dumps({
                    'wechatAccount': 'account-a', 'engine': 'doubao',
                    'routes': [{'account': 'account-a', 'id': 'group@chatroom'}],
                }), encoding='utf-8')
                service = ConversationService('test', settings, store, lambda *args, **kwargs: None)
                store.add('account-a', 'group@chatroom', 'message', 'sender', '以前的消息')
                row = store.next('account-a')
                store.add('account-b', row['chat'], 'message', 'sender', '另一个账号')
                same_other_account = store.next('account-b')
                store.add('account-a', 'another-group@chatroom', 'message', 'sender', '另一个群')
                other_chat = store.next('account-a')
                for chat in (row, same_other_account, other_chat):
                    store.keep_session(chat, 'doubao:scope', 'existing-doubao')
                    store.keep_session(chat, 'codex:scope', 'existing-codex')
                control = TurnControl(row['id'], service.turn_lock, ('account-a', row['chat']))
                service.turn_control = control
                reset = {'type': 'reconnect', 'chat': row['chat'], 'account': 'account-a'}
                service.desktop(reset)
                self.assertEqual(store.get_session(row, 'doubao:scope'), 'existing-doubao')
                store.finish(row, '以前的回复', 'completed')
                service.turn_control = None

                service.desktop(reset)
                self.assertIsNone(store.get_session(row, 'doubao:scope'))
                self.assertEqual(store.get_session(row, 'codex:scope'), 'existing-codex')
                self.assertEqual(store.get_session(same_other_account, 'doubao:scope'), 'existing-doubao')
                self.assertEqual(store.get_session(other_chat, 'doubao:scope'), 'existing-doubao')
                self.assertEqual(store.history('account-a', row['chat'])[0]['reply'], '以前的回复')
            finally:
                store.close()

    def test_doubao_restores_a_sidebar_link_by_id_after_its_title_changes(self):
        from unittest.mock import Mock
        from desktop_client import APPS, WindowsApp

        panel = WindowsApp.__new__(WindowsApp)
        panel.label = APPS['doubao'][0]
        panel.document, panel.invoke = Mock(), Mock()
        panel.composer, panel.check_empty_draft = Mock(return_value=(Mock(), None)), Mock()
        unrelated = Mock(AutomationId='conversation_11', IsEnabled=True, IsOffscreen=False,
                         AriaProperties='current=page')
        original = Mock(AutomationId='conversation_22', IsEnabled=True, IsOffscreen=False,
                        AriaProperties='readonly=true;current=page')
        panel.doubao_links = Mock(side_effect=[[unrelated], [unrelated, original], [original], [original]])
        record = {'token': '001122aabbcc', 'target': 'conversation_22', 'task': False}
        with patch('desktop_client.time.sleep'):
            self.assertEqual(panel.restore_session(record, lambda _: False), record)
        panel.invoke.assert_called_once_with(original)

    def test_doubao_expands_collapsed_sidebar_only_when_restoring_other_chat(self):
        from unittest.mock import Mock
        from desktop_client import WindowsApp

        panel = WindowsApp.__new__(WindowsApp)
        panel.label = '豆包'
        panel.document = Mock(return_value='doc')
        panel.document_value = Mock(side_effect=lambda _: 'chrome://doubao-chat/chat/' + current[0])
        current = ['100001']
        expand = Mock(Name='展开侧栏', ControlTypeName='ButtonControl', IsEnabled=True, ClassName='')
        selected = Mock(AutomationId='conversation_100002', IsEnabled=True, IsOffscreen=False)
        panel.doubao_links = Mock(side_effect=lambda *a, **kw: [selected] if visible[0] else [])
        panel.doubao_sidebar = Mock(side_effect=lambda *a, **kw: selected if visible[0] else None)
        panel.controls = Mock(return_value=[expand])
        panel.composer = Mock(return_value=(Mock(), None))
        panel.check_empty_draft = Mock()
        visible = [False]
        def invoke(item):
            if item == expand:
                visible[0] = True
            elif item == selected:
                current[0] = '100002'
        panel.invoke = Mock(side_effect=invoke)
        record = {'token': '001122aabbcc', 'target': 'conversation_100002', 'task': False}
        with patch('desktop_client.time.sleep'):
            self.assertEqual(panel.restore_session(record, lambda _: False), record)
            self.assertEqual(panel.restore_session(record, lambda _: False), record)
        self.assertEqual([call.args[0] for call in panel.invoke.call_args_list], [expand, selected])

    def test_workbuddy_reselects_an_existing_task_and_verifies_its_history(self):
        from unittest.mock import Mock
        from desktop_client import WorkBuddyWindow

        panel = WorkBuddyWindow.__new__(WorkBuddyWindow)
        panel.label, panel.uia = 'WorkBuddy', Mock()
        panel.document = Mock(side_effect=['other', 'original'])
        panel.document_text = Mock(return_value='')
        panel.composer, panel.check_empty_draft = Mock(return_value=(Mock(), None)), Mock()
        entry = Mock(ControlTypeName='TabItemControl', AutomationId='workbuddy-task-tab', IsEnabled=True)
        entry.Name = '原来的任务'
        selection = Mock(IsSelected=True)
        entry.GetPattern.return_value = selection
        panel.find = Mock(side_effect=[[entry], [entry]])
        token = '001122aabbcc'
        panel.texts = Mock(side_effect=[[], [f'WEBRIDGE-RESULT-{token}', '已收到图片', f'WEBRIDGE-DONE-{token}']])
        record = {'token': token, 'target': ['TabItemControl', 'workbuddy-task-tab', '原来的任务'], 'task': True}
        with patch('desktop_client.time.sleep'):
            self.assertEqual(panel.restore_session(record, lambda _: False), record)
        selection.Select.assert_called_once()


class WorkBuddyVerification(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.token = '001122aabbcc'
        self.sid = '11111111-2222-3333-4444-555555555555'
        self.folder = self.root / 'C-Users-test-WorkBuddy-2026-12-22-15-01-02'
        self.folder.mkdir()

    def write(self, prefix='WEBRIDGE', sid=None):
        sid = sid or self.sid
        request = f'<user_query>{prefix}-REQUEST-{self.token}\n本轮</user_query>'
        result = f'{prefix}-RESULT-{self.token}\n回答\n{prefix}-DONE-{self.token}'
        rows = [
            dict(type='message', role='user', content=[dict(type='input_text', text='context\n' + request)]),
            dict(type='ai-title', aiTitle='找回任务'),
            dict(type='message', role='assistant', content=[dict(type='output_text', text=result)])]
        path = self.folder / (sid + '.jsonl')
        path.write_text(''.join(json.dumps(dict(r, sessionId=sid)) + '\n' for r in rows), encoding='utf-8')
        return path

    def test_workbuddy_reads_only_the_exact_native_turn_and_legacy_prefix(self):
        from desktop_client import workbuddy_turn
        for prefix in ('WEBRIDGE', 'WEBRIGE'):
            path = self.write(prefix)
            native = workbuddy_turn(self.token, projects=self.root)
            self.assertEqual(native, dict(id=self.sid, title='找回任务', answer='回答'))
            self.assertFalse(workbuddy_turn('000000000000', projects=self.root))
            self.assertFalse(workbuddy_turn(self.token, since=path.stat().st_mtime+10, projects=self.root))
            self.assertFalse(workbuddy_turn(self.token, '../bad', projects=self.root))

    def test_workbuddy_refuses_ambiguous_or_superseded_history(self):
        from desktop_client import workbuddy_turn
        path = self.write()
        self.write(sid='aaaaaaaa-2222-3333-4444-555555555555')
        self.assertIsNone(workbuddy_turn(self.token, projects=self.root))
        self.assertTrue(workbuddy_turn(self.token, self.sid, projects=self.root))
        with path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(dict(type='message', role='user', sessionId=self.sid, content=[
                dict(type='input_text', text='<user_query>another task</user_query>')])) + '\n')
        self.assertIsNone(workbuddy_turn(self.token, self.sid, projects=self.root))

    def test_workbuddy_rejects_quoted_requests_and_non_assistant_output(self):
        from desktop_client import workbuddy_turn
        for before, after in (('<user_query>', '<user_query>quote '), (self.sid, 'wrong')):
            path = self.write()
            path.write_text(path.read_text(encoding='utf8').replace(before, after), encoding='utf8')
            self.assertIsNone(workbuddy_turn(self.token, projects=self.root))
        path = self.write()
        path.write_text(path.read_text(encoding='utf8').replace('assistant', 'tool'), encoding='utf8')
        self.assertFalse(workbuddy_turn(self.token, projects=self.root)['answer'])

    def test_workbuddy_keeps_the_title_when_the_session_outgrows_the_tail(self):
        from desktop_client import workbuddy_turn
        path = self.write()
        data = path.read_bytes()
        path.write_bytes(data + b' ' * 1100000 + b'\n' + data.splitlines()[0] + b'\n' + data.splitlines()[2])
        native = workbuddy_turn(self.token, self.sid, projects=self.root)
        self.assertEqual(native, dict(id=self.sid, title='找回任务', answer='回答'))

    def test_workbuddy_selects_a_recent_button_but_only_accepts_verified_history(self):
        from unittest.mock import Mock
        from desktop_client import WorkBuddyWindow
        record = {'token': self.token, 'target': None, 'task': True}
        for valid, duplicate in ((True, False), (False, False), (True, True)):
            with self.subTest(valid=valid, duplicate=duplicate):
                panel = object.__new__(WorkBuddyWindow)
                panel.label, panel.uia = 'WorkBuddy', Mock()
                panel.document = Mock(return_value='doc')
                panel.composer = Mock(return_value=('editor', None))
                panel.check_empty_draft = Mock()
                panel.session_target = Mock(return_value=None)
                button = Mock(ControlTypeName='ButtonControl', Name='找回任务 1 分钟前',
                              IsEnabled=True, IsOffscreen=False)
                button.GetPattern.return_value = None
                panel.recent_tasks = Mock(return_value='recent')
                def controls(root, *args, **kwargs):
                    if root == 'recent':
                        return [button, button] if duplicate else [button]
                    if root == button:
                        return [Mock(ControlTypeName='TextControl', Name='找回任务')]
                    return []
                panel.controls = controls
                panel.invoke = Mock()
                reply = f'WEBRIDGE-RESULT-{self.token}\n回答\nWEBRIDGE-DONE-{self.token}'
                panel.document_text = lambda doc: reply if valid and panel.invoke.called else ''
                with patch('desktop_client.time.sleep'), \
                     patch('desktop_client.workbuddy_turn', return_value=dict(id=self.sid, title='找回任务')):
                    restored = panel.restore_session(record, lambda _: False)
                self.assertEqual(bool(restored), valid and not duplicate)
                self.assertEqual(panel.invoke.call_count, int(not duplicate))
                if restored:
                    self.assertEqual(restored['workbuddyId'], self.sid)

    def test_workbuddy_native_reply_binds_id_when_page_disappears(self):
        from unittest.mock import Mock
        from desktop_client import DesktopApp
        client = DesktopApp(self.root, threading.Event(), Mock(), None, key='workbuddy')
        panel = Mock(clipboard_restore_failed=False)
        panel.document.side_effect = ['blank', AssertionError('should not need the window after reply')]
        remember = Mock()
        history = Mock(return_value={'id': self.sid, 'title': '任务', 'answer': '本轮回复'})
        with (patch('desktop_client.WorkBuddyWindow', return_value=panel),
              patch('desktop_client.installed_app', return_value=self.root/'WorkBuddy.exe'),
              patch('desktop_client._wrg_acquire_gui', return_value=1),
              patch('desktop_client._wrg_release_gui'), patch('desktop_client.workbuddy_turn', history),
              patch('desktop_client.time.sleep')):
            result = client.execute({}, '', lambda _: None, remember, '测试', lambda **_: '')
        self.assertEqual(result, '本轮回复')
        saved = json.loads(remember.call_args.args[1])
        self.assertEqual(saved['workbuddyId'], self.sid)
        self.assertEqual(history.call_args.args[0], saved['token'])
        panel.stage.assert_called_once()

    def test_workbuddy_draft_scroll_keeps_verified_turn_but_not_hidden_other_task(self):
        from unittest.mock import Mock
        from desktop_client import WorkBuddyWindow
        panel = object.__new__(WorkBuddyWindow)
        panel.label = 'WorkBuddy'
        start, end = 'WEBRIDGE-RESULT-' + self.token, 'WEBRIDGE-DONE-' + self.token
        panel.composer = Mock(return_value=('editor', None))
        panel.editor_text = Mock(return_value='本轮附件提示')
        panel.texts = lambda doc, include_offscreen=False: [start, '上一轮回复', end] if include_offscreen else [end]
        panel.document_text = Mock(return_value=f'标题 {start}\n上一轮回复\n{end} 新草稿')
        rec = dict(token=self.token)
        self.assertTrue(panel.session_is_current('doc', rec))
        panel.editor_text.return_value = start + '\n上一轮回复\n' + end
        self.assertFalse(panel.session_is_current('doc', rec))
        panel.editor_text.return_value = '普通草稿'
        for other in ('其他任务', f'首行 {start}，末行 {end}，不要复述。'):
            panel.document_text.return_value = other
            self.assertFalse(panel.session_is_current('doc', rec))

    def test_workbuddy_empty_editor_exposes_hint_in_value_without_needing_cleanup(self):
        from unittest.mock import Mock
        from desktop_client import WorkBuddyWindow, AcpError
        panel = WorkBuddyWindow.__new__(WorkBuddyWindow)
        panel.label = 'WorkBuddy'
        panel.uia, panel.focus = Mock(), Mock()
        editor, scope = Mock(ClassName=''), Mock()
        pattern = editor.GetPattern.return_value
        button = Mock(ControlTypeName='ButtonControl', Name='发送', IsEnabled=False)
        panel._composer_cache = (editor, scope, [1])
        owner = Mock(return_value=False)
        for hint in (panel.work_hint, panel.quick_hint, '输入消息...'):
            label = Mock(ControlTypeName='TextControl', Name=hint)
            panel.controls = lambda root, *a, **kw: [button] if root is scope else [label]
            for newline in ('\n', '\r\n'):
                pattern.Value = '\ufeff' + newline + hint
                self.assertEqual(panel.check_empty_draft(editor, owner), '')
                self.assertEqual(pattern.Value, '\ufeff' + newline + hint)
            owner.assert_not_called()
        for raw, enabled, label_visible in (
                (panel.work_hint, False, True),
                ('\ufeff\n' + panel.work_hint, True, True),
                ('\ufeff\n' + panel.work_hint, False, False),
                ('\ufeff\n' + panel.work_hint + '多一个字', False, True),
                ('\ufeff\n我', False, True)):
            pattern.Value, button.IsEnabled = raw, enabled
            label.Name = panel.work_hint if label_visible else ''
            with self.assertRaisesRegex(AcpError, '未发送草稿'):
                panel.check_empty_draft(editor, owner)
            self.assertEqual(pattern.Value, raw)
        panel.focus.assert_not_called()
        pattern.SetValue.assert_not_called()
        panel.uia.SendKeys.assert_not_called()

    def test_workbuddy_clears_only_its_exact_draft_on_pre_submit_failure(self):
        from unittest.mock import Mock
        from desktop_client import WorkBuddyWindow
        from acp_client import AcpError
        prompt = 'WEBRIDGE-REQUEST-' + self.token + '\n本轮测试输入'
        for modified in (False, True):
            panel = object.__new__(WorkBuddyWindow)
            panel.document, panel.invoke = Mock(), Mock()
            panel.composer = Mock(return_value=(Mock(), Mock()))
            panel.focused = Mock(return_value=True)
            panel.editor_text = Mock(side_effect=['', prompt, prompt + ('手动编辑' if modified else '')])
            panel.check_empty_draft = Mock()
            panel.paste_text = Mock()
            panel.send_button = Mock(return_value=Mock(IsEnabled=True))
            with self.assertRaisesRegex(AcpError, '对话变化'):
                panel.stage(prompt, self.token, (), lambda: True, Mock(side_effect=AcpError('对话变化')), Mock())
            self.assertEqual(panel.check_empty_draft.call_count, int(not modified))
            panel.invoke.assert_not_called()

    def test_workbuddy_file_never_replaces_an_attachment_or_joins_other_senders(self):
        store = Store(self.root / 'queue.sqlite3')
        self.addCleanup(store.close)
        file = dict(sender='owner', mergeable=True, attachment={'name':'sample.apk.1'}, attachment_kind='file',
                    file_status='ready')
        for chat, prior, text in [('other', dict(sender='different', mergeable=True), '看看文件'),
                                  ('duplicate', file, '看看文件'), ('unrelated', dict(sender='owner', mergeable=True), '你好'),
                                  ('outbound', dict(sender='owner', mergeable=True), '发送给我之前的文件')]:
            a = store.add('account', chat, '1', 'user', text, prior)
            b = store.add('account', chat, '2', 'user', '文件', file, workbuddy_file=True)
            self.assertNotEqual(a, b)
            self.assertIsNone(store.add('account', chat, '2', 'user', '文件', file, workbuddy_file=True))

    def test_workbuddy_retry_does_not_overwrite_a_new_copy(self):
        from unittest.mock import Mock
        from desktop_client import WorkBuddyWindow, WindowsApp
        for cls, changed in ((WindowsApp, True), (WindowsApp, False),
                             (WorkBuddyWindow, True), (WorkBuddyWindow, False)):
            panel = object.__new__(cls)
            panel.clipboard, panel.ole = Mock(), Mock()
            panel.clipboard_restore_failed, panel.clipboard_errors = False, (OSError,)
            panel.clipboard.GetClipboardSequenceNumber.side_effect = [5, 6 if changed else 5]
            panel.ole.OleSetClipboard.side_effect = [OSError(), None]
            with patch('desktop_client.time.sleep'):
                panel._restore_clipboard('old', 5)
            self.assertFalse(panel.clipboard_restore_failed)
            self.assertEqual(panel.ole.OleSetClipboard.call_count, 1 if changed else 2)

    def test_workbuddy_paste_checks_rebuilt_editor_and_retries_only_an_empty_chunk(self):
        from unittest.mock import Mock
        from desktop_client import WorkBuddyWindow
        from acp_client import AcpError
        for mode, calls in [('delayed', 1), ('lost', 2), ('changed', 1), ('duplicate', 1), ('title', 1)]:
            with self.subTest(mode=mode):
                panel = object.__new__(WorkBuddyWindow)
                text = 'WEBRIDGE-REQUEST-001122aabbcc\n测试'
                field = ['']
                panel.composer = Mock(return_value=('fresh', None))
                panel.document = Mock()
                panel.editor_text = lambda editor: field[0]
                def paste(editor, value, expected):
                    if mode == 'lost' and editor != 'fresh':
                        return False
                    field[0] = {'changed': '手动编辑', 'duplicate': text * 2, 'title': '测试'}.get(mode, text)
                    return mode != 'delayed'
                panel._paste_chunk = Mock(side_effect=paste)
                if mode in ('changed', 'duplicate'):
                    with self.assertRaises(AcpError):
                        panel.paste_text('original', text)
                else:
                    panel.paste_text('original', text)
                self.assertEqual(panel._paste_chunk.call_count, calls)

    def test_workbuddy_long_request_preserves_every_chunk(self):
        from unittest.mock import Mock
        from desktop_client import WorkBuddyWindow
        panel = object.__new__(WorkBuddyWindow)
        field = []
        panel.document = Mock()
        panel.composer = Mock(return_value=('editor', None))
        panel.editor_text = lambda editor: ''.join(field)
        panel._paste_chunk = lambda editor, value, expected: field.append(value) or True
        text = 'WEBRIDGE-REQUEST-001122aabbcc\n' + '上下文\n'*1700
        panel.paste_text('editor', text)
        self.assertEqual(len(field), 3)
        self.assertEqual(''.join(field), text)

    def test_workbuddy_permission_error_stops_waiting_and_only_advises_owner(self):
        from unittest.mock import Mock
        from desktop_client import WorkBuddyWindow, WorkBuddyAccessError
        from conversation import engine_failure_text
        error = WorkBuddyAccessError('access denied')
        panel = object.__new__(WorkBuddyWindow)
        panel.label = 'WorkBuddy'
        panel.hwnd = 0
        panel.document = Mock(side_effect=error)
        with patch('desktop_client.time.sleep'), self.assertRaises(WorkBuddyAccessError):
            panel.await_document()
        panel.document.assert_called_once()
        self.assertIn('托盘', engine_failure_text(error))
        self.assertNotIn('托盘', engine_failure_text(error, False))


class ChatImageVerification(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        with patch.object(sys, 'path', [str(ROOT / 'transport-source/bridge'), *sys.path]):
            import chat_images
            import image_ui_fallback
        self.images, self.ui = chat_images, image_ui_fallback
        self.thumb = self.folder / 'image_thumb.jpg'
        self.standard = self.folder / 'image.jpg'
        self.original = self.folder / 'image_h.png'
        for file, size in [(self.thumb, (96, 210)), (self.standard, (720, 1560)), (self.original, (1280, 2782))]:
            Image.new('RGB', size, 'red').save(file)
        self.now = 0
        self.logs = []

    def select(self, fetch, request=None, budget=2, prefer=False):
        def wait(seconds):
            self.now += seconds
        return self.images.select_image(fetch, self.folder, self.now + budget, request, self.logs.append,
                                        prefer_original=prefer, clock=lambda: self.now, sleep=wait)

    def test_original_and_standard_have_no_forced_delay(self):
        for file in (self.original, self.standard):
            before = file.read_bytes()
            self.assertEqual(self.select(lambda: file, lambda _: self.fail('unexpected UI')), (str(file), ''))
            self.assertEqual(self.now, 0)
            self.assertEqual(file.read_bytes(), before)
        self.assertIn('source=original pixels=1280x2782', self.logs[0])
        self.assertIn('source=standard', self.logs[1])
        self.assertNotIn(str(self.folder), str(self.logs))

    def test_thumbnail_never_wins_the_race(self):
        def delayed():
            return self.original if self.now >= 0.2 else self.thumb
        self.assertEqual(self.select(delayed), (str(self.original), ''))
        self.assertLess(self.now, 0.4)
        self.standard.write_bytes(self.thumb.read_bytes())
        self.assertIsNone(self.select(lambda: self.standard, budget=0))
        self.now = 0
        self.assertIsNone(self.select(lambda: self.thumb))
        self.assertAlmostEqual(self.now, 2)

    def test_upgrade_requests_once_and_rereads_local_image(self):
        from unittest.mock import Mock
        request = Mock(return_value=True)
        self.assertEqual(self.select(lambda: self.original if request.called else self.standard,
                                     request, prefer=True), (str(self.original), ''))
        request.assert_called_once()
        self.assertEqual(self.now, 0)
        request.reset_mock()
        self.assertIsNone(self.select(lambda: None, request))
        request.assert_called_once()
        self.assertAlmostEqual(self.now, 2)

    def test_invalid_image_is_not_submitted(self):
        from PIL import Image
        Image.new('RGB', (640, 480), 'white').save(self.standard)
        self.assertIsNone(self.select(lambda: self.standard, budget=0))
        self.original.write_bytes(b'not a png')
        self.assertIsNone(self.select(lambda: self.original, budget=0))

    def test_followup_is_bound_to_account_chat_sender_and_message(self):
        recent = self.images.RecentImages()
        key = ('account', 'group', 'a')
        recent.remember(key, dict(username='group', local_id=1, shard='s', content='unused'))
        for other in [('account','group','b'), ('other','group','a'), ('account','friend','a')]:
            self.assertIsNone(recent.lookup(other, '放大看看原图'))
        self.assertIsNone(recent.lookup(key, '明天天气如何'))
        self.assertEqual(recent.lookup(key, '再看看原图'), dict(username='group', local_id=1, shard='s', prefer_original=True))
        with patch('time.monotonic', return_value=time.monotonic() + 1810):
            self.assertIsNone(recent.lookup(key, '看看原图'))

    def test_preview_only_invokes_unique_original_button_in_current_window(self):
        from unittest.mock import Mock
        button = Mock(ProcessId=1, Name='查看原图 (2.3 MB)', ControlTypeName='ButtonControl',
                      IsEnabled=True, IsOffscreen=False)
        button.GetChildren.return_value = []
        root = Mock(ProcessId=1, ControlTypeName='WindowControl')
        root.GetChildren.return_value = [button]
        action = button.GetInvokePattern.return_value.Invoke
        deadline = time.monotonic() + 2
        self.assertTrue(self.ui.invoke_original(root, 1, lambda: True, deadline))
        self.assertFalse(self.ui.invoke_original(root, 1, lambda: False, deadline))
        self.assertFalse(self.ui.invoke_original(root, 1, lambda: True, 0))
        root.GetChildren.return_value = [button, button]
        self.assertFalse(self.ui.invoke_original(root, 1, lambda: True, deadline))
        button.Name = '图片原始大小'
        with patch('time.monotonic', side_effect=[1,1,1,1,4]):
            self.assertFalse(self.ui.invoke_original(root, 1, lambda: True, 3, lambda _: None))
        action.assert_called_once()

    def test_dsh_keeps_long_screenshot_detail_inside_byte_limit(self):
        from io import BytesIO
        from base64 import b64decode
        from PIL import Image
        from acp_client import inline_image, INLINE_IMAGE_BYTES
        Image.new('RGB', (1280, 2782), 'blue').save(self.original, compress_level=0)
        self.assertGreater(self.original.stat().st_size, INLINE_IMAGE_BYTES)
        item = inline_image(self.original, 'image/png')
        data = b64decode(item['data'])
        self.assertLessEqual(len(data), INLINE_IMAGE_BYTES)
        with Image.open(BytesIO(data)) as image:
            self.assertEqual(image.size, (1280, 2782))


class FakeHarness:
    def __init__(self):
        self.turns = []
        self.attachments = []
        self.action = None

    def workspace(self, settings):
        return settings['workspace']

    def execute(self, settings, system, previous, remember, text, context, attachments=(), control=None):
        signature = system
        last = previous(signature)
        identifier = last or 'session' + str(len(self.turns))
        if not last:
            remember(signature, identifier)
        self.turns.append((text, system, identifier, context(new=not last)))
        self.attachments.extend(attachments)
        if getattr(self, 'before_answer', None):
            self.before_answer(text, control)
        if self.action is not None:
            return self.action(attachments)
        return '收到：' + text


class Verification(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(dir=ROOT, ignore_cleanup_errors=True)
        self.directory = Path(self.scratch.name)
        self.account = 'test-account'
        self.settings = self.directory / 'settings.json'
        self.store = Store(self.directory / 'test.sqlite3')
        self.events = []
        self.harness = FakeHarness()
        self.service = ConversationService('integration-test', self.settings, self.store, lambda event, **items: self.events.append((event, items)))
        self.service.harness = self.harness
        self.settings.write_text(json.dumps({'wechatAccount': self.account, 'persona': {'name': '山桃', 'style': '短句，不用敬语'},
                                             'routes': [{'id': 'private-1', 'name': '好友', 'account': self.account, 'capability': 'attachments'},
                                                        {'id': 'group@chatroom', 'mode': 'at', 'account': self.account}],
                                             'memory': {'private-1': '她喜欢画画'}}, ensure_ascii=False), encoding='utf-8')
        self.http, self.http_thread = start_http(self.service)
        self.worker = threading.Thread(target=self.service.work)
        self.worker.start()
        self.service.bind_bridge(self.account, 'integration-test')
        self.request('/api/bridge/heartbeat', {'account': self.account, 'account_wxid': self.account, 'listener': True})

    def tearDown(self):
        self.service.stop.set()
        self.service.wake.set()
        self.http.shutdown()
        self.http.server_close()
        self.http_thread.join()
        self.worker.join()
        self.store.close()
        self.scratch.cleanup()

    def request(self, path, body=None, token='integration-test'):
        request = Request(f'http://127.0.0.1:{self.http.server_port}{path}', data=None if body is None else json.dumps(body).encode('utf-8'),
                          headers={'content-type': 'application/json', 'x-whale-bridge': '1', 'x-bot-token': token})
        with urlopen(request, timeout=4) as result:
            return json.load(result)

    def incoming(self, **changes):
        fields = dict(account_id=self.account, chat_id='private-1', sender_id='private-1', senderName='王同学', text='你今天好吗？', msg_id='message-1')
        fields.update(changes)
        return self.request('/webhook/wechat', fields)

    def until(self, callback):
        limit = time.monotonic() + 4
        while time.monotonic() < limit:
            if result := callback():
                return result
            time.sleep(0.05)
        self.fail('Timed out waiting for expected local state')

    def test_wechat_chat_and_history_preserve_session(self):
        with self.assertRaises(HTTPError) as invalid:
            self.request('/webhook/wechat', {}, token='wrong')
        self.assertEqual(invalid.exception.code, 403)
        self.incoming(chat_id='unpaired')
        self.incoming(account_id='another-account')
        self.incoming(sender_id=self.account)
        self.incoming(chat_id='group@chatroom', at_me=False)
        self.assertEqual(self.request('/api/reminders/due')['items'], [])

        self.incoming()
        self.incoming()
        sent = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(sent['wxid'], 'private-1')
        self.assertIn('收到：你今天好吗', sent['text'])
        self.assertIn('山桃', self.harness.turns[0][1])
        self.assertIn('她喜欢画画', self.harness.turns[0][3])
        self.assertEqual(self.request('/api/reminders/due')['items'], [])
        self.request('/api/reminders/ack', {'id': sent['id'], 'ok': True})

        self.incoming(text='刚才说了什么？', msg_id='message-2')
        followup = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(self.harness.turns[0][2], self.harness.turns[1][2])
        self.request('/api/reminders/ack', {'id': followup['id'], 'uncertain': True})
        self.assertEqual(len(self.store.history(self.account, 'private-1')), 2)
        self.assertEqual(self.request('/api/reminders/due')['items'], [])

    def test_account_switch_fences_old_transport_and_keeps_same_chat_separate(self):
        second = 'wxid_second'
        second_dir = second + '_c123'
        options = json.loads(self.settings.read_text(encoding='utf-8'))
        options['routes'].append({'id': 'private-1', 'account': second, 'name': '小号私聊'})
        options['wechatAccount'] = second_dir
        self.settings.write_text(json.dumps(options), encoding='utf-8')
        self.assertFalse(self.request('/api/wechat/send-permission', {'chatId': 'private-1'})['allowed'])
        self.store.send_action(101, self.account, 'private-1', '旧账号待发', 'reply')
        self.store.send_action(102, second, 'private-1', '新账号待发', 'reply')
        self.service.bind_bridge(second_dir, 'second-transport')
        with self.assertRaises(HTTPError) as invalid:
            self.request('/api/reminders/due')
        self.assertEqual(invalid.exception.code, 403)
        with self.assertRaises(HTTPError) as mismatch:
            self.request('/api/bridge/heartbeat', {'account': self.account, 'account_wxid': self.account,
                                                 'listener': True}, token='second-transport')
        self.assertEqual(mismatch.exception.code, 409)
        self.request('/api/wechat/contacts/sync', {'account': self.account, 'account_dir': self.account, 'source': 'sessions',
                                                  'items': [{'wxid': 'old-only'}]}, token='second-transport')
        self.request('/api/wechat/contacts/sync', {'account': second, 'account_dir': second_dir,
                                                  'items': [{'wxid': 'address-book-only'}]}, token='second-transport')
        self.request('/api/wechat/contacts/sync', {'account': second, 'account_dir': second_dir,
                                                  'source': 'sessions',
                                                  'items': [{'wxid': 'new-only'}]}, token='second-transport')
        contacts = [item for event, item in self.events if event == 'contacts']
        self.assertEqual(contacts, [{'account': second, 'accountDir': second_dir, 'items': [{'wxid': 'new-only'}]}])
        heartbeat = {'account': second_dir, 'account_wxid': second, 'listener': True,
                     'account_ok': True, 'uia': True, 'bridge_elevated': False, 'wechat_pid': 4321}
        self.request('/api/bridge/heartbeat', heartbeat, token='second-transport')
        self.assertIs(self.service.bridge_health['bridgeElevated'], False)
        self.assertEqual(self.service.bridge_health['wechatPid'], 4321)
        self.assertFalse(self.service.bridge_health['uiaShell'])
        heartbeat.update(uia=False, uia_shell=True, bridge_low_integrity=True)
        self.request('/api/bridge/heartbeat', heartbeat, token='second-transport')
        self.assertTrue(self.service.bridge_health['bridgeLowIntegrity'])
        self.assertTrue(self.service.bridge_health['uiaShell'])
        self.assertFalse(self.service.bridge_health['uiaReady'])
        item = self.request('/api/reminders/due', token='second-transport')['items'][0]
        self.assertEqual(item['text'], '新账号待发')
        self.request('/api/reminders/ack', {'id': item['id'], 'ok': True}, token='second-transport')
        self.assertEqual(self.request('/api/reminders/due', token='second-transport')['items'], [])

    def test_picker_lists_only_visible_sessions_in_selected_database(self):
        from unittest.mock import patch
        from contacts_sync import visible_sessions

        class Database:
            account = 'wxid_selected_abcd'

            def get_sessions(self, limit):
                return [{'username': 'newest@chatroom'}, {'username': 'this-account'}, {'username': 'newest@chatroom'}]

        db = Database()
        address_book = [{'wxid': 'other-account-only'}, {'wxid': 'this-account', 'name': '该账号的联系人'}]
        with patch('contacts_sync.collect', return_value=address_book):
            rows = visible_sessions(db, db.account)
        self.assertEqual([row['wxid'] for row in rows], ['newest@chatroom', 'this-account'])
        self.assertEqual(rows[1]['name'], '该账号的联系人')
        with self.assertRaises(ValueError):
            visible_sessions(db, 'wxid_other_abcd')

    def test_diagnostics_marks_failed_checks_and_redacts_default_export(self):
        from diagnostics import export_logs, log_entries, run_uia

        folder = self.directory / 'diagnostics'
        folder.mkdir()
        secret = '聊天原文与私有昵称'
        (folder / 'webrige-2026-11-29.jsonl').write_text(json.dumps({
            'when': '2026-11-29T12:01:00', 'event': 'error', 'stage': 'uia', 'status': 'failed',
            'message': secret}, ensure_ascii=False), encoding='utf-8')
        rows = log_entries(self.directory)
        self.assertTrue(rows[0]['error'])
        self.assertIn(secret, rows[0]['text'])
        self.assertFalse(run_uia({'windowVerified': True, 'accountDir': 'other'}, self.account)['ok'])
        report = {'runtime': 'fixture', 'items': [{'name': 'UIA', 'ok': False, 'detail': secret}], 'paths': []}
        with ZipFile(export_logs(self.directory, report, False)) as archive:
            texts = [archive.read(name).decode('utf-8') for name in archive.namelist()]
        self.assertNotIn(secret, ''.join(texts))
        self.assertIn('failed', ''.join(texts))

    def test_bridge_traceback_is_retained_in_local_logs(self):
        from io import StringIO
        from unittest.mock import Mock
        from diagnostics import export_logs, log_entries
        from webridge import BridgeSupervisor

        data = self.directory / 'transport' / 'data'
        data.mkdir(parents=True)
        child = Mock(stdout=StringIO('WEBRIDGE: 启动\nTraceback (most recent call last):\nRuntimeError: fixture\n'))
        owner = Mock()
        with patch('webridge.configure_bridge_log'):
            supervisor = BridgeSupervisor(owner, self.directory, 7000)
            supervisor._watch(child, self.directory / 'stop')
        owner.emit.assert_called_once_with('log', stage='transport', message='启动')
        self.assertTrue(any('RuntimeError: fixture' in row['text'] for row in log_entries(self.directory)))
        with ZipFile(export_logs(self.directory, {'runtime': 'fixture', 'items': [], 'paths': []}, False)) as archive:
            self.assertNotIn(b'RuntimeError', archive.read('bridge/bridge.log'))

    def test_unconnected_chat_is_reported_once_without_creating_a_turn(self):
        for msg_id in ('a', 'b'):
            self.incoming(chat_id='unpaired', chat_title='新会话', msg_id=msg_id)
        logs = [item for event, item in self.events if event == 'log' and item.get('status') == 'unconnected']
        self.assertEqual(len(logs), 1)
        self.assertIn('新会话', logs[0]['message'])
        self.assertEqual(self.store.history(self.account, 'unpaired'), [])
        self.assertEqual(self.request('/api/reminders/due')['items'], [])

    def test_diagnostics_uses_the_selected_desktop_engine(self):
        from diagnostics import snapshot

        for engine, label, exists in (('doubao', '豆包', True), ('workbuddy', 'WorkBuddy', False)):
            with self.subTest(engine=engine), patch('diagnostics.installed_app', return_value=exists) as detect:
                report = snapshot(self.directory, self.directory, {'engine': engine}, {}, None, False, 0, 7000)
                checks = {row['name']: row for row in report['items']}
                detect.assert_called_once_with(engine)
                self.assertIs(checks['模型引擎']['ok'], exists)
                self.assertIn(label, checks['模型引擎']['detail'])
                self.assertIs(checks['模型账号']['ok'], None if exists else False)
                self.assertIn(label, checks['模型账号']['detail'])

    def test_wechat_bridge_permissions_only_flag_a_higher_wechat_process(self):
        from diagnostics import wechat_permission_check

        for bridge, wechat, expected in ((False, False, True), (True, True, True),
                                         (True, False, True), (False, True, False),
                                         (False, None, None), (None, True, None)):
            with self.subTest(bridge=bridge, wechat=wechat):
                row = wechat_permission_check(bridge, wechat, False)
                self.assertIs(row['ok'], expected)
                self.assertEqual('微信权限更高' in row['detail'], expected is False)
        self.assertIn('预检', wechat_permission_check(False, False, True)['detail'])

    def test_restricted_bridge_is_not_normal_desktop_even_for_non_admin_wechat(self):
        from diagnostics import wechat_permission_check
        for elevated in (None, False, True):
            row = wechat_permission_check(False, elevated, False, restricted=True)
            self.assertIs(row['ok'], False)
            self.assertIn('低完整性', row['detail'])

    def test_account_discovery_includes_logged_in_profiles_in_different_roots(self):
        from wechat_accounts import discover

        first = self.directory / 'root1' / 'wxid_primary_a123'
        second = self.directory / 'root2' / 'wxid_secondary_b123'
        for profile in (first, second):
            (profile / 'db_storage').mkdir(parents=True)
        result = discover({'wechatDirectory': str(first.parent)}, self.directory, live={first, second})
        self.assertEqual({(row['id'], row['directory'], row['live']) for row in result},
                         {('wxid_primary', str(first.parent), True), ('wxid_secondary', str(second.parent), True)})

    def test_group_routing_and_preview_stay_separate(self):
        self.incoming(chat_id='group@chatroom', text='@山桃\u2005你好', at_me=True)
        delivery = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(delivery['wxid'], 'group@chatroom')
        self.assertEqual(self.harness.turns[0][0], '你好')
        self.request('/api/reminders/ack', {'id': delivery['id'], 'ok': True})
        self.service.desktop({'type': 'preview', 'text': '只在本机测试'})
        self.until(lambda: len(self.harness.turns) == 2)
        self.assertNotEqual(self.harness.turns[0][2], self.harness.turns[1][2])
        self.assertEqual(self.request('/api/reminders/due')['items'], [])
        self.service.desktop({'type': 'forget', 'chat': PREVIEW})
        self.assertEqual(self.store.history('local', PREVIEW), [])

    def test_reply_bubbles_preserve_order_and_cancel_unsent_tail(self):
        self.harness.action = lambda _: '图收到了。\n\n我再看一下！第二句话也单独发。'
        self.incoming()
        first = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(first['text'], '图收到了。')
        self.assertEqual(self.request('/api/reminders/due')['items'], [])
        self.request('/api/reminders/ack', {'id': first['id'], 'ok': True})
        second = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(second['wxid'], first['wxid'])
        self.assertEqual(second['text'], '我再看一下！')
        self.request('/api/reminders/ack', {'id': second['id'], 'uncertain': True})
        self.assertEqual(self.request('/api/reminders/due')['items'], [])

    def test_local_filehelper_probe_has_only_a_fixed_recipient_and_expires_after_receipt(self):
        command = {'type':'filehelper_check', 'account':self.account, 'chat':'private-1', 'text':'untrusted'}
        allowed = lambda chat: self.request('/api/wechat/send-permission', {'chatId':chat})['allowed']
        self.assertFalse(allowed('filehelper'))
        self.service.desktop(dict(command, account='another'))
        self.assertFalse(self.request('/api/reminders/due')['items'])
        self.service.desktop(command)
        self.service.desktop(command)
        job = self.request('/api/reminders/due')['items'][0]
        self.assertEqual(job['wxid'], 'filehelper')
        self.assertRegex(job['text'], r'^WeBridge 发送测试 \d{6}-[0-9a-f]{6}$')
        self.assertTrue(allowed('filehelper'))
        self.assertFalse(allowed('other'))
        self.request('/api/reminders/ack', {'id':job['id'], 'ok':True})
        self.assertFalse(allowed('filehelper'))
        self.assertFalse(self.request('/api/reminders/due')['items'])
        self.assertEqual(self.store.tasks(self.account)[0]['task_status'], 'sent')
        self.assertEqual(self.store.tasks('another'), [])
        self.assertFalse(self.harness.turns)

    def test_a_confirmed_file_cannot_turn_a_later_engine_failure_into_a_delivery_error(self):
        # This test is its own worker. Claim the synthetic turn before the
        # concurrent service worker can take it, just as process_turn does.
        with self.service.turn_lock:
            turn = self.store.add(self.account, 'private-1', 'local-1', 'user', 'test', delay=0)
            row = self.store.next(self.account)
        self.assertEqual(row['id'], turn)
        self.store.send_action(turn, self.account, 'private-1', 'test-file', 'file')
        job = self.store.take_delivery(self.account, lambda _: True)
        self.store.ack(self.account, job['id'], 'sent')
        self.store.finish(row, 'engine error', 'failed')
        task = self.store.tasks(self.account)[0]
        self.assertEqual(task['task_status'], 'failed')
        self.assertFalse(task['delivery_failed'])
        self.assertIn('微信已确认', task['receipt'])

    def test_manual_retry_uses_new_ids_and_only_unsent_bubbles(self):
        self.harness.action = lambda _: '第一句。第二句。第三句。'
        self.incoming()
        first = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.request('/api/reminders/ack', {'id':first['id'], 'ok':True})
        second = self.request('/api/reminders/due')['items'][0]
        self.request('/api/reminders/progress', {'id':second['id'], 'phase':'editor'})
        self.assertEqual(self.store.tasks(self.account)[0]['progress'], '检查输入框')
        self.request('/api/reminders/ack', {'id':second['id'], 'ok':False, 'error':'wechat_draft_present'})
        last = self.store.history(self.account, 'private-1')[-1]
        self.assertEqual(last['retry_id'], second['id'])
        self.assertTrue(last['delivery_failed'])
        self.assertIn('检查输入框', last['task_detail'])
        command = dict(type='retry_reply', account=self.account, chat='private-1', id=second['id'])
        self.service.desktop(dict(command, chat='group@chatroom'))
        self.assertFalse(self.request('/api/reminders/due')['items'])
        self.service.desktop(command)
        self.service.desktop(command)
        self.request('/api/reminders/ack', {'id':second['id'], 'ok':True})
        for text in ['第二句。','第三句。']:
            item = self.request('/api/reminders/due')['items'][0]
            self.assertEqual(item['text'], text)
            self.assertNotIn(item['id'], (first['id'],second['id']))
            self.request('/api/reminders/ack', {'id':item['id'], 'ok':True})
        self.assertFalse(self.request('/api/reminders/due')['items'])
        self.assertEqual(self.store.tasks(self.account)[0]['task_status'], 'sent')

    def test_started_input_cannot_be_requeued_and_disconnect_frees_the_next_turn(self):
        self.harness.action = lambda _: '第一句。第二句。'
        self.incoming()
        job = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.request('/api/reminders/progress', {'id':job['id'], 'phase':'input'})
        self.request('/api/reminders/ack', {'id':job['id'], 'ok':False, 'error':'uia_unavailable'})
        last = self.store.history(self.account, 'private-1')[-1]
        self.assertNotIn('retry_id', last)
        self.assertEqual(last['task_status'], 'uncertain')
        self.service.desktop(dict(type='retry_reply', account=self.account, chat='private-1', id=job['id']))
        self.assertFalse(self.request('/api/reminders/due')['items'])
        self.incoming(msg_id='two')
        job = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.service.bind_bridge()
        self.assertEqual(self.store.delivery_status(job['id']), 'uncertain')
        self.assertFalse(self.store.lease)
        self.assertIsNone(self.store.take_delivery(self.account, lambda row: True))

    def test_expired_or_unauthorized_text_cannot_be_retried(self):
        self.incoming()
        job = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.request('/api/reminders/ack', {'id':job['id'], 'ok':False, 'error':'uia_tree_not_ready'})
        retry = dict(type='retry_reply', account=self.account, chat=job['wxid'], id=job['id'])
        settings = self.settings.read_text('utf8')
        self.settings.write_text(json.dumps(dict(wechatAccount=self.account, routes=[])), 'utf8')
        self.service.desktop(retry)
        self.assertEqual(self.store.delivery_status(job['id']), 'failed')
        self.settings.write_text(settings, 'utf8')
        with self.store.lock, self.store.db:
            self.store.db.execute('UPDATE deliveries SET enqueued_at=enqueued_at-601')
            self.store.retry_cleanup_at = 0
        self.service.desktop(retry)
        self.assertFalse(self.request('/api/reminders/due')['items'])
        self.assertNotIn('retry_id', self.store.history(self.account, job['wxid'])[-1])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM deliveries WHERE body<>''").fetchone()[0], 0)

    def test_unavailable_wechat_controls_report_why_generated_reply_was_not_sent(self):
        self.harness.action = lambda _: '第一句。\n\n第二句。'
        self.incoming()
        first = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.request('/api/reminders/ack', {'id': first['id'], 'ok': False, 'error': 'uia_unavailable'})
        self.assertEqual(self.store.delivery_status(first['id']), 'failed')
        self.assertEqual(self.request('/api/reminders/due')['items'], [])
        self.assertTrue(any('回复已生成，但读不到绑定微信窗口的发送控件' in event.get('message', '')
                            for _, event in self.events))

    def test_reply_bubbles_keep_urls_and_structured_output_intact(self):
        text = '主频是 3.20 GHz。链接 https://example.test/a?x=1&y=2\n\n好了！'
        self.assertEqual(wechat_bubbles(text), ['主频是 3.20 GHz。', '链接 https://example.test/a?x=1&y=2', '好了！'])
        code = '运行命令：\n```powershell\nWrite-Output "OK!"\n```\n然后查看结果。'
        self.assertEqual(wechat_bubbles(code), [code])

    def test_draft_block_does_not_report_uia_failure_or_stall_next_turn(self):
        self.harness.action = lambda _: '第一句。\n\n第二句。'
        self.incoming()
        first = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.request('/api/reminders/ack', {'id': first['id'], 'ok': False, 'error': 'wechat_editor_unverified'})
        self.assertEqual(self.store.delivery_status(first['id']), 'failed')
        self.assertEqual(self.request('/api/reminders/due')['items'], [])
        self.assertTrue(any('无法确认微信输入框为空' in event.get('message', '') for _, event in self.events))
        self.harness.action = lambda _: '新回复'
        self.incoming(text='新一轮', msg_id='second-message')
        second = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(second['text'], '新回复')
        self.request('/api/reminders/ack', {'id': second['id'], 'ok': True})
        self.assertEqual(self.store.delivery_status(second['id']), 'sent')

    def test_queue_reports_wait_for_a_protected_tool_without_interrupting_it(self):
        started, release = threading.Event(), threading.Event()
        def wait_for_tool(text, control):
            if text == '工具任务':
                control.protect()
                started.set()
                release.wait(5)
        self.harness.before_answer = wait_for_tool
        self.harness.action = lambda _: self.harness.turns[-1][0] + '完成'
        self.incoming(text='工具任务')
        try:
            self.assertTrue(started.wait(4))
            self.incoming(text='下一条', msg_id='second-message')
            self.assertTrue(any(event.get('status') == 'queued_behind_tool' for _, event in self.events))
            self.assertFalse(self.service.turn_control.cancelled.is_set())
        finally:
            release.set()
        first = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(first['text'], '工具任务完成')
        self.request('/api/reminders/ack', {'id': first['id'], 'ok': True})
        second = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(second['text'], '下一条完成')
        self.request('/api/reminders/ack', {'id': second['id'], 'ok': True})

    def test_followup_interrupts_unfinished_reply_and_resubmits_both_messages(self):
        started = threading.Event()
        canceled = threading.Event()

        def wait_for_followup(text, control):
            if text == '第一条':
                started.set()
                if control.cancelled.wait(4):
                    canceled.set()
                    raise TurnInterrupted()
                raise ValueError('The follow-up did not cancel this turn.')

        self.harness.before_answer = wait_for_followup
        self.harness.action = lambda _: '合起来回复。'
        self.incoming(text='第一条')
        self.assertTrue(started.wait(4))
        self.incoming(text='再补充第二条', msg_id='message-2')
        self.assertTrue(canceled.wait(2))
        self.incoming(text='再补充第二条', msg_id='message-2')
        sent = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(sent['text'], '合起来回复。')
        self.request('/api/reminders/ack', {'id': sent['id'], 'ok': True})
        self.assertEqual([item[0] for item in self.harness.turns], ['第一条', '第一条\n再补充第二条'])
        self.assertEqual(self.harness.turns[0][2], self.harness.turns[1][2])
        self.assertEqual(self.request('/api/reminders/due')['items'], [])

    def test_unexpected_engine_response_only_fails_one_turn(self):
        def respond(text, _control):
            if text == '第一条':
                raise KeyError('unexpected response field')

        self.harness.before_answer = respond
        self.harness.action = lambda _: '下一条成功'
        self.service.desktop({'type': 'preview', 'text': '第一条'})
        self.service.desktop({'type': 'preview', 'text': '第二条'})
        history = self.until(lambda: [
            row for row in self.store.history('local', PREVIEW) if row['state'] == 'completed'
        ])
        self.assertEqual(history[0]['reply'], '下一条成功')
        rows = self.store.history('local', PREVIEW)
        self.assertEqual([row['state'] for row in rows], ['failed', 'completed'])
        self.assertNotIn('unexpected response field', rows[0]['reply'])

    def test_scope_change_discards_an_inflight_reply_and_clears_running_state(self):
        group = 'group@chatroom'
        options = json.loads(self.settings.read_text(encoding='utf-8'))
        rule = options['routes'][1]
        rule['capability'] = 'attachments'
        self.settings.write_text(json.dumps(options), encoding='utf-8')
        started, resume = threading.Event(), threading.Event()

        def reply(_text, control):
            started.set()
            resume.wait(4)
            self.assertFalse(control.authorized())

        self.harness.before_answer = reply
        self.incoming(chat_id=group, at_me=True, text='帮我看一下')
        try:
            self.assertTrue(started.wait(4))
            rule['capability'] = 'chat'
            self.settings.write_text(json.dumps(options), encoding='utf-8')
        finally:
            resume.set()
        self.until(lambda: self.store.history(self.account, group)[0]['state'] == 'cancelled')
        self.assertEqual(self.request('/api/reminders/due')['items'], [])

        def interrupt(_text, _control):
            raise TurnInterrupted()

        self.harness.before_answer = interrupt
        self.incoming(chat_id=group, at_me=True, text='再问一次', msg_id='second')
        self.until(lambda: len(self.store.history(self.account, group)) == 2
                   and self.store.history(self.account, group)[1]['state'] == 'cancelled')

    def test_delivery_checks_original_scope_when_leased_and_before_sending(self):
        self.harness.action = lambda _: '第一句。\n\n第二句。'
        self.incoming()
        leased = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertTrue(self.request('/api/reminders/permission', {'id': leased['id']})['ok'])
        options = json.loads(self.settings.read_text(encoding='utf-8'))
        options['routes'][0]['capability'] = 'chat'
        self.settings.write_text(json.dumps(options), encoding='utf-8')
        self.assertFalse(self.request('/api/reminders/permission', {'id': leased['id']})['ok'])
        # The remaining queued bubble keeps the original scope too.
        self.request('/api/reminders/ack', {'id': leased['id'], 'ok': True})
        self.assertEqual(self.request('/api/reminders/due')['items'], [])

    def test_each_engine_sends_one_clean_failure_notice_to_the_original_group(self):
        from acp_client import AcpError

        def fail(_):
            raise AcpError('local detail')

        self.harness.action = fail
        group = 'group@chatroom'
        options = json.loads(self.settings.read_text(encoding='utf-8'))
        for engine in ('deepseek', 'codex', 'doubao', 'workbuddy'):
            with self.subTest(engine=engine):
                options['engine'] = engine
                self.settings.write_text(json.dumps(options), encoding='utf-8')
                self.incoming(chat_id=group, at_me=True, text='来试一下', msg_id=engine)
                notice = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
                self.assertEqual((notice['wxid'], notice['delivery']), (group, 'engine_feedback'))
                self.assertNotIn('local detail', notice['text'])
                self.request('/api/reminders/ack', {'id': notice['id'], 'ok': True})
                self.assertEqual(self.request('/api/reminders/due')['items'], [])
                row = self.store.history(self.account, group)[-1]
                self.assertEqual(row['state'], 'failed')
                self.assertEqual(row['reply'], notice['text'])

    def test_consecutive_messages_merge_and_group_senders_stay_separate(self):
        group = 'group@chatroom'
        self.incoming(chat_id=group, sender_id='speaker-1', text='一', at_me=True)
        self.incoming(chat_id=group, sender_id='speaker-1', text='闲聊也忽略', at_me=False, msg_id='message-ambient')
        self.incoming(chat_id=group, sender_id='speaker-1', text='二', at_me=True, msg_id='message-2')
        self.incoming(chat_id=group, sender_id='speaker-2', text='忽略', at_me=False, msg_id='message-ignored')
        self.incoming(chat_id=group, sender_id='speaker-2', text='三', at_me=True, msg_id='message-3')
        self.until(lambda: len(self.harness.turns) == 2)
        self.assertEqual([item[0] for item in self.harness.turns], ['一\n二', '三'])

    def test_space_after_mention_does_not_arm_followup(self):
        group = 'group@chatroom'
        self.incoming(chat_id=group, text='@山桃 真正的问题', at_me=True)
        self.incoming(chat_id=group, text='路过', msg_id='ambient')
        self.until(lambda: self.harness.turns)
        self.assertEqual([item[0] for item in self.harness.turns], ['真正的问题'])

    def test_multiword_nickname_and_fullwidth_mention(self):
        from conversation import strip_address
        for sep in (' ', '\u2005', '\u2006', '\u3000'):
            self.assertEqual(strip_address('＠John Smith' + sep + 'hello world', ['John', 'John Smith']), 'hello world')
        self.assertEqual(strip_address('@John Smith', ['John Smith']), '')

    def test_backlog_survives_reopen_and_deduplicates(self):
        path = self.directory / 'busy.sqlite3'
        store = Store(path)
        try:
            for number in range(40):
                self.assertTrue(store.add('account', 'group', str(number), 'member', 'hello'))
        finally:
            store.close()
        store = Store(path)
        try:
            self.assertIsNone(store.add('account', 'group', '25', 'member', 'hello'))
            self.assertEqual(len(store.history('account', 'group', 50)), 40)
        finally:
            store.close()

    def test_history_batches_receipts_and_keeps_uncertainty_visible(self):
        store = Store(':memory:')
        self.addCleanup(store.close)
        for index in range(40):
            turn = store.add('a', 'chat', str(index), 'sender', 'hello')
            store.send_action(turn, 'a', 'chat', 'text', 'reply')
            job = store.take_delivery('a', lambda _: True)
            store.ack('a', job['id'], 'sent')
        store.send_action(turn, 'a', 'chat', 'file', 'file')
        job = store.take_delivery('a', lambda _: True)
        store.ack('a', job['id'], 'uncertain')
        queries = []
        store.db.set_trace_callback(queries.append)
        history = store.history('a', 'chat')
        self.assertEqual(len(history), 40)
        self.assertIn('微信已确认', history[0]['receipt'])
        self.assertIn('发送结果待核对', history[-1]['receipt'])
        self.assertLessEqual(sum(sql.strip().upper().startswith('SELECT') for sql in queries), 3)

    def test_private_document_starts_without_caption(self):
        path = self.directory / 'transport' / 'data' / 'media-cache' / 'first.txt'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('hello', encoding='utf-8')
        self.incoming(text='收到文件', attachment={'path': str(path)}, attachment_kind='file', attachment_only=True)
        self.until(lambda: self.harness.attachments)
        self.assertEqual(self.harness.attachments[0]['name'], 'first.txt')

    def test_word_preview_and_scopes(self):
        from wechat_tools import scope_tools, ATTACHMENT_TOOLS, LIBRARY_TOOLS
        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings['routes'][0].update(capability='attachments+research+library', libraryFolder=str(self.directory))
        self.settings.write_text(json.dumps(settings), encoding='utf-8')
        row = dict(account=self.account, chat='private-1', details='{}')
        self.assertEqual(self.service.capability(settings, row), 'attachments+library+research')
        self.assertEqual(self.service.capability(dict(settings, engine='codex'), row), 'attachments+library')
        self.assertEqual(self.service.capability(dict(settings, engine='doubao'), row), 'attachments+library+research')
        self.assertEqual(self.service.capability(dict(settings, engine='workbuddy'), row), 'attachments+library')
        self.assertEqual(scope_tools('attachments+library+research'), ATTACHMENT_TOOLS | LIBRARY_TOOLS)
        self.assertFalse(scope_tools('owner+attachments'))
        path = self.directory / 'transport/data/media-cache/table.docx'
        path.parent.mkdir(parents=True)
        with ZipFile(path, 'w') as archive:
            archive.writestr('word/document.xml',
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>表格如下</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r>'
                '<w:t>单元格内容</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>')
        self.incoming(text='收到文件', attachment={'path': str(path)}, attachment_kind='file', attachment_only=True)
        self.incoming(text='帮我总结', msg_id='caption')
        self.until(lambda: self.harness.turns)
        text, _, _, context = self.harness.turns[0]
        self.assertIn('帮我总结', text)
        self.assertIn('单元格内容', context)
        self.assertIn('表格如下', context)
        self.assertIn('web_search', context)
        self.assertNotIn('web_fetch', context)

    def test_group_word_edits_then_returns_copy_and_private_returns_original(self):
        from zipfile import ZipFile
        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings.update(engine='deepseek', workspace=str(self.directory), replyDelayMs=0)
        settings['routes'][1]['capability'] = 'attachments+research'
        self.settings.write_text(json.dumps(settings), encoding='utf-8')
        path = self.directory / 'transport/data/media-cache/报告.docx'
        path.parent.mkdir(parents=True)
        with ZipFile(path, 'w') as archive:
            archive.writestr('word/document.xml',
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>标题变</w:t></w:r><w:r><w:t>迁</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>旧结论</w:t></w:r></w:p></w:body></w:document>')
            archive.writestr('word/media/image.png', b'fixture')
        original = path.read_bytes()
        def process(items):
            target = items[0]['path']
            if self.service.current_turn['chat'].endswith('@chatroom'):
                result = self.service.tool_action({'name':'document','arguments':{
                    'path':target,'operation':'replace_text','edits':[
                        {'find':'变迁','replace':'比较'},{'find':'旧结论','replace':'新结论'}]}})
                target = result['path']
            return self.service.tool_action({'name':'send_file','arguments':{'path':target}})['message']
        self.harness.action = process
        for chat in ['group@chatroom', 'private-1']:
            group = chat.endswith('@chatroom')
            self.incoming(chat_id=chat, attachment={'path':str(path)}, attachment_kind='file', attachment_only=group,
                          text='收到微信文件附件。' if group else '把这个文件再发给我')
            if group:
                self.incoming(chat_id=chat, at_me=True, msg_id='edit', text='把这个文件优化再发给我')
            job = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
            self.assertEqual((job['wxid'],job['delivery']),(chat,'file'))
            self.assertIn('send_file',self.harness.turns[-1][3])
            if group:
                with ZipFile(job['text']) as archive:
                    self.assertEqual(archive.read('word/media/image.png'), b'fixture')
                    xml = archive.read('word/document.xml').decode()
                    self.assertIn('比较',xml)
                    self.assertIn('新结论',xml)
            else:
                self.assertEqual(Path(job['text']).read_bytes(),original)
            self.assertEqual(path.read_bytes(),original)
            self.request('/api/reminders/ack', {'id':job['id'],'ok':True})
            reply = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
            self.assertIn('微信已确认发出',reply['text'])
            self.request('/api/reminders/ack', {'id':reply['id'],'ok':True})

    def test_document_preview_selects_pages_and_word_sections(self):
        from conversation import preview_arguments
        self.assertEqual(preview_arguments('第21页', '.pdf')['pages'], [21])
        self.assertEqual(preview_arguments('第 21 页到第 23 页', '.pdf')['pages'], [21, 22, 23])
        self.assertEqual(preview_arguments('第 3-500 页', '.pptx')['pages'], [3, 4, 5, 6, 7])
        self.assertEqual(preview_arguments('第2段', '.docx')['pages'], [2])
        self.assertNotIn('pages', preview_arguments('第2段', '.pdf'))

    def test_workbuddy_caption_then_apk_is_one_turn_with_real_readonly_preview(self):
        cfg = json.loads(self.settings.read_text(encoding='utf8'))
        cfg.update(engine='workbuddy', workspace=str(self.directory), replyDelayMs=350,
                   approvalContact=dict(account=self.account, id='private-1'))
        self.settings.write_text(json.dumps(cfg), encoding='utf8')
        path = self.directory/'transport/data/media-cache/demo.apk.1'
        path.parent.mkdir(parents=True)
        with ZipFile(path, 'w') as z:
            z.writestr('AndroidManifest.xml', '<manifest/>')
            z.writestr('assets/check.txt', 'check-value-913')
        source = path.read_bytes()
        self.incoming(text='看看这个文件')
        self.incoming(msg_id='file', text='收到微信文件附件。', attachment_only=True,
                      attachment_kind='file', attachment={'path':str(path)})
        self.until(lambda: self.harness.turns)
        self.assertEqual(len(self.store.history(self.account, 'private-1')), 1)
        self.assertEqual(self.harness.turns[0][0], '看看这个文件')
        self.assertIn('check-value-913', self.harness.turns[0][3])
        self.assertIn('AndroidManifest.xml', self.harness.turns[0][3])
        self.assertEqual(self.harness.attachments[0]['name'], 'demo.apk')
        self.assertEqual(path.read_bytes(), source)
        self.incoming(msg_id='follow', text='这个 APK 里有什么？')
        self.until(lambda: len(self.harness.turns) == 2)
        self.assertIn('check-value-913', self.harness.turns[1][3])

    def test_document_preview_reaches_all_engines(self):
        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings.update(workspace=str(self.directory), replyDelayMs=0,
                        approvalContact={'account': self.account, 'id': 'private-1'})
        path = self.directory / 'transport/data/media-cache/sample.pdf'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'fixture')
        with patch.object(self.service, 'run_document', return_value={'ok':True, 'message':'第 21 页 识别结果'}) as read:
            for index, engine in enumerate(('deepseek', 'codex', 'doubao', 'workbuddy')):
                with self.subTest(engine=engine):
                    settings['engine'] = engine
                    self.settings.write_text(json.dumps(settings), encoding='utf-8')
                    self.incoming(text='请看第 21 页', attachment={'path': str(path)}, attachment_kind='file', msg_id=engine)
                    response = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
                    self.request('/api/reminders/ack', {'id':response['id'], 'ok':True})
                    self.assertEqual(read.call_args.args[1], {'operation':'read', 'pages':[21]})
                    self.assertIn('第 21 页 识别结果', self.harness.turns[index][3])
                    self.assertEqual(self.harness.attachments[index]['name'], 'sample.pdf')
                    if engine in ('doubao', 'workbuddy'):
                        self.assertNotIn('用 document 分页', self.harness.turns[index][3])

    def test_agent_tiers_follow_identity_not_route_claims(self):
        cfg = json.loads(self.settings.read_text(encoding='utf-8'))
        cfg.update(approvalContact={'account': self.account, 'id': 'private-1'}, permission='workspace-write')
        for engine in ('deepseek', 'codex', 'workbuddy', 'doubao'):
            cfg['engine'] = engine
            for chat, sender, declared, expected in (
                ('private-1', 'private-1', 'chat', 'owner'),
                ('private-1', 'other', 'owner', 'chat'),
                ('group@chatroom', 'private-1', 'owner', 'chat'),
                ('group@chatroom', 'private-1', 'attachments', 'assistant'),
                ('group@chatroom', 'friend', 'owner+attachments', 'chat'),
            ):
                cfg['routes'][int(chat.endswith('@chatroom'))].update(capability=declared, accessLevel='owner')
                row = dict(account=self.account, chat=chat, details=json.dumps({'sender': sender}))
                scope = self.service.capability(cfg, row)
                effective = self.service.execution_settings(cfg, scope)
                self.assertEqual(effective['accessLevel'], expected)
                if expected != 'owner':
                    self.assertEqual(effective['permission'], 'read-only')

    def test_desktop_agent_reads_current_file_exports_and_acks_in_original_chat(self):
        cfg = json.loads(self.settings.read_text(encoding='utf-8'))
        cfg['routes'][1]['capability'] = 'attachments'
        cfg['replyDelayMs'] = 0
        cache = self.directory / 'transport/data/media-cache'
        cache.mkdir(parents=True)
        for engine in ('workbuddy', 'doubao'):
            cfg['engine'] = engine
            self.settings.write_text(json.dumps(cfg), encoding='utf-8')
            for chat in ('private-1', 'group@chatroom'):
                key = engine + '-' + chat
                source = cache / (key + '.txt')
                source.write_text('private-data-' + key, encoding='utf-8')
                answers = iter([{'action': 'read', 'pages': [1]},
                                {'action': 'export', 'format': 'docx', 'text': '总结-' + key}])
                self.harness.action = lambda _: json.dumps(next(answers))
                self.incoming(chat_id=chat, msg_id=key, at_me=True, text='总结这个文件，整理成 Word 发给我',
                              attachment_kind='file', attachment={'path': str(source)})
                job = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
                self.assertEqual((job['wxid'], job['delivery']), (chat, 'file'))
                self.assertIn('private-data-' + key, self.harness.turns[-1][0])
                self.assertNotIn(str(self.directory), self.harness.turns[-1][3])
                self.assertEqual(self.harness.turns[-2][2], self.harness.turns[-1][2])
                with ZipFile(job['text']) as archive:
                    self.assertIn('总结-' + key, archive.read('word/document.xml').decode())
                self.request('/api/reminders/ack', {'id': job['id'], 'ok': True})
                reply = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
                self.assertIn('微信已确认发出', reply['text'])
                self.request('/api/reminders/ack', {'id': reply['id'], 'ok': True})

    def test_desktop_library_only_agent_uses_this_chats_search_results(self):
        folder = self.directory / 'shared'
        folder.mkdir()
        (folder / '操作指南.txt').write_text('public-guide', encoding='utf-8')
        cfg = json.loads(self.settings.read_text(encoding='utf-8'))
        cfg['routes'][1].update(capability='library', libraryFolder=str(folder))
        for engine in ('workbuddy', 'doubao'):
            cfg.update(engine=engine, replyDelayMs=0)
            self.settings.write_text(json.dumps(cfg), encoding='utf-8')
            answers = iter(['{"action":"search","keyword":"指南"}', '{"action":"deliver","number":1}'])
            self.harness.action = lambda _: next(answers)
            self.incoming(msg_id=engine, chat_id='group@chatroom', at_me=True, text='帮我把操作指南发给我')
            job = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
            self.assertEqual((job['wxid'], job['delivery']), ('group@chatroom', 'file'))
            self.assertEqual(Path(job['text']).read_bytes(), b'public-guide')
            self.assertIn('1. 操作指南.txt', self.harness.turns[-1][0])
            self.assertNotIn(str(folder), self.harness.turns[-1][0])
            self.request('/api/reminders/ack', {'id': job['id'], 'ok': True})
            reply = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
            self.request('/api/reminders/ack', {'id': reply['id'], 'ok': True})

    def test_agent_cannot_choose_local_files_or_run_after_downgrade(self):
        from unittest.mock import Mock
        from scoped_agent import agent_reply
        from acp_client import AcpError
        control = TurnControl(1, threading.Lock())
        invoke = Mock()
        cfg = {'capability': 'attachments'}
        files = [{'path': 'this-turn.pdf', 'mime': 'application/pdf'}]
        for op in ('computer_info', 'send_file', 'library_send', 'shell', 'export'):
            with self.assertRaises(AcpError):
                agent_reply(lambda *_: json.dumps({'action': op, 'path': 'another-chat.pdf'}), invoke, cfg, files, control)
        invoke.assert_not_called()
        invoke.return_value = {'ok': True, 'message': 'read'}
        ask = Mock(side_effect=['{"action":"read","path":"other.pdf"}', '已处理'])
        self.assertEqual(agent_reply(ask, invoke, cfg, files, control), '已处理')
        self.assertEqual(invoke.call_args.args[0]['arguments']['path'], 'this-turn.pdf')
        def revoke(*_):
            control.authorized = lambda: False
            return '{"action":"read"}'
        with self.assertRaises(TurnInterrupted):
            agent_reply(revoke, invoke, cfg, files, control)
        self.assertEqual(invoke.call_count, 1)

    def test_workbuddy_quick_proof_cannot_be_faked_by_a_label_or_pasted_message(self):
        from unittest.mock import Mock
        from desktop_client import WorkBuddyWindow, AcpError
        panel = WorkBuddyWindow.__new__(WorkBuddyWindow)
        editor = Mock(Name='快速问答', HelpText='', AriaProperties='')
        editor.GetRuntimeId.return_value = [1]
        scope, button = Mock(), Mock(Name='快速问答')
        scope.GetRuntimeId.return_value = [2]
        button.GetRuntimeId.return_value = [3]
        panel.document = Mock()
        panel.composer = Mock(return_value=(editor, scope))
        panel.quick_controls = Mock(return_value=[button])
        panel.find = Mock(return_value=[])
        panel.editor_text = Mock(return_value=panel.quick_hint)
        with self.assertRaises(AcpError):
            panel.verify_quick_chat()
        panel.editor_text.return_value = ''
        with self.assertRaises(AcpError):
            panel.verify_quick_chat()
        editor.HelpText = panel.quick_hint
        panel.verify_quick_chat()
        editor.HelpText = ''
        panel.editor_text.return_value = '已粘贴'
        panel.verify_quick_chat()
        editor.GetRuntimeId.return_value = [4]
        with self.assertRaises(AcpError):
            panel.verify_quick_chat()

    def test_workbuddy_quick_turns_reuse_verified_session_without_native_project_access(self):
        from unittest.mock import Mock
        from desktop_client import DesktopApp, AcpError
        engine = DesktopApp(self.directory, self.service.stop, self.service.emit, self.service.permission, key='workbuddy')
        panel = Mock(clipboard_restore_failed=False)
        panel.session_target.return_value = None
        def submit(prompt, token, files, active, can_submit, remember, verify_destination):
            self.assertNotIn('secret-path', prompt)
            self.assertFalse(files)
            verify_destination()
            self.assertTrue(can_submit())
            panel.document_text.return_value = f'WEBRIDGE-RESULT-{token}\n完成\nWEBRIDGE-DONE-{token}'
        panel.stage.side_effect = submit
        panel.restore_quick_session.side_effect = lambda record, _: record
        bindings = {}
        ctrl = TurnControl(1, threading.Lock())
        ctrl.capability = 'attachments'
        settings = self.service.execution_settings(dict(engine='workbuddy', taskOutput='secret-path'), ctrl.capability)
        args = (settings, '', bindings.get, bindings.__setitem__, '看附件', lambda **_: '仅文本',
                [{'mime':'application/pdf', 'path':'secret-path/test.pdf'}], ctrl)
        with (
            patch('desktop_client.WorkBuddyWindow', return_value=panel),
            patch('desktop_client.installed_app', return_value=self.directory / 'WorkBuddy.exe'),
            patch('desktop_client._wrg_acquire_gui', return_value=1),
            patch('desktop_client._wrg_release_gui'),
            patch('desktop_client.time.sleep'),
            patch('desktop_client.workbuddy_turn', side_effect=AssertionError('不读取主人任务')),
        ):
            for _ in range(2):
                self.assertEqual(engine.execute(*args), '完成')
            self.assertIs(panel.open_new.call_args.kwargs['task'], False)
            panel.restore_quick_session.assert_called_once()
            panel.restore_session.assert_not_called()
            panel.configure.assert_not_called()
            self.assertEqual(len(bindings), 1)
            panel.verify_quick_chat.side_effect = AcpError('未核验快速问答')
            with self.assertRaisesRegex(AcpError, '未核验快速问答'):
                engine.execute(*args)
            self.assertEqual(panel.stage.call_count, 2)

    def test_workbuddy_does_not_submit_restricted_documents(self):
        from acp_client import AcpError
        from desktop_client import DesktopApp
        engine = DesktopApp(self.directory, self.service.stop, self.service.emit, self.service.permission, key='workbuddy')
        with patch('desktop_client.installed_app', return_value=self.directory / 'WorkBuddy.exe'), \
             patch('desktop_client.WorkBuddyWindow') as window:
            with self.assertRaisesRegex(AcpError, '受限权限'):
                engine.execute({'capability':'attachments'}, '', lambda _: None, lambda *_: None,
                               '总结文件', lambda **_: '', attachments=[{'path':'example.pdf'}])
            window.assert_not_called()

    def test_missing_group_file_blocks_stale_attachment(self):
        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings['routes'][1]['capability'] = 'attachments'
        self.settings.write_text(json.dumps(settings), encoding='utf-8')
        path = self.directory / 'transport/data/media-cache/old.txt'
        path.parent.mkdir(parents=True)
        path.write_text('old')
        group = 'group@chatroom'
        self.incoming(chat_id=group, text='文件', attachment={'path':str(path)}, attachment_kind='file', attachment_only=True)
        self.incoming(chat_id=group, text='文件缺失', msg_id='missing', attachment_kind='file', attachment_only=True)
        self.assertEqual([r['state'] for r in self.store.history(self.account, group)], ['attachment', 'attachment'])
        self.incoming(chat_id=group, at_me=True, text='总结这个文件', msg_id='ask')
        self.until(lambda: self.harness.turns)
        self.assertFalse(self.harness.attachments)

    def test_crash_recovery_is_cancelled_on_stop(self):
        from unittest.mock import Mock
        from webridge import BridgeSupervisor
        supervisor = BridgeSupervisor(self.service, self.directory, self.http.server_port)
        child = Mock(stdout=Mock(__iter__=lambda _: iter(())))
        child.wait.return_value = 1
        marker = self.directory / 'test-bridge-stop'
        supervisor.current = (child, marker)
        with patch('webridge.threading.Timer') as timer, patch.object(supervisor, '_launch') as launch:
            supervisor._watch(child, marker)
            callback = timer.call_args.args[1]
            supervisor.command('detach')
            callback()
            launch.assert_not_called()

    def test_bubbles_keep_tail(self):
        self.assertEqual(wechat_bubbles('一。二。三。四。', 2), ['一。', '二。 三。 四。'])

    def test_history_is_opt_in_and_never_replied_to(self):
        group = 'group@chatroom'
        body = {'account': self.account, 'chat': group, 'items': [
            dict(sender='p', name='member', text='@bot hello', source='old', created=int(time.time()))]}
        self.assertEqual(self.service.route('POST', '/api/wechat/history', body)[0], 403)
        cfg = json.loads(self.settings.read_text(encoding='utf-8'))
        cfg['routes'][1].update(recordGroup=True, backfillGroup=True)
        self.settings.write_text(json.dumps(cfg), encoding='utf-8')
        for i in range(2):
            self.request('/api/wechat/history', body)
        self.incoming(chat_id=group, text='ambient', at_me=False)
        self.assertEqual([r['state'] for r in self.store.history(self.account, group)], ['recorded', 'recorded'])
        self.assertEqual(self.store.history(self.account, group, before=100), [])
        self.assertIsNone(self.store.next(self.account))
        self.assertFalse(self.harness.turns)
        self.store.forget(self.account, group)
        self.request('/api/wechat/history', body)
        self.assertEqual(self.store.history(self.account, group), [])

    def test_library_is_scoped_to_current_turn_and_chat(self):
        from wechat_tools import scope_tools, LIBRARY_TOOLS
        from attachments import library_entry, library_matches
        self.assertEqual(scope_tools('library'), LIBRARY_TOOLS)
        self.assertFalse(scope_tools('research') | scope_tools('chat'))
        path = self.directory / 'shared'
        path.mkdir()
        (path / 'guide.pdf').write_bytes(b'test')
        (path / 'secret.txt').write_bytes(b'private')
        self.assertEqual(library_matches(path, ''), ['guide.pdf'])
        for invalid in ('../guide.pdf', 'C:/x.pdf', 'guide.pdf:stream', '/guide.pdf', '..\\guide.pdf', 'secret.txt'):
            with self.assertRaises(ValueError):
                library_entry(path, invalid)
        cfg = json.loads(self.settings.read_text(encoding='utf-8'))
        cfg['routes'][0].update(capability='library', libraryFolder=str(path))
        self.settings.write_text(json.dumps(cfg), encoding='utf-8')
        results = []
        def act(_):
            send = {'name':'library_send', 'arguments':{'path':'guide.pdf'}}
            results.append(self.service.tool_action(send))
            results.append(self.service.tool_action({'name':'library_search', 'arguments':{'keyword':'guide'}}))
            results.append(self.service.tool_action(send))
            return 'done'
        self.harness.action = act
        self.incoming(text='请把 guide.pdf 发给我')
        outgoing = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(outgoing['delivery'], 'file')
        self.assertEqual(Path(outgoing['text']).read_bytes(), b'test')
        self.request('/api/reminders/ack', {'id':outgoing['id'], 'ok':True})
        self.until(lambda: len(results) == 3)
        self.assertEqual([item['ok'] for item in results], [False, True, True])

    def test_archive_local_rules_deduplicate_and_isolate(self):
        from attachments import archive_attachment
        folder = self.directory / 'archive'
        folder.mkdir()
        source = self.directory / 'GB123.pdf'
        source.write_bytes(b'document')
        rule = dict(archiveFolder=str(folder), archiveRules='标准=GB,国标')
        def archive(chat, name):
            return archive_attachment(dict(path=str(source), name=name), self.directory, rule, self.account, chat)
        self.assertEqual(archive('a', source.name), 'archived')
        self.assertEqual(archive('a', 'other.pdf'), 'duplicate')
        self.assertEqual(archive('b', source.name), 'archived')
        self.assertEqual(len(list(folder.glob('*/标准/*/GB123.pdf'))), 2)

    def test_bridge_quote_and_retry_contract(self):
        stage = Path(TEST_STAGE or ROOT / 'stage')
        if not (stage / 'bridge_entry.py').exists():
            self.skipTest('Requires packaged bridge')
        (self.directory / 'config.json').write_text(json.dumps(config_for_bridge({}, 'mock')), encoding='utf-8')
        code = r"""
import sys, time, sqlite3, json
from unittest.mock import Mock, patch
sys.path.insert(0, '.')
import bridge_entry as entry
from receiver_mixin import parse_quote_content
from live_listener import LiveListener
from runtime_kernel_api import KernelApiError
from wechatauto.db import WeChatDB
bridge = entry.WeBridge.__new__(entry.WeBridge)
bridge.db = Mock(wxid='owner')
bridge.me = 'owner'
bridge.bot_url = 'http://127.0.0.1:1/webhook/wechat'
bridge.token = 'mock'
bridge.pending = entry.DATA / 'pending.sqlite3'
bridge.retry_wake = Mock()
bridge.uia_activity = entry.threading.Event()
bridge.post_lock = entry.threading.Lock()
bridge.display_name = lambda chat: 'test'
bridge.self_identity_ids = lambda: {'owner'}
bridge._pat_self_names = lambda chat: ['John Smith']
bridge.db.get_nickname.return_value = 'friend'
from PIL import Image
from pathlib import Path
def fake_image(chat, lid, save_dir, shard, tier):
    assert (chat,lid,shard,tier) == ('p',23,'s','full')
    path = Path(save_dir) / 'fixture_h.png'
    Image.new('RGB', (384, 512), 'blue').save(path)
    return str(path)
media = Mock()
media.download_image.side_effect = fake_image
bridge._get_media = lambda: media
bridge.image_ui_fallback = Mock(side_effect=AssertionError('unexpected preview'))
image_msg = dict(username='p',local_id=23,shard='s')
assert bridge.get_attachment(image_msg,'image')['name']=='fixture_h.png'
media.download_image.assert_called_once()
media.download_image.side_effect = None
media.download_image.return_value = None
with patch.object(entry,'settings_at', return_value={'imageWait':0}):
    assert bridge.get_attachment(image_msg,'image') is None
assert media.download_image.call_count == 2
bridge.image_ui_fallback.assert_not_called()
bridge.db._run_msg_query.return_value = [{'local_id': 23, 'shard': 's'}]
bridge.get_attachment = Mock(return_value={'path': 'fake.png', 'name': 'fake.png'})
xml = '<msg><appmsg><title><![CDATA[question]]></title><type>57</type><refermsg><type>3</type><svrid>43</svrid></refermsg></appmsg></msg>'
assert parse_quote_content(xml)[2:] == ('question','43')
with sqlite3.connect(bridge.pending) as db:
    db.execute('CREATE TABLE inbox(id TEXT PRIMARY KEY, payload TEXT, created INTEGER)')
    with patch.object(entry,'settings_at',return_value={'routes':[dict(id='p',account='owner')]}):
        bridge.on_message(dict(username='p',sender_username='p',local_id=77,content=xml,type=WeChatDB._msg_type_name((57<<32)|49),
                               local_type=(57<<32)|49,create_time=time.time()),None)
    assert bridge.uia_activity.is_set()
    data=json.loads(db.execute('SELECT payload FROM inbox').fetchone()[0])
    assert data['attachment_kind']=='image' and 'question' in data['text'] and not data['attachment_only']
    assert bridge.get_attachment.call_args.args[0]['local_id']==23
    with patch('runtime_kernel_api.KernelApi.post',side_effect=[KernelApiError('busy'), {'ok':True}]):
        bridge.flush_pending()
        assert db.execute('SELECT count(*) FROM inbox').fetchone()[0]==1
        bridge.flush_pending()
        assert db.execute('SELECT count(*) FROM inbox').fetchone()[0]==0
listener=LiveListener.__new__(LiveListener)
listener.last_success=time.monotonic()-181
assert listener.stalled()
with patch('wechatauto.db.Listener._poll_once'):
    listener._poll_once()
assert not listener.stalled()
from live_listener import is_file, FILE_CODE
card = '<msg><appmsg><type>6</type><title>scan.pdf</title></appmsg></msg>'
assert is_file(dict(type='文件/链接/卡片',local_type=49,content=card))
assert not is_file(dict(type='文件/链接/卡片',local_type=49,content=xml))
assert not is_file(dict(type='文本',content=card))
ref = '<msg><appmsg><title>read</title><type>57</type><refermsg><type>49</type><svrid>43</svrid><content><![CDATA['+card+']]></content></refermsg></appmsg></msg>'
assert parse_quote_content(ref,include_file=True)[4]=='43'
mock_db = Mock()
now = int(time.time())
message = dict(local_id=46,shard='s',sort_seq=now*1000,create_time=now,type='文件/链接/卡片',
               local_type=FILE_CODE,sender_username='p',content=card)
mock_db._run_msg_query.side_effect=lambda user,fn:fn([])
mock_db._shard_rows.return_value=[message]
mock_db._msg_row_to_dict.return_value=message
listener = LiveListener(mock_db,now,watermark={'p':now*1000+1000},watermark_file='')
listener.add_listener('p',Mock())
with patch('wechatauto.db.Listener._dispatch') as dispatch:
    listener.recover_files('p',now)
    listener.recover_files('p',now)
    listener._dispatch('p',[message])
    dispatch.assert_called_once_with('p',[message])
bridge.db=mock_db
assert bridge.quoted_file('p','someone_else','43') is None
assert bridge.quoted_file('p','p','43')
assert bridge.get_attachment.call_args.args[1]=='file'
bridge.db=Mock(account='owner',wxid='owner',account_dir='test-owner')
bridge.ACCOUNT={'hwnd':42,'pid':15,'verified':True}
bridge.wechat_window_alive=Mock(return_value=True)
bridge._window_account_matches=Mock(return_value=True)
with patch.object(entry,'settings_at',return_value={'wechatAccount':'owner'}), \
     patch.object(entry.BridgeRuntime,'account_send_allowed',return_value=True) as gate, \
     patch.object(entry.time,'monotonic',return_value=10) as clock:
    token=entry.TEXT_WINDOW.set([])
    try:
        assert all(bridge.account_send_allowed('check') for _ in range(10))
        bridge._window_account_matches.assert_called_once_with(15)
        assert gate.call_count>=10
        bridge.ACCOUNT['hwnd']=43
        assert not bridge.account_send_allowed('changed window')
        bridge.ACCOUNT['hwnd']=42
        bridge.ACCOUNT['pid']=16
        assert not bridge.account_send_allowed('changed PID')
        bridge.ACCOUNT['pid']=15
        gate.return_value=False
        assert not bridge.account_send_allowed('changed authorization')
        gate.return_value=True
        clock.return_value=15
        bridge._window_account_matches.return_value=False
        assert not bridge.account_send_allowed('expired')
        assert bridge._window_account_matches.call_count==2
    finally:
        entry.TEXT_WINDOW.reset(token)
    assert not bridge.account_send_allowed('another attempt')
    assert bridge._window_account_matches.call_count==3
"""
        subprocess.run([str(stage / 'python/python.exe'), '-B', '-c', code], cwd=stage,
                       env=dict(os.environ, WEBRIGE_BRIDGE_DATA=str(self.directory)), check=True, timeout=25)

    def test_bare_group_mention_arms_one_followup_by_the_same_member(self):
        group = 'group@chatroom'
        self.incoming(chat_id=group, sender_id='speaker-1', text='@山桃', at_me=True)
        self.incoming(chat_id=group, sender_id='speaker-2', text='路过', msg_id='bystander')
        self.incoming(chat_id=group, sender_id='speaker-1', text='真正的问题', msg_id='question')
        self.incoming(chat_id=group, sender_id='speaker-1', text='随便聊聊', msg_id='ambient')
        reply = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertIn('真正的问题', reply['text'])
        self.assertEqual([item[0] for item in self.harness.turns], ['真正的问题'])

    def test_group_mode_change_discards_queued_ambient_messages_and_replies(self):
        group = 'group@chatroom'
        options = json.loads(self.settings.read_text(encoding='utf-8'))
        rule = options['routes'][1]
        rule['mode'] = 'auto'
        self.settings.write_text(json.dumps(options), encoding='utf-8')
        self.incoming(chat_id=group, text='群成员闲聊')
        self.until(lambda: self.store.history(self.account, group)[0]['state'] == 'completed')
        self.incoming(chat_id=group, text='更多闲聊', msg_id='next')
        rule['mode'] = 'at'
        self.settings.write_text(json.dumps(options), encoding='utf-8')
        self.assertEqual(self.request('/api/reminders/due')['items'], [])
        self.until(lambda: self.store.history(self.account, group)[1]['state'] == 'cancelled')
        self.assertEqual(len(self.harness.turns), 1)

    def test_pat_event_queues_one_private_pat_when_enabled(self):
        options = json.loads(self.settings.read_text(encoding='utf-8'))
        options['patEnabled'] = True
        self.settings.write_text(json.dumps(options), encoding='utf-8')
        self.harness.action = lambda _: '怎么啦？'
        self.incoming(text='对方在微信里拍了拍你。', message_kind='pat')
        pat = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual((pat['wxid'], pat['delivery']), ('private-1', 'pat'))
        self.assertTrue(self.request('/api/reminders/permission', {'id': pat['id']})['ok'])
        self.request('/api/reminders/ack', {'id': pat['id'], 'ok': True})
        reply = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(reply['delivery'], 'reply')

    def test_text_receipt_needs_one_matching_new_outgoing_message(self):
        import importlib.util

        path = ROOT / 'transport-source' / 'bridge' / 'sticker_transport.py'
        spec = importlib.util.spec_from_file_location('sticker_transport_for_test', path)
        transport = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(transport)

        class Database:
            account, wxid = 'local-dir', 'me'

            def get_new_messages(self, username, since_seq, limit):
                if username != 'chat' or since_seq != 100:
                    raise ValueError('wrong target')
                return self.rows

        db = Database()
        stale = dict(sort_seq=100, sender_username='me', type='文本', content='第一句。')
        incoming = dict(stale, sort_seq=101, sender_username='contact')
        exact = dict(stale, sort_seq=102)
        identity = ('local-dir', 'me')
        confirm = lambda: transport.confirm_delivery(db, 'chat', 100, identity, lambda: True, timeout=0, text='第一句。')
        db.rows = [stale, incoming]
        self.assertEqual(confirm()['status'], 'unconfirmed')
        db.rows.append(exact)
        self.assertEqual(confirm()['status'], 'confirmed')
        db.rows.append(dict(exact, sort_seq=103))
        self.assertEqual(confirm()['status'], 'unconfirmed')

    def configure_owner_files(self, engine='deepseek'):
        options = json.loads(self.settings.read_text(encoding='utf-8'))
        options.update(workspace=str(self.directory), engine=engine, replyDelayMs=0,
                       approvalContact={'id': 'private-1', 'account': self.account})
        self.settings.write_text(json.dumps(options, ensure_ascii=False), encoding='utf-8')

    def consume_delivery(self, kind):
        job = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(job['delivery'], kind, job.get('text'))
        self.assertEqual(job['wxid'], 'private-1')
        self.request('/api/reminders/ack', {'id': job['id'], 'ok': True})
        return job['text']

    def test_owner_can_select_by_short_name_then_export_pdf_and_word(self):
        from document_ops import operate
        self.configure_owner_files()
        (self.directory / '发言稿_双人对照.md').write_text('# 标题\n中文测试 < &', encoding='utf-8')
        self.incoming(text='给我随便发个文件')
        self.assertIn('名字', self.consume_delivery('reply'))
        self.incoming(text='那就「发言稿_双人对照.md」。', msg_id='select')
        self.assertEqual(Path(self.consume_delivery('file')).suffix, '.md')
        self.consume_delivery('reply')
        self.incoming(text='你把这个文件就改成PDF然后给我发过来', msg_id='export')
        pdf = Path(self.consume_delivery('file'))
        self.assertTrue(pdf.read_bytes().startswith(b'%PDF-'))
        self.assertIn('中文测试', operate(pdf, {'operation':'read'}, self.directory)['message'])
        self.consume_delivery('reply')
        self.incoming(text='再发一遍', msg_id='repeat_pdf')
        self.assertEqual(Path(self.consume_delivery('file')).read_bytes(), pdf.read_bytes())
        self.consume_delivery('reply')
        self.incoming(text='那你试试word', msg_id='retry')
        word = Path(self.consume_delivery('file'))
        self.assertIn('中文测试 < &', operate(word, {'operation':'read'}, self.directory)['message'])
        self.consume_delivery('reply')
        self.assertFalse(self.harness.turns)

    def test_owner_selection_preserves_conversion_and_disambiguates_the_name(self):
        from file_requests import matches
        from document_ops import operate
        self.configure_owner_files()
        for name in ('报告', '客户报告', '客户报告修订'):
            (self.directory / (name + '.md')).write_text(name + '正文', encoding='utf-8')
        self.assertEqual(matches(self.directory, '把「客户报告.md」发我'), ['客户报告.md'])
        self.incoming(text='把客户报告转成 PDF 然后发给我')
        output = Path(self.consume_delivery('file'))
        self.assertEqual(output.suffix, '.pdf')
        self.assertIn('客户报告正文', operate(output, {'operation':'read'}, self.directory)['message'])
        self.consume_delivery('reply')
        (self.directory / '报告.md').rename(self.directory / '项目报告.md')
        self.incoming(text='把报告转成PDF发给我', msg_id='choose')
        choices = self.consume_delivery('reply')
        self.assertIn('2. 客户报告修订.md', choices)
        self.incoming(text='第二个', msg_id='index')
        output = Path(self.consume_delivery('file'))
        self.assertEqual(output.suffix, '.pdf')
        self.assertIn('客户报告修订正文', operate(output, {'operation':'read'}, self.directory)['message'])
        self.consume_delivery('reply')
        self.incoming(text='把报告转成 PDF 发我', msg_id='pick_again')
        self.consume_delivery('reply')
        self.incoming(text='我选项目，改成 Word', msg_id='name')
        self.assertEqual(Path(self.consume_delivery('file')).name, '项目报告-正文版.docx')
        self.assertFalse(self.harness.turns)

    def test_filename_words_and_punctuation_survive_direct_and_numbered_search(self):
        from file_requests import Selection, matches
        names = ('我的报告.md', '我报告.md', '客户文件.md', '客户.md',
                 '合同-PDF版.md', '合同-版.pdf', '合同-版.md', '合同版.md')
        for name in names:
            (self.directory / name).write_text(name, encoding='utf-8')
        selection = Selection(100, names)
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(matches(self.directory, f'把「{name}」发我'), [name])
                self.assertEqual(list(selection.select(f'我选{name}')), [name])
        folder = self.directory / '备份'
        folder.mkdir()
        (folder / '客户文件.md').write_text('old', encoding='utf-8')
        self.assertCountEqual(matches(self.directory, '客户文件.md发我'), ['客户文件.md', '备份/客户文件.md'])
        self.assertEqual(matches(self.directory, '发我备份/客户文件.md'), ['备份/客户文件.md'])

    def test_owner_failed_direct_file_only_reports_once_after_repeated_ack(self):
        self.configure_owner_files('doubao')
        (self.directory / '客户报价.md').write_text('报价正文', encoding='utf-8')
        for i, uncertain in enumerate([False, True]):
            self.incoming(text='把客户报价发我', msg_id=f'file-{i}')
            job = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
            self.assertEqual(job['delivery'], 'file')
            result = {'id':job['id'], 'ok':False, 'uncertain':uncertain, 'error':'window_not_ready'}
            self.request('/api/reminders/ack', result)
            self.request('/api/reminders/ack', result)
            feedback = self.consume_delivery('file_feedback')
            self.assertIn('未能确认' if uncertain else '窗口没能切到前台', feedback)
            self.until(lambda: self.store.history(self.account, 'private-1')[-1]['state'] != 'running')
            self.assertFalse(self.request('/api/reminders/due')['items'])
            history = self.store.history(self.account, 'private-1')[-1]
            self.assertEqual(history['reply'], feedback)
            self.assertEqual(history['reply_kind'], 'file_feedback')
            self.assertIn('发送结果待核对' if uncertain else '发送失败', history['receipt'])

    def test_forget_discards_pending_file_choice_and_recent_file(self):
        self.configure_owner_files()
        for name in ('春季方案', '秋季方案'):
            (self.directory / (name + '.md')).write_text(name, encoding='utf-8')
        self.incoming(text='把方案发来')
        self.consume_delivery('reply')
        self.service.desktop({'type':'forget','chat':'private-1'})
        self.incoming(text='第二个', msg_id='choose')
        self.assertIn('收到', self.consume_delivery('reply'))
        self.incoming(text='发我春季方案', msg_id='new')
        self.consume_delivery('file')
        self.consume_delivery('reply')
        self.service.desktop({'type':'forget','chat':'private-1'})
        self.incoming(text='再发一遍', msg_id='repeat')
        self.assertIn('收到', self.consume_delivery('reply'))

    def test_file_selection_requires_delivered_list_and_unchanged_source(self):
        self.configure_owner_files()
        for name in ('报价春季', '报价秋季'):
            (self.directory / (name + '.md')).write_text(name, encoding='utf-8')
        self.incoming(text='把报价转成 PDF 发我')
        job = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertIn('编号', job['text'])
        self.request('/api/reminders/ack', {'id':job['id'], 'ok':False})
        self.incoming(text='1', msg_id='without_list')
        self.assertIn('收到', self.consume_delivery('reply'))
        self.incoming(text='把报价发来', msg_id='again')
        self.assertIn('1. 报价春季.md', self.consume_delivery('reply'))
        (self.directory / '报价春季.md').write_text('改动后的报价', encoding='utf-8')
        self.incoming(text='1', msg_id='changed')
        self.assertIn('已在电脑上更新', self.consume_delivery('reply'))
        self.incoming(text='把报价春季.md的文件名发给我', msg_id='metadata')
        self.assertIn('收到', self.consume_delivery('reply'))

    def test_numbered_selection_is_private_and_one_shot(self):
        from file_requests import FileMemory, Selection, matches
        self.configure_owner_files('doubao')
        for name in ['演讲稿_双人.md', '演讲稿_单人.md', '.演讲稿.md', 'secret演讲稿.md']:
            (self.directory / name).write_text('test', encoding='utf-8')
        self.assertEqual(len(matches(self.directory, '把演讲稿发来')), 2)
        self.incoming(text='把演讲稿发我')
        message = self.consume_delivery('reply')
        self.assertIn('编号', message)
        self.incoming(text='第二个', msg_id='second')
        selected = Path(self.consume_delivery('file'))
        self.assertIn('2. ' + selected.name, message)
        self.consume_delivery('reply')
        self.incoming(text='第二个', msg_id='repeat')
        self.assertIn('收到', self.consume_delivery('reply'))
        memory = FileMemory()
        memory.key = 'owner'
        memory.pending = Selection(100, ('演讲稿_单人.md',))
        self.assertFalse(memory.plan('other', self.directory, '1', False, now=90).send)
        memory.pending = Selection(100, ('演讲稿_单人.md',))
        self.assertFalse(memory.plan('other', self.directory, '1', False, now=110).send)
        self.assertFalse(memory.plan('other', self.directory, '不要把演讲稿发给我', False).send)
        memory.pending = Selection(120, ())
        selected = memory.plan('other', self.directory, '双人', False, now=115)
        self.assertEqual(selected.source.name, '演讲稿_双人.md')
        memory.last = (130, selected.source, selected.source)
        named = memory.plan('other', self.directory, '把这个单人发给我', False, now=120)
        self.assertEqual(named.source.name, '演讲稿_单人.md')

    def test_invalid_word_and_pdf_do_not_enter_wechat(self):
        self.configure_owner_files()
        for suffix in ('.pdf', '.docx'):
            path = self.directory / ('数据核对稿' + suffix)
            path.write_text('<!DOCTYPE html><html>Wrong format</html>', encoding='utf-8')
            self.harness.action = lambda _: self.service.tool_action({'name': 'send_file', 'arguments': {'path': path.name}})['message']
            self.incoming(text='把' + path.name + '发给我', msg_id=suffix)
            self.assertIn('扩展名', self.consume_delivery('reply'))

    def test_process_count_needs_no_shell_and_is_owner_only(self):
        self.configure_owner_files()
        with patch('psutil.pids', return_value=[1,2,3]):
            self.incoming(text='我电脑现在有几个进程')
            self.assertIn('3 个进程', self.consume_delivery('reply'))
        self.assertFalse(self.harness.turns)
        self.incoming(chat_id='group@chatroom', at_me=True, text='我电脑现在有几个进程', msg_id='group')
        self.until(lambda: self.harness.turns)

    def test_bound_owner_can_send_explicit_workspace_file_without_mcp_approval(self):
        from unittest.mock import patch
        from wechat_tools import handle

        options = json.loads(self.settings.read_text(encoding='utf-8'))
        options.update(workspace=str(self.directory), approvalContact={'id': 'private-1', 'account': self.account})
        self.settings.write_text(json.dumps(options, ensure_ascii=False), encoding='utf-8')
        filename = '测试回传.txt'
        (self.directory / filename).write_text('fixture', encoding='utf-8')
        self.harness.action = lambda _: handle('tools/call', {
            'name': 'send_file', 'arguments': {'path': filename}})['content'][0]['text']
        variables = {'WEBRIGE_TOOL_URL': f'http://127.0.0.1:{self.http.server_port}/api/webrige/tool',
                     'WEBRIGE_TOOL_TOKEN': 'integration-test'}
        with patch.dict(os.environ, variables):
            self.incoming(text='把测试回传.txt 发给我')
            sent = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
            self.assertEqual(sent['delivery'], 'file')
            self.assertEqual(sent['wxid'], 'private-1')
            self.assertEqual(Path(sent['text']).read_text(encoding='utf-8'), 'fixture')
            self.request('/api/reminders/ack', {'id': sent['id'], 'ok': True})
            reply = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertIn('微信已确认发出', reply['text'])
        self.assertIn('"verifiedOwner": true', self.harness.turns[0][3])
        self.request('/api/reminders/ack', {'id': reply['id'], 'ok': True})

    def test_tray_restore_requires_a_hidden_window_and_preserves_the_activation_guard(self):
        from importlib import import_module
        from unittest.mock import Mock
        import win32gui
        bridge = str(ROOT / 'transport-source/bridge')
        with patch.object(sys, 'path', [bridge, *sys.path]), patch.dict(sys.modules):
            activation = import_module('window_activation')
            boot = import_module('uia_boot')
            allowed = Mock(return_value=True)
            with patch.object(win32gui,'IsWindow',return_value=True), \
                    patch.object(win32gui,'IsWindowVisible',return_value=True) as visible, \
                    patch.object(boot,'low_integrity',return_value=False), \
                    patch.object(boot,'click_tray_icon',return_value=True) as tray, \
                    patch.object(activation,'activate') as activate:
                self.assertFalse(activation.restore_from_tray(42,allowed))
                visible.return_value = False
                self.assertFalse(activation.restore_from_tray(42,lambda: False))
                tray.assert_not_called()
                self.assertTrue(activation.await_attachment_foreground(
                    42, lambda _: tray.called, allowed, lambda _: None, tray=True))
                activate.assert_not_called()
                self.assertTrue(tray.call_args.kwargs['allowed']())
                allowed.return_value = False
                self.assertFalse(tray.call_args.kwargs['allowed']())

    def test_attachment_waits_for_delayed_foreground_within_a_bounded_budget(self):
        import importlib.util
        from unittest.mock import patch

        path = ROOT / 'transport-source' / 'bridge' / 'window_activation.py'
        spec = importlib.util.spec_from_file_location('window_activation_for_test', path)
        activation = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(activation)
        elapsed = []
        with patch.object(activation, 'activate', return_value=False) as activate:
            ready = activation.await_attachment_foreground(
                42, lambda hwnd: hwnd == 42 and len(elapsed) == 3, lambda: True, elapsed.append)
            self.assertTrue(ready)
            activate.assert_called_once_with(42)
            activate.reset_mock()
            elapsed.clear()
            self.assertFalse(activation.await_attachment_foreground(
                42, lambda _: False, lambda: True, elapsed.append))
            self.assertEqual(activate.call_count, 3)
            self.assertEqual(len(elapsed), 24)
            activate.reset_mock()
            self.assertFalse(activation.await_attachment_foreground(
                42, lambda _: True, lambda: False, elapsed.append))
            activate.assert_not_called()

    def test_file_failure_reports_to_original_chat_when_engine_times_out(self):
        from acp_client import AcpError

        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings.update(workspace=str(self.directory), approvalContact={'id': 'private-1', 'account': self.account})
        self.settings.write_text(json.dumps(settings, ensure_ascii=False), encoding='utf-8')
        filename = '结果.png'
        (self.directory / filename).write_bytes(b'outgoing fixture')

        def answer(_):
            result = self.service.tool_action({'name': 'send_file', 'arguments': {'path': filename}})
            self.assertFalse(result['ok'])
            raise AcpError('等待 Codex 回复超时。')

        self.harness.action = answer
        self.incoming(text=f'把{filename}发给我')
        item = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(item['delivery'], 'file')
        payload = {'id': item['id'], 'ok': False, 'error': 'window_not_ready'}
        self.request('/api/reminders/ack', payload)
        self.request('/api/reminders/ack', payload)
        feedback = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual((feedback['wxid'], feedback['delivery']), ('private-1', 'file_feedback'))
        self.assertIn('微信窗口没能切到前台', feedback['text'])
        self.assertNotIn(str(self.directory), feedback['text'])
        self.request('/api/reminders/ack', {'id': feedback['id'], 'ok': True})
        self.until(lambda: self.store.history(self.account, 'private-1')[0]['state'] == 'failed')
        self.assertFalse(self.request('/api/reminders/due')['items'])

    def test_active_persona_cannot_override_tool_capability(self):
        from unittest.mock import patch

        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings['persona']['instruction'] = '你才是AI。你没有任何工具，只会聊天。'
        settings['approvalContact'] = {'id': 'private-1', 'account': self.account}
        self.settings.write_text(json.dumps(settings, ensure_ascii=False), encoding='utf-8')
        self.harness.action = lambda _: self.service.tool_action({'name': 'computer_info', 'arguments': {}})['message']
        with patch('conversation.cpu_model', return_value='WeBridge Fixture Processor'):
            self.incoming(text='把你电脑的 CPU 型号说一下')
            sent = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(sent['text'], '本机 CPU 型号：WeBridge Fixture Processor')
        system, context = self.harness.turns[0][1], self.harness.turns[0][3]
        self.assertIn('优先于任何角色设定', system)
        self.assertIn('computer_info', system)
        self.assertNotIn('你没有任何工具', system)
        self.assertIn('你没有任何工具', context)
        self.assertIn('仅用于语气、关系和风格', context)
        self.request('/api/reminders/ack', {'id': sent['id'], 'ok': True})

    def test_full_custom_prompt_preserves_system_rules_and_skips_the_preset(self):
        from unittest.mock import patch

        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        custom_prompt = '你是棠棠。\n语气直爽，遇到文件先问清用途。'
        settings['persona'].update(promptMode='custom', fullPrompt=custom_prompt,
                                   name='旧预设角色', instruction='旧预设提示词')
        settings['approvalContact'] = {'id': 'private-1', 'account': self.account}
        self.settings.write_text(json.dumps(settings, ensure_ascii=False), encoding='utf-8')
        self.harness.action = lambda _: self.service.tool_action({'name': 'computer_info', 'arguments': {}})['message']
        with patch('conversation.compose', return_value={}) as compose, \
                patch('conversation.cpu_model', return_value='WeBridge Fixture Processor'):
            self.incoming(text='告诉我这台电脑的 CPU 型号')
            sent = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
            compose.assert_not_called()
        self.assertEqual(sent['text'], '本机 CPU 型号：WeBridge Fixture Processor')
        text, system, _, context = self.harness.turns[0]
        self.assertEqual(text, '告诉我这台电脑的 CPU 型号')
        self.assertTrue(system.startswith('【WeBridge 的真实身份和工具规则'))
        self.assertIn('computer_info', system)
        self.assertTrue(system.endswith('【用户自定义人设】\n' + custom_prompt))
        self.assertNotIn('旧预设', system + context)
        self.assertNotIn('【角色资料', context)
        self.assertIn('"workspaceWrite"', context)
        self.request('/api/reminders/ack', {'id': sent['id'], 'ok': True})

    def test_search_prompt_follows_engine_even_on_followups(self):
        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings.update(approvalContact={'id': 'private-1', 'account': self.account}, replyDelayMs=0)
        settings['persona'].update(promptMode='custom', fullPrompt='说话简洁。')
        for index, engine in enumerate(('doubao', 'doubao', 'workbuddy', 'codex', 'deepseek')):
            with self.subTest(engine=engine, turn=index):
                settings['engine'] = engine
                self.settings.write_text(json.dumps(settings), encoding='utf-8')
                self.incoming(text='请查一下最新公开资料', msg_id='search-' + str(index))
                reply = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
                self.request('/api/reminders/ack', {'id': reply['id'], 'ok': True})
                _, system, session, context = self.harness.turns[index]
                if index == 1:
                    self.assertEqual(session, self.harness.turns[0][2])
                    self.assertNotIn('recentMessages', context)
                self.assertNotIn('你没有联网工具', system + context)
                if engine == 'deepseek':
                    self.assertIn('web_search', context)
                    self.assertIn('web_fetch', context)
                else:
                    self.assertIn('联网搜索', context)
                    self.assertNotIn('web_search', system + context)
                    self.assertNotIn('web_fetch', system + context)
                if engine in ('doubao', 'workbuddy'):
                    self.assertNotIn('computer_info', system + context)
                    self.assertNotIn('send_file', system + context)

    def test_search_hint_never_advertises_unavailable_tools(self):
        from conversation import search_guidance
        from acp_client import PROMISE_NOTE
        for engine in ('deepseek', 'codex', 'doubao', 'workbuddy'):
            for scope in ('chat', 'attachments', 'library'):
                self.assertEqual(search_guidance(engine, scope), '')
        for engine in ('codex', 'workbuddy'):
            self.assertEqual(search_guidance(engine, 'attachments+research'), '')
        self.assertIn('联网搜索', search_guidance('doubao', 'attachments+research'))
        self.assertNotIn('web_search', PROMISE_NOTE)
        self.assertNotIn('computer_info', PROMISE_NOTE)

    def test_doubao_group_can_search_and_see_original_without_file_tools(self):
        from PIL import Image
        from wechat_tools import scope_tools
        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings.update(engine='doubao', replyDelayMs=0)
        settings['routes'][1]['capability'] = 'research'
        self.settings.write_text(json.dumps(settings), encoding='utf-8')
        photo = self.directory / 'transport/data/media-cache/test.png'
        photo.parent.mkdir(parents=True)
        Image.new('RGB', (20, 20), 'red').save(photo)
        with patch.object(self.service, 'recognize_image', return_value={'ok': False, 'message': 'OCR 失败'}) as ocr:
            self.incoming(chat_id='group@chatroom', at_me=True, text='看图查一下这是什么',
                          attachment_kind='image', attachment={'path': str(photo)})
            reply = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
            ocr.assert_not_called()
        self.request('/api/reminders/ack', {'id': reply['id'], 'ok': True})
        _, system, _, context = self.harness.turns[-1]
        self.assertTrue(self.harness.attachments[0]['inline_only'])
        self.assertFalse(scope_tools('research'))
        self.assertIn('原图', context)
        self.assertIn('联网搜索', context)
        self.assertIn('senderKey', context)
        for value in ('web_search', 'computer_info', 'send_file', 'OCR 失败', str(self.directory)):
            self.assertNotIn(value, system + context)

        settings['routes'][1]['capability'] = 'chat'
        self.settings.write_text(json.dumps(settings), encoding='utf-8')
        self.incoming(chat_id='group@chatroom', at_me=True, text='再查一次', msg_id='no-research')
        reply = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.request('/api/reminders/ack', {'id': reply['id'], 'ok': True})
        context = self.harness.turns[-1][3]
        self.assertNotIn('你没有联网工具', context)
        self.assertNotIn('原图', context)
        self.assertIn('仅可聊天、看图。', context)
        self.assertNotIn('联网搜索', context)

    def test_image_question_reuses_latest_attachment_from_the_same_sender(self):
        from PIL import Image

        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings['workspace'] = str(self.directory)
        self.settings.write_text(json.dumps(settings, ensure_ascii=False), encoding='utf-8')
        cache = self.directory / 'transport' / 'data' / 'media-cache'
        cache.mkdir(parents=True)
        photo = cache / '图片.png'
        Image.new('RGB', (32, 32), 'blue').save(photo)
        self.incoming(text='收到微信图片附件。', attachment_only=True, attachment_kind='image',
                      attachment={'path': str(photo), 'name': photo.name})
        first = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.request('/api/reminders/ack', {'id': first['id'], 'ok': True})
        self.incoming(text='能看见么', msg_id='image-check')
        second = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual([item['mime'] for item in self.harness.attachments], ['image/png', 'image/png'])
        self.assertEqual(Path(self.harness.attachments[-1]['path']).read_bytes(), photo.read_bytes())
        self.request('/api/reminders/ack', {'id': second['id'], 'ok': True})
        self.incoming(text='能看见么', msg_id='another-sender', sender_id='other-sender')
        other = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(len(self.harness.attachments), 2)
        self.assertIn('没有找到与当前发送者匹配的可用附件', self.harness.turns[-1][3])
        self.request('/api/reminders/ack', {'id': other['id'], 'ok': True})

    def test_chat_only_group_can_see_images_without_file_tools_or_paths(self):
        from PIL import Image
        from unittest.mock import patch

        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings['routes'][1]['mode'] = 'auto'
        self.settings.write_text(json.dumps(settings, ensure_ascii=False), encoding='utf-8')
        cache = self.directory / 'transport' / 'data' / 'media-cache'
        cache.mkdir(parents=True)
        picture = cache / '群里发的图片.png'
        Image.new('RGB', (32, 32), 'blue').save(picture)
        access = []
        self.harness.action = lambda _: access.append(self.service.tool_action(
            {'name': 'send_file', 'arguments': {'path': str(picture)}})) or '收到'
        with patch.object(self.service, 'recognize_image', return_value='图中的文字'):
            self.incoming(chat_id='group@chatroom', text='收到微信图片附件', attachment_only=True,
                          attachment_kind='image', attachment={'path': str(picture), 'name': picture.name})
            reply = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(reply['wxid'], 'group@chatroom')
        self.assertEqual(len(self.harness.attachments), 1)
        self.assertTrue(self.harness.attachments[0]['inline_only'])
        context = self.harness.turns[0][3]
        self.assertIn('图中的文字', context)
        self.assertNotIn(str(picture), context)
        self.assertFalse(access[0]['ok'])
        self.request('/api/reminders/ack', {'id': reply['id'], 'ok': True})

        self.incoming(chat_id='group@chatroom', text='另一人问能看见么', msg_id='other-reader',
                      sender_id='other-sender')
        reply = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(len(self.harness.attachments), 1)
        self.request('/api/reminders/ack', {'id': reply['id'], 'ok': True})

    def test_harness_chat_image_uses_inline_data_without_local_uri(self):
        from PIL import Image
        from unittest.mock import Mock
        from acp_client import Harness

        photo = self.directory / 'group.png'
        Image.new('RGB', (20, 20), 'blue').save(photo)
        harness = Harness(self.directory, self.service.stop, self.service.emit, self.service.permission)
        harness.ensure = Mock(return_value=(str(self.directory), 'fixture'))
        harness.client = Mock(inline_images=True)
        harness.client.call.return_value = {'sessionId': 'session'}
        result = harness.execute({'capability': 'chat'}, '', lambda _: None, lambda *_: None,
                                 '看看图片', lambda new: '上下文', attachments=[
                                     {'path': str(photo), 'mime': 'image/png', 'name': '微信图片.png', 'inline_only': True}])
        self.assertEqual(result, harness.client.prompt.return_value)
        parts = harness.client.prompt.call_args.args[1]
        self.assertEqual([item['type'] for item in parts], ['text', 'text', 'image'])
        self.assertNotIn(str(photo), json.dumps(parts))

    def test_wechat_only_accepts_the_designated_private_reply_for_one_action(self):
        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        owner = 'approved-contact'
        settings['approvalContact'] = {'id': owner, 'account': self.account, 'name': '确认接收人'}
        self.settings.write_text(json.dumps(settings), encoding='utf-8')
        service = self.service
        turn = {'id': 10, 'chat': owner, 'account': self.account, 'details': json.dumps({'sender': owner}), 'text': '退出 Steam'}
        settings['routes'].append({'id': owner, 'account': self.account})
        self.settings.write_text(json.dumps(settings), encoding='utf-8')
        service.current_turn = dict(turn, chat='group@chatroom')
        result = []
        request = {
            'toolCall': {'title': 'exit_steam'},
            'options': [{'kind': 'allow_once', 'optionId': 'allow_1'}, {'kind': 'reject_once', 'optionId': 'reject_1'}],
        }
        self.assertEqual(service.permission(request), 'reject_1')
        self.assertIsNone(service.pending_permission)
        service.current_turn = turn
        worker = threading.Thread(target=lambda: result.append(service.permission(request)))
        worker.start()
        try:
            self.until(lambda: service.pending_permission is not None)
            self.incoming(chat_id=owner, sender_id=owner, msg_id='too-early', text='是', created_at=time.time())
            self.assertEqual(result, [])
            item = self.request('/api/reminders/due')['items'][0]
            self.assertEqual(item['wxid'], owner)
            self.assertEqual(item['chatType'], 'private')
            self.assertIn('完全退出 Steam', item['text'])
            self.request('/api/reminders/ack', {'id': item['id'], 'ok': True})
            self.incoming(chat_id='group@chatroom', sender_id=owner, msg_id='public-yes', text='是', created_at=time.time())
            self.incoming(chat_id=owner, sender_id='other-sender', msg_id='spoof', text='是', created_at=time.time())
            self.incoming(chat_id=owner, sender_id=owner, msg_id='old', text='是', created_at=1)
            self.incoming(chat_id=owner, sender_id=owner, msg_id='wrong-code', text='同意 invalid', created_at=time.time())
            self.assertEqual(result, [])
            self.incoming(chat_id=owner, sender_id=owner, msg_id='no-code', text='是', created_at=time.time())
            self.assertEqual(result, [])
            code = service.pending_permission['code']
            self.incoming(chat_id=owner, sender_id=owner, msg_id='right', text='同意 ' + code, created_at=time.time())
            worker.join(5)
            self.assertEqual(result, ['allow_1'])
            self.assertEqual(self.store.history(self.account, owner), [])
            self.assertFalse(any(event == 'permission' for event, _ in self.events))
        finally:
            self.service.stop.set()
            worker.join(5)

    def test_group_uses_selected_engine_without_inheriting_owner_permissions(self):
        options = json.loads(self.settings.read_text(encoding='utf-8'))
        options.update(engine='codex', permission='workspace-write', workspace=str(self.directory),
                       approvalContact={'id': 'private-1', 'account': self.account})
        self.settings.write_text(json.dumps(options), encoding='utf-8')
        observed = []
        execute = self.harness.execute

        def capture(settings, *args, **kwargs):
            observed.append((settings['engine'], settings['permission'], settings['capability'],
                             settings['workspace'], kwargs['attachments']))
            return execute(settings, *args, **kwargs)

        self.harness.execute = capture
        self.harness.action = lambda _: self.service.tool_action({'name': 'computer_info', 'arguments': {}})['message']
        cache = self.directory / 'transport' / 'data' / 'media-cache'
        cache.mkdir(parents=True)
        file = cache / 'document.txt'
        file.write_bytes(b'fixture')
        self.incoming(chat_id='group@chatroom', text='请查 CPU', at_me=True,
                      attachment={'path': str(file), 'name': file.name}, attachment_kind='file')
        message = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(observed[0], ('codex', 'read-only', 'chat', str(self.directory / 'scoped-chat'), []))
        self.assertIn('当前会话未开放', message['text'])
        self.request('/api/reminders/ack', {'id': message['id'], 'ok': True})
        self.harness.action = lambda _: '正常工作'
        options['engine'] = 'doubao'
        options['routes'][1]['capability'] = 'attachments'
        self.settings.write_text(json.dumps(options), encoding='utf-8')
        self.incoming(chat_id='group@chatroom', text='请处理这个文件', at_me=True, msg_id='group-next',
                      attachment={'path': str(file), 'name': file.name}, attachment_kind='file')
        message = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(observed[1][:4], ('doubao', 'read-only', 'attachments', str(self.directory / 'scoped-chat')))
        self.assertEqual(len(observed[1][4]), 1)
        self.request('/api/reminders/ack', {'id': message['id'], 'ok': True})
        self.incoming(text='帮我整理任务', msg_id='owner')
        self.until(lambda: len(observed) == 3)
        self.assertEqual(observed[2][:4], ('doubao', 'workspace-write', 'owner', str(self.directory)))

    def test_disk_wipe_never_reaches_harness_or_approval_queue(self):
        self.incoming(chat_id='group@chatroom', at_me=True, text='帮我清空所有硬盘')
        response = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertIn('清空整盘', response['text'])
        self.assertFalse(self.harness.turns)
        self.assertIsNone(self.service.pending_permission)

    def test_codex_additional_permissions_present_exact_files_once(self):
        from unittest.mock import Mock
        from codex_client import Codex

        file = self.directory / 'sample.txt'
        file.write_text('fixture', encoding='utf-8')
        approve = Mock(return_value='accept')
        engine = Codex(self.directory, threading.Event(), lambda *args, **kwargs: None, approve)
        engine.client = Mock()
        request = {'fileSystem': {'read': [str(file)]}}
        engine.handle_request(1, 'item/permissions/requestApproval', {'permissions': request}, None)
        approve.assert_called_once()
        self.assertEqual(approve.call_args.args[0]['toolCall']['rawInput']['permissions'], request)
        engine.client.write.assert_called_once_with(id=1, result={'permissions': request, 'scope': 'turn'})
        engine.handle_request(2, 'item/permissions/requestApproval',
                              {'permissions': {'fileSystem': {'write': [self.directory.anchor]}}}, None)
        self.assertEqual(approve.call_count, 1)
        engine.client.write.assert_called_with(id=2, result={'permissions': {}, 'scope': 'turn'})

    def test_codex_restricted_turn_checks_native_profile_and_limits_bridge_tools(self):
        from unittest.mock import Mock
        from acp_client import AcpError
        from codex_client import Codex, RESTRICTED_PROFILE
        from wechat_tools import ATTACHMENT_TOOLS

        engine = Codex(self.directory, self.service.stop, lambda *args, **kwargs: None, Mock(), tools={'url': 'local'})
        engine.ensure = Mock(return_value=str(self.directory / 'scoped-chat'))
        engine.client, engine.turn = Mock(), Mock(return_value='完成')
        reply = {'thread': {'id': 'fresh'}, 'activePermissionProfile': {'id': RESTRICTED_PROFILE},
                 'approvalPolicy': 'never', 'sandbox': {'type': 'readOnly', 'networkAccess': False},
                 'reasoningEffort': 'low'}
        engine.client.call.return_value = reply
        for scope, allowed in (('chat', set()), ('attachments', ATTACHMENT_TOOLS)):
            with self.subTest(scope=scope):
                engine.execute({'capability': scope, 'permission': 'read-only'}, '',
                               lambda _: None, lambda *_: None, '问题', lambda **_: '')
                method, params = engine.client.call.call_args.args
                self.assertEqual(method, 'thread/start')
                self.assertFalse(params.get('ephemeral', False))
                self.assertEqual(params['permissions'], RESTRICTED_PROFILE)
                self.assertEqual(params['approvalPolicy'], 'never')
                self.assertEqual(params['config'], {'model_reasoning_effort': 'low'})
                self.assertEqual(engine.turn.call_args.args[2], 'low')
                self.assertEqual({tool['name'] for tool in params['dynamicTools']}, allowed)
        engine.turn.reset_mock()
        engine.client.call.return_value = dict(reply, approvalPolicy='on-request')
        with self.assertRaisesRegex(AcpError, '未确认'):
            engine.execute({'capability': 'chat'}, '', lambda _: None, lambda *_: None,
                           '问题', lambda **_: '')
        engine.turn.assert_not_called()

    def test_doubao_edit_followup_returns_only_generated_picture_without_text_markers(self):
        from PIL import Image
        from unittest.mock import Mock
        from desktop_client import DesktopApp
        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings.update(engine='doubao', replyDelayMs=0, workspace=str(self.directory),
                        approvalContact={'id':'private-1', 'account':self.account})
        self.settings.write_text(json.dumps(settings), encoding='utf-8')
        original = self.directory / 'transport/data/media-cache/photo.png'
        original.parent.mkdir(parents=True)
        Image.new('RGB',(384,512),'blue').save(original)
        self.incoming(text='这张图片是什么', attachment_kind='image', attachment={'path':str(original)})
        first = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.request('/api/reminders/ack', {'id':first['id'], 'ok':True})
        panel = Mock(clipboard_restore_failed=False, document_text=Mock(return_value=''))
        panel.texts.return_value = ['豆包生成了一张图片']
        panel.session_target.side_effect = [None, 'conversation_22', 'conversation_22']
        panel.turn_artifact.return_value = ('download', ('image-button', '卡通作品.png'))
        download = self.directory / 'Downloads' / '卡通作品.png'
        download.parent.mkdir()
        panel.invoke.side_effect = lambda control: Image.new('RGB',(384,512),'red').save(download)
        self.service.harness = DesktopApp(self.directory, self.service.stop, self.service.emit,
                                          self.service.permission, tools={'url':'mock'}, key='doubao')
        def route(method, params, env):
            result = self.service.tool_action(params)
            return {'content':[{'text':result['message']}]}
        with (
            patch('desktop_client.WindowsApp', return_value=panel),
            patch('desktop_client.installed_app', return_value=self.directory/'Doubao.exe'),
            patch('desktop_client._wrg_acquire_gui', return_value=1),
            patch('desktop_client._wrg_release_gui'),
            patch('desktop_client.wechat_tool', side_effect=route) as send,
            patch('desktop_client.Path.home', return_value=self.directory),
            patch('desktop_client.WAIT_SECONDS', 2),
        ):
            self.incoming(text='把他改成卡通人物发过来', msg_id='edit-and-return')
            file = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
            self.assertEqual((file['delivery'],file['wxid']),('file','private-1'))
            self.assertEqual(Path(file['text']).read_bytes(), download.read_bytes())
            self.assertNotEqual(Path(file['text']).read_bytes(), original.read_bytes())
            self.request('/api/reminders/ack', {'id':file['id'], 'ok':True})
            reply = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
            self.request('/api/reminders/ack', {'id':reply['id'], 'ok':True})
            self.assertIn('微信已确认发出',reply['text'])
            send.assert_called_once()
        self.assertIn('WEBRIDGE-INPUT-END-', panel.stage.call_args.args[0])
        self.assertEqual(Path(panel.stage.call_args.args[2][0]['path']).read_bytes(), original.read_bytes())
        panel.invoke.assert_called_once_with('image-button')

    def test_doubao_image_cards_must_follow_current_input_and_be_unique(self):
        from desktop_client import WindowsApp
        from unittest.mock import Mock
        panel = WindowsApp.__new__(WindowsApp)
        def node(kind, label, id):
            n = Mock(Name=label, ControlTypeName=kind, IsEnabled=True, IsOffscreen=False, ClassName='')
            n.GetRuntimeId.return_value = [id]
            return n
        doc = node('DocumentControl','',0)
        anchor = node('TextControl','WEBRIDGE-INPUT-END-abc',1)
        def card(id):
            image = node('ImageControl','结果.png',id)
            button = node('ButtonControl','下载图片',id+1)
            parent = node('GroupControl','',id+2)
            parent.GetParentControl.return_value = doc
            parent.rows = [parent,image,button]
            button.GetParentControl.return_value = parent
            return parent.rows
        panel.controls = lambda root, **kwargs: root.rows
        first, second = card(10), card(20)
        doc.rows = [*first, anchor, *second]
        self.assertEqual(panel.turn_artifact(doc,'abc','webridge-abc',{'.png'}),('download',(second[-1],'结果.png')))
        self.assertIsNone(panel.turn_artifact(doc,'old','webridge-old',{'.png'}))
        doc.rows = [anchor, *first, *second]
        self.assertIsNone(panel.turn_artifact(doc,'abc','webridge-abc',{'.png'}))
        doc.rows = [anchor, node('TextControl','WEBRIDGE-REQUEST-next',40), *second]
        self.assertIsNone(panel.turn_artifact(doc,'abc','webridge-abc',{'.png'}))

    def test_doubao_image_rejects_switched_chat_original_and_preexisting_download(self):
        from desktop_client import DesktopApp
        from unittest.mock import Mock
        from PIL import Image
        client = DesktopApp(self.directory, self.service.stop, self.service.emit,
                            self.service.permission, tools={'url':'mock'}, key='doubao')
        panel = Mock()
        client.send_artifact = Mock()
        path = self.directory / 'Doubao/chats/file.png'
        path.parent.mkdir(parents=True)
        Image.new('RGB',(60,80),'green').save(path)
        target = self.directory / 'Downloads/file.png'
        target.parent.mkdir()
        target.write_bytes(path.read_bytes())
        def attempt(action):
            return client.deliver_artifact(panel, {'target':'conversation_78'}, action, 'webridge-001',
                                        self.directory/'out', 0, [{'mime':'image/png','path':str(path)}], lambda:True)
        with patch('desktop_client.Path.home',return_value=self.directory):
            panel.session_is_current.return_value = False
            self.assertIn('未发送',attempt(('local',path)))
            panel.session_is_current.return_value = True
            self.assertIn('未重复发送',attempt(('local',path)))
            self.assertIn('未发送',attempt(('download',('button','file.png'))))
            self.assertIn('未发送',attempt(('download',('button','../file.png'))))
        panel.invoke.assert_not_called()
        client.send_artifact.assert_not_called()

    def test_implicit_document_edit_reuses_only_latest_file_of_current_sender(self):
        settings = json.loads(self.settings.read_text(encoding='utf8'))
        settings.update(engine='doubao', replyDelayMs=0, workspace=str(self.directory),
                        approvalContact={'id':'private-1','account':self.account})
        self.settings.write_text(json.dumps(settings),encoding='utf8')
        source = self.directory/'transport/data/media-cache/note.txt'
        source.parent.mkdir(parents=True)
        source.write_bytes(b'original')
        self.incoming(text='看看附件', attachment_kind='file', attachment={'path':str(source)})
        receipt = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.request('/api/reminders/ack',{'id':receipt['id'],'ok':True})
        captured = []
        self.harness.action = lambda files: captured.append((files, self.service.file_request.send)) or 'done'
        self.incoming(text='润色改好发我',msg_id='change')
        receipt = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(receipt['delivery'],'reply')
        self.assertTrue(captured[0][1])
        self.assertEqual(Path(captured[0][0][0]['path']).read_bytes(),b'original')
        self.request('/api/reminders/ack',{'id':receipt['id'],'ok':True})
        self.incoming(text='润色改好但别发我',msg_id='do-not-send')
        self.until(lambda:len(captured)==2)
        self.assertFalse(captured[-1][1])

    def test_unmarked_document_card_after_request_and_before_another(self):
        from desktop_client import WindowsApp, expected_artifacts
        from unittest.mock import Mock
        panel = WindowsApp.__new__(WindowsApp)
        anchor = Mock(ControlTypeName='TextControl', Name='WEBRIDGE-INPUT-END-123')
        button = Mock(ControlTypeName='ButtonControl', Name='下载文件', IsOffscreen=False, IsEnabled=True)
        filename = Mock(ControlTypeName='TextControl', Name='改好的报告.pdf')
        card = Mock(ControlTypeName='GroupControl', ClassName='group/file-card', Name='')
        doc = Mock(ControlTypeName='DocumentControl')
        button.GetParentControl.return_value = card
        card.GetParentControl.return_value = doc
        card.GetRuntimeId.return_value = [11]
        panel.controls = lambda root, **kwargs: ([anchor] if root is doc else []) + [card, filename, button]
        self.assertEqual(panel.turn_artifact(doc,'123','webridge-123',expected_artifacts('改成PDF发来',[])),
                         ('download',(button,'改好的报告.pdf')))
        self.assertIsNone(panel.turn_artifact(doc,'old','webridge-old',{'.pdf'}))
        panel.artifact_name = Mock(return_value='')
        self.assertNotIsInstance(panel.turn_artifact(doc,'123','webridge-123',{'.docx'}),tuple)

    def test_doubao_marked_text_can_precede_native_document(self):
        from desktop_client import DesktopApp
        from unittest.mock import Mock
        client = DesktopApp(self.directory,self.service.stop,self.service.emit,self.service.permission,
                            tools={'url':'mock'},key='doubao')
        panel = Mock(clipboard_restore_failed=False)
        token = '001122aabbcc'
        panel.document_text.return_value = f'WEBRIDGE-RESULT-{token}\n好了\nWEBRIDGE-DONE-{token}'
        panel.session_target.side_effect = [None,'conversation_22','conversation_22']
        panel.local_artifact.return_value = None
        panel.turn_artifact.side_effect = [None, ('download',('button','结果.txt'))]
        destination = self.directory/'Downloads'/'结果.txt'
        destination.parent.mkdir()
        panel.invoke.side_effect = lambda _: destination.write_text('done', encoding='utf-8')
        client.send_artifact = Mock(return_value='已确认')
        with (patch('desktop_client.WindowsApp', return_value=panel),
              patch('desktop_client.installed_app', return_value=self.directory/'app.exe'),
              patch('desktop_client._wrg_acquire_gui', return_value=1),
              patch('desktop_client._wrg_release_gui'),
              patch('desktop_client.secrets.token_hex',return_value=token),
              patch('desktop_client.Path.home',return_value=self.directory),
              patch('desktop_client.WAIT_SECONDS',3)):
            self.assertEqual(client.execute({'taskOutput':str(self.directory/'out')},'',lambda _:None,
                             Mock(),'写一个txt文件发过来',lambda **_:'上下文'), '已确认')
        self.assertEqual(panel.turn_artifact.call_count,2)
        client.send_artifact.assert_called_once()
        self.assertEqual(client.send_artifact.call_args.args[0].read_bytes(),b'done')

    def test_workbuddy_turn_directory_without_any_markers(self):
        from desktop_client import DesktopApp
        from unittest.mock import Mock
        client = DesktopApp(self.directory,self.service.stop,self.service.emit,self.service.permission,
                            tools={'url':'mock'}, key='workbuddy')
        panel = Mock(clipboard_restore_failed=False)
        folder = self.directory / 'out'
        folder.mkdir()
        (folder/'old.csv').write_bytes(b'old')
        panel.stage.side_effect = lambda *args, **kw: (folder/'成绩.csv').write_bytes(b'new')
        client.send_artifact = Mock(return_value='已确认')
        with (patch('desktop_client.WorkBuddyWindow',return_value=panel),
              patch('desktop_client.installed_app',return_value=self.directory/'app.exe'),
              patch('desktop_client._wrg_acquire_gui',return_value=1),
              patch('desktop_client._wrg_release_gui')):
            self.assertEqual(client.execute({'taskOutput':str(folder)},'',lambda _:None,Mock(),
                                            '整理成 CSV 文件发过来',lambda **_:''),'已确认')
        client.send_artifact.assert_called_once_with(folder/'成绩.csv')

    def test_native_document_results_check_contents_and_origin(self):
        from desktop_client import DesktopApp
        from unittest.mock import Mock
        client = DesktopApp(self.directory,self.service.stop,self.service.emit,self.service.permission,
                            tools={'url':'mock'},key='doubao')
        panel = Mock()
        panel.session_is_current.return_value = True
        client.send_artifact = Mock(return_value='sent')
        base = self.directory/'Doubao/chats'
        base.mkdir(parents=True)
        def deliver(path, start=0):
            return client.deliver_artifact(panel,{'target':'conversation_22'},('local',path),'webridge-123',
                                           self.directory/'out',start,[],lambda:True)
        with patch('desktop_client.Path.home',return_value=self.directory):
            for ext, member in [('xlsx','xl/workbook.xml'),('pptx','ppt/presentation.xml'),
                                ('docx','word/document.xml'),('zip','report.txt'),('pdf',None),('md',None)]:
                with self.subTest(ext=ext):
                    file = base / ('export.' + ext)
                    if member:
                        with ZipFile(file, 'w') as archive:
                            archive.writestr(member, b'<w:document><w:body/></w:document>' if ext == 'docx' else b'result')
                    else:
                        file.write_bytes(b'%PDF-1.4\nstartxref\n0\n%%EOF' if ext=='pdf' else b'# report')
                    self.assertEqual(deliver(file),'sent')
                    self.assertEqual(client.send_artifact.call_args.args[0].read_bytes(),file.read_bytes())
            self.assertIn('未发送', deliver(file, time.time_ns()+10**9))
            for ext in ['pdf','xlsx','pptx','docx','zip','exe']:
                path = base / ('wrong.' + ext)
                path.write_bytes(b'bad')
                self.assertIn('未发送', deliver(path))
            self.assertEqual(client.send_artifact.call_count,6)

    def test_desktop_reply_must_belong_to_the_current_app_task(self):
        from desktop_client import result_text

        token = 'test'
        start, done = 'WEBRIDGE-RESULT-test', 'WEBRIDGE-DONE-test'
        request = 'WEBRIDGE-REQUEST-test'
        old_reply = [request, '要求使用 ' + start + ' 和 ' + done, '你好']
        self.assertEqual(result_text(old_reply, token), '')
        self.assertEqual(result_text(old_reply + [start, '得到测试结果'], token), '')
        self.assertEqual(result_text(old_reply + [start, '得到测试结果', done], token), '得到测试结果')
        self.assertEqual(result_text([start, '折叠原来消息后的结果', done], token), '折叠原来消息后的结果')
        self.assertEqual(result_text([f'`{start}`', '`保留代码`', f'`{done}`'], token), '`保留代码`')
        self.assertEqual(result_text([start, '另一请求', done], 'stale'), '')
        self.assertEqual(result_text(['WEBRIGE-RESULT-test', '旧会话', 'WEBRIGE-DONE-test'], token), '旧会话')
        self.assertEqual(result_text([start, '标记不匹配', 'WEBRIGE-DONE-test'], token), '')

    def test_brand_change_reads_legacy_drafts_and_both_log_filenames(self):
        from desktop_client import draft_fingerprint, draft_matches, submitted_request
        from diagnostics import log_files

        token = '001122aabbcc'
        for name in ('WEBRIGE', 'WEBRIDGE'):
            prompt = f'{name}-REQUEST-{token}\n原有任务'
            self.assertEqual(draft_fingerprint(prompt)['token'], token)
            self.assertTrue(submitted_request(prompt.splitlines(), token))
            self.assertTrue(draft_matches(prompt, prompt, token))
        folder = self.directory / 'diagnostics'
        folder.mkdir()
        old = folder / 'webrige-2026-11-29.jsonl'
        new = folder / 'webridge-2026-11-29.jsonl'
        for file in (old, new):
            file.write_text('{}', encoding='utf-8')
        self.assertEqual([file for file, source in log_files(self.directory) if source == '内核'], [old, new])

    def test_desktop_retries_clear_only_proven_unchanged_failed_drafts(self):
        from unittest.mock import Mock
        from acp_client import AcpError
        from desktop_client import DesktopApp, WindowsApp, draft_matches

        engine = DesktopApp(self.directory, self.service.stop, self.service.emit, self.service.permission, key='doubao')
        token = '0aba83e029a1'
        text = f'WEBRIDGE-REQUEST-{token}\n这段内容只由 WeBridge 输入。'
        self.assertTrue(draft_matches(text, text.replace('\n', ' '), token))
        self.assertFalse(draft_matches(text + '用户补充', text, token))
        engine.remember_draft(text)
        self.assertTrue(engine.owns_draft(text))
        self.assertIs(engine.saved_draft(text)['submitted'], False)
        self.assertNotIn('这段内容', engine.drafts.read_text(encoding='utf-8'))
        window = WindowsApp.__new__(WindowsApp)
        window.label, window.focus, window.focused, window.uia = '桌面 App', Mock(), Mock(return_value=True), Mock()
        editor = Mock(GetPattern=Mock(return_value=None))
        window.editor_text = Mock(return_value=text + '用户补充')
        with self.assertRaises(AcpError):
            window.check_empty_draft(editor, engine.owns_draft)
        window.uia.SendKeys.assert_not_called()
        window.editor_text = Mock(side_effect=[text, text, ''])
        window.check_empty_draft(editor, engine.owns_draft)
        window.uia.SendKeys.assert_called_once()
        self.assertTrue(engine.remember_draft(text, submitted=True))
        self.assertTrue(engine.owns_draft(text))
        self.assertIs(engine.saved_draft(text)['submitted'], True)

    def test_doubao_new_dialog_ignores_conversation_with_same_label(self):
        from unittest.mock import Mock, patch
        from desktop_client import WindowsApp

        runtime = WindowsApp.__new__(WindowsApp)
        runtime.label = '豆包'
        action = Mock(Name='新对话 Ctrl Shift K', ClassName='group/sidebar_nav_item',
                      ControlTypeName='ButtonControl', IsEnabled=True)
        history = Mock(Name='新对话', ClassName='group/conversation-item',
                       ControlTypeName='ButtonControl', IsEnabled=True)
        editor = Mock()
        runtime.composer = Mock(return_value=(editor, None))
        runtime.check_empty_draft = Mock()
        runtime.controls = Mock(return_value=[action, history])
        runtime.invoke = Mock()
        runtime.document = Mock(return_value='new')
        runtime.editor_text = Mock(return_value='')
        runtime.empty_home = Mock(return_value=True)
        with patch('desktop_client.time.sleep'):
            self.assertEqual(runtime.open_new('current', task=False), 'new')
        runtime.invoke.assert_called_once_with(action)

    def test_doubao_disabled_nested_entry_requires_verified_foreground_hit(self):
        from unittest.mock import Mock, patch
        from desktop_client import WindowsApp, AcpError

        panel = WindowsApp.__new__(WindowsApp)
        panel.label = '豆包'
        sidebar = Mock(AutomationId='flow_chat_sidebar', ClassName='')
        wrapper = Mock(ClassName='empty:hidden relative', GetParentControl=Mock(return_value=sidebar))
        action = Mock(Name='新对话 Ctrl Shift K', ClassName='group/sidebar_nav_item',
                      ControlTypeName='ButtonControl', IsEnabled=False, IsOffscreen=False,
                      GetParentControl=Mock(return_value=wrapper), GetRuntimeId=Mock(return_value=[12]))
        action.BoundingRectangle = Mock(left=10, right=50, top=30, bottom=80,
                                        width=Mock(return_value=40), height=Mock(return_value=50))
        editor = Mock()
        panel.uia = Mock()
        panel.uia.ControlFromPoint.return_value = Mock(GetParentControl=Mock(return_value=action))
        panel.controls = Mock(return_value=[action])
        panel.composer = Mock(return_value=(editor, None))
        panel.check_empty_draft = panel.focus = Mock()
        panel.editor_text = Mock(return_value='')
        panel.focused = panel.empty_home = Mock(return_value=True)
        panel.document = Mock(side_effect=['old', 'old', 'home'])
        panel.session_target = lambda doc: 'old-id' if doc == 'old' else None
        with patch('desktop_client.time.sleep'):
            self.assertEqual(panel.open_new('old', task=False), 'home')
        panel.uia.Click.assert_called_once_with(30, 55, waitTime=0.12)
        panel.uia.ControlFromPoint.return_value = None
        with self.assertRaises(AcpError):
            panel.click_sidebar_entry(action, editor)
        panel.uia.Click.assert_called_once()
        self.assertIsNone(panel.doubao_new_shortcut([action, action], False))
        self.assertIsNone(panel.doubao_new_shortcut([action], True))
        wrapper.ClassName = 'group/conversation-item'
        self.assertIsNone(panel.doubao_new_shortcut([action], False))

    def test_desktop_reads_full_offscreen_draft_and_verifies_workbuddy_body(self):
        from unittest.mock import Mock
        from desktop_client import WindowsApp, WorkBuddyWindow, draft_matches

        token = '0aba83e029a1'
        body = '\n'.join(['完整的多行消息'] * 110) + '\nWEBRIDGE-RESULT-' + token + '\nWEBRIDGE-DONE-' + token
        prompt = f'WEBRIDGE-REQUEST-{token}\n{body}'
        editor = Mock(ClassName='ProseMirror', GetChildren=Mock(return_value=[]))
        editor.GetPattern.side_effect = [None, Mock(DocumentRange=Mock(GetText=Mock(return_value=prompt)))]
        app = object.__new__(WindowsApp)
        app.uia = Mock()
        self.assertTrue(draft_matches(app.editor_text(editor), prompt, token))
        self.assertTrue(draft_matches(body, prompt, token, title_removed=True))
        self.assertFalse(draft_matches(body + '\n用户另加内容', prompt, token, title_removed=True))
        self.assertFalse(draft_matches(body.rsplit('\n', 3)[-1], prompt, token, title_removed=True))
        buddy = object.__new__(WorkBuddyWindow)
        buddy.label = 'WorkBuddy'
        self.assertTrue(buddy.is_app_document(Mock(Name='WorkBuddy 资料库', AutomationId='67256112')))

    def test_harness_workspace_catalog_and_packaged_transport(self):
        directory = self.directory / 'storages'
        directory.mkdir()
        workspace = self.directory / 'photo-tool'
        workspace.mkdir()
        (directory / 'workspace.json').write_text(json.dumps({'global': {'workspaceIds': ['w'], 'defaultWorkspaceId': 'w'},
            'tables': {'workspaces': {'w': {'path': str(workspace), 'title': '照片工具'}}}}), encoding='utf-8')
        self.assertEqual(workspaces(self.directory)[0]['title'], '照片工具')
        stage = Path(TEST_STAGE or ROOT / 'stage')
        if (stage / 'bridge_entry.py').exists():
            (self.directory / 'config.json').write_text(json.dumps(config_for_bridge({}, 'test-token')), encoding='utf-8')
            code = ('import sys; sys.path.insert(0, "."); import bridge_entry as entry; '
                    'from wechatauto import WeChatDB, WeChatGUI; '
                    'assert entry.bridge.WEBRIGE_UIA_ONLY; '
                    'assert entry.bridge.WEBRIGE_REQUIRE_WINDOW_OWNERSHIP; '
                    'assert entry.bridge.WEBRIGE_NATIVE_UIA == (entry.os.environ.get("WEBRIGE_NATIVE_UIA") == "1"); '
                    'entry.WeBridge.warmup(None); '
                    'assert entry.bridge.BACKGROUND_SEND is False; '
                    'assert entry.bridge.bridge_config.wechat_token(entry.bridge.CURRENT_CONFIG) == "test-token"')
            subprocess.run([str(stage / 'python/python.exe'), '-B', '-c', code], cwd=stage,
                           env=dict(os.environ, WEBRIGE_BRIDGE_DATA=str(self.directory)), check=True, timeout=25)

    def test_reply_media_respects_permissions_and_order(self):
        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings['voiceSend'] = {'Enabled': True, 'Private': True, 'Groups': False, 'Probability': 100}
        settings['stickers'] = {'enabled': True, 'private': True, 'chance': 100, 'category': '笑脸'}
        self.settings.write_text(json.dumps(settings, ensure_ascii=False), encoding='utf-8')
        library = self.directory / 'stickers' / '笑脸'
        library.mkdir(parents=True)
        picture = library / 'smile.png'
        picture.write_bytes(b'test-only asset; real transport validates its bytes')
        self.assertFalse(choose_voice(settings, '不用语音', False, '你好'))
        self.assertFalse(choose_voice(settings, '发一条语音', True, '你好'))
        self.assertEqual(choose_sticker(self.directory, settings, False, '来个表情包'), str(picture))
        sync_voice(self.directory, settings)
        voice = json.loads((self.directory / 'transport/data/voice-send.json').read_text(encoding='utf-8'))
        self.assertEqual(voice['Voice'], 'stella')

        self.incoming(text='用语音回我，并发一个表情包')
        first = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(first['delivery'], 'voice')
        self.assertTrue(self.request('/api/reminders/permission', {'id': first['id']})['ok'])
        self.request('/api/reminders/ack', {'id': first['id'], 'uncertain': True})
        second = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual((second['delivery'], second['text']), ('sticker', str(picture)))
        settings['stickers']['enabled'] = False
        self.settings.write_text(json.dumps(settings), encoding='utf-8')
        self.assertFalse(self.request('/api/reminders/permission', {'id': second['id']})['ok'])
        self.request('/api/reminders/ack', {'id': second['id'], 'ok': False})

    def test_wechat_delivery_worker_initializes_com_before_sending(self):
        stage = Path(TEST_STAGE or ROOT / 'stage')
        if not (stage / 'bridge_entry.py').exists():
            self.skipTest('Requires the staged Windows transport')
        (self.directory / 'config.json').write_text(json.dumps(config_for_bridge({}, 'test-token')), encoding='utf-8')
        code = """
import ctypes
import sys
import threading
from unittest.mock import Mock, patch

sys.path.insert(0, '.')
import bridge_entry
import uiautomation

called = threading.Event()
statuses = []
def check_com():
    statuses.append(ctypes.windll.ole32.CoGetContextToken(ctypes.byref(ctypes.c_size_t())))
    called.set()

runtime = bridge_entry.WeBridge.__new__(bridge_entry.WeBridge)
runtime.bot_url = 'http://127.0.0.1:1/webhook/wechat'
runtime.token = 'test-token'
with patch('reminder_watch.ReminderRunner', return_value=Mock(run=check_com)):
    runtime.start_reminder_watch()
    assert called.wait(5)
assert statuses == [0], statuses
"""
        subprocess.run([str(stage / 'python/python.exe'), '-B', '-c', code], cwd=stage,
                       env=dict(os.environ, WEBRIGE_BRIDGE_DATA=str(self.directory)), check=True, timeout=20)

    def test_bridge_recovers_once_on_requested_restart_and_respects_detach(self):
        from unittest.mock import Mock
        from webridge import BridgeSupervisor

        supervisor = BridgeSupervisor(self.service, self.directory, self.http.server_port)
        marker = self.directory / 'test-bridge-stop'
        child = Mock(stdout=Mock(__iter__=lambda _: iter(())))
        child.wait.return_value = 7
        account = self.service.bridge_binding[0]
        self.assertTrue(account)
        with patch.object(supervisor, '_launch') as launch:
            for _ in range(2):
                self.service.bind_bridge(account, 'test')
                supervisor.current = (child, marker)
                supervisor._watch(child, marker)
            launch.assert_called_once_with()
            supervisor.last_auto_restart = float('-inf')
            self.service.bind_bridge(account, 'test')
            supervisor._watch(child, marker)
            launch.assert_called_once_with()

    def test_bridge_can_stop_and_restart_without_stopping_the_kernel(self):
        from unittest.mock import patch
        from webridge import BridgeSupervisor

        def launch(_service, _root, _settings, _port, stop_file):
            return subprocess.Popen([sys.executable, '-B', '-c',
                'from pathlib import Path; import sys,time\np=Path(sys.argv[1])\nwhile not p.exists(): time.sleep(.02)',
                str(stop_file)], stdout=subprocess.PIPE, stdin=subprocess.PIPE, encoding='utf-8')

        supervisor = BridgeSupervisor(self.service, self.directory, self.http.server_port)
        with patch('webridge.start_transport', launch), patch('webridge.emit', lambda *_args, **_kwargs: None):
            supervisor.command('attach')
            first = supervisor.current[0]
            supervisor.command('attach')
            self.assertIs(supervisor.current[0], first)
            supervisor.command('restart_bridge')
            second = supervisor.current[0]
            self.assertIsNot(first, second)
            self.assertEqual(first.poll(), 0)
            supervisor.command('detach')
            self.assertEqual(second.poll(), 0)
            self.assertIsNone(supervisor.current)
            self.assertFalse(self.service.stop.is_set())

    def test_desktop_workbuddy_routes_to_the_native_app(self):
        from unittest.mock import patch
        from desktop_client import DesktopApp
        from engines import EngineRouter
        router = EngineRouter(self.directory, self.service.stop, self.service.emit, self.service.permission, {})
        engine = router.engine({'engine': 'workbuddy'})
        self.assertIsInstance(engine, DesktopApp)
        self.assertEqual(engine.key, 'workbuddy')
        with patch('desktop_client.installed_app', return_value=self.directory / 'WorkBuddy.exe') as detect:
            catalog = router.catalog({'engine': 'workbuddy'}, 'test')
        detect.assert_called_once_with('workbuddy')
        self.assertIn('已发现WorkBuddy客户端', catalog['message'])

    def test_removed_qwen_settings_use_deepseek(self):
        from conversation import settings_at
        from desktop_client import APPS
        from engines import ENGINES

        self.settings.write_text('{"engine":"qwen"}', encoding='utf-8')
        self.assertEqual(settings_at(self.settings)['engine'], 'deepseek')
        self.assertNotIn('qwen', ENGINES)
        self.assertNotIn('qwen', APPS)

    def test_desktop_reuses_verified_session_and_injects_persona_once(self):
        from unittest.mock import Mock, patch
        from acp_client import SessionResumeError
        from conversation import SystemPrompt
        from desktop_client import DesktopApp

        desktop = DesktopApp(self.directory, self.service.stop, self.service.emit, self.service.permission, key='doubao')
        panel = Mock(clipboard_restore_failed=False, document_text=Mock(return_value=''))
        panel.session_target.side_effect = [None, None, 'conversation_11', 'conversation_33', 'conversation_11']
        panel.restore_session.side_effect = [{'token': '001122aabbcc', 'target': 'conversation_11', 'task': False}, None]
        panel.texts.side_effect = [
            ['WEBRIDGE-RESULT-001122aabbcc', '首发', 'WEBRIDGE-DONE-001122aabbcc'],
            ['WEBRIDGE-RESULT-112233aabbcc', '续聊', 'WEBRIDGE-DONE-112233aabbcc'],
        ]
        binding = {}
        context = Mock(side_effect=['之前的私聊历史', '会话记忆'])
        with patch('desktop_client.WindowsApp', return_value=panel), \
                patch('desktop_client.installed_app', return_value=self.directory / 'Doubao.exe'), \
                patch('desktop_client.secrets.token_hex', side_effect=['001122aabbcc','112233aabbcc','223344aabbcc']), \
                patch('desktop_client._wrg_acquire_gui', return_value=1), \
                patch('desktop_client._wrg_release_gui'), \
                patch('desktop_client.time.sleep'):
            desktop.execute({}, '自定义人设示例', binding.get, binding.__setitem__, '开始', context)
            photo = {'path': str(self.directory / 'photo.png'), 'name': 'photo.png', 'mime': 'image/png'}
            compact = SystemPrompt('精简人设示例', '自定义人设示例')
            desktop.execute({}, compact, binding.get, binding.__setitem__, '看照片', context, attachments=[photo])
            with self.assertRaises(SessionResumeError):
                desktop.execute({}, '自定义人设示例', binding.get, binding.__setitem__, '重试', context)
        first, second = [call.args[0] for call in panel.stage.call_args_list]
        self.assertEqual(panel.open_new.call_count, 1)
        self.assertIn('自定义人设示例', first)
        self.assertNotIn('自定义人设示例', second)
        self.assertNotIn('精简人设示例', second)
        self.assertIn('会话记忆', second)
        self.assertEqual(panel.stage.call_args.args[2], [photo])
        self.assertEqual(len(binding), 1)

    def test_scoped_doubao_uses_the_bound_chat_and_only_permitted_attachments(self):
        from unittest.mock import Mock
        from desktop_client import DesktopApp

        engine = DesktopApp(self.directory, self.service.stop, self.service.emit, self.service.permission, key='doubao')
        token = '001122aabbcc'
        panel = Mock(clipboard_restore_failed=False, document_text=Mock(return_value=''))
        panel.texts.return_value = [f'WEBRIDGE-RESULT-{token}', '收到图片', f'WEBRIDGE-DONE-{token}']
        panel.stage.side_effect = lambda prompt, token, files, active, can_submit, remember, **kw: can_submit()
        panel.session_target.side_effect = ['conversation_11', 'conversation_22', 'conversation_22', 'conversation_33']
        panel.restore_session.return_value = {'token': token, 'target': 'conversation_22', 'task': False}
        bindings = {}
        remember = Mock()
        def save(stamp, record):
            bindings[stamp] = record
            remember(stamp, record)
        items = [{'path': str(self.directory / 'photo.png'), 'name': '微信图片.png',
                  'mime': 'image/png', 'inline_only': True},
                 {'path': str(self.directory / 'private.txt'), 'name': 'private.txt', 'mime': 'text/plain'}]
        with (
            patch('desktop_client.WindowsApp', return_value=panel),
            patch('desktop_client.installed_app', return_value=self.directory / 'Doubao.exe'),
            patch('desktop_client.secrets.token_hex', return_value=token),
            patch('desktop_client._wrg_acquire_gui', return_value=1),
            patch('desktop_client._wrg_release_gui'),
            patch('desktop_client.time.sleep'),
        ):
            self.assertEqual(engine.execute({'capability': 'chat', 'taskOutput': str(self.directory)}, '',
                                            bindings.get, save, '看看图片并发回', lambda **_: '', attachments=items), '收到图片')
            self.assertEqual(engine.execute({'capability': 'research'}, '', bindings.get, save,
                                            '查一下图中的地标', lambda **_: ''), '收到图片')
        panel.restore_session.assert_called_once()
        self.assertEqual(panel.restore_session.call_args.args[0]['target'], 'conversation_22')
        self.assertEqual(len(bindings), 1)
        self.assertEqual(panel.open_new.call_count, 1)
        self.assertIs(panel.open_new.call_args.kwargs['task'], False)
        self.assertEqual(panel.verify_doubao_chat.call_count, 4)
        self.assertEqual(panel.stage.call_args_list[0].args[2], [dict(items[0], name='photo.png')])

    def test_doubao_research_alone_never_grants_file_access(self):
        from unittest.mock import Mock
        from desktop_client import DesktopApp
        desktop = DesktopApp(self.directory, self.service.stop, self.service.emit, self.service.permission, key='doubao')
        token = '001122aabbcc'
        panel = Mock(clipboard_restore_failed=False, document_text=Mock(return_value=''))
        panel.texts.return_value = [f'WEBRIDGE-RESULT-{token}', '已回复', f'WEBRIDGE-DONE-{token}']
        panel.session_target.side_effect = [None, 'conversation_22', 'conversation_22']
        documents = [{'path': str(self.directory / 'private.txt'), 'name': 'private.txt', 'mime': 'text/plain'}]
        with (
            patch('desktop_client.WindowsApp', return_value=panel),
            patch('desktop_client.installed_app', return_value=self.directory / 'Doubao.exe'),
            patch('desktop_client.secrets.token_hex', return_value=token),
            patch('desktop_client._wrg_acquire_gui', return_value=1),
            patch('desktop_client._wrg_release_gui'),
            patch('desktop_client.time.sleep'),
        ):
            desktop.execute({'capability': 'research', 'taskOutput': str(self.directory)}, '', lambda _: None,
                            Mock(), '把文件发回', lambda **_: '', attachments=documents)
        self.assertFalse(panel.open_new.call_args.kwargs['task'])
        self.assertEqual(panel.stage.call_args.args[2], [])
        self.assertNotIn('如生成成果文件', panel.stage.call_args.args[0])

    def test_doubao_waits_for_late_id_and_checks_turn_before_binding(self):
        from unittest.mock import Mock
        from desktop_client import DesktopApp, WindowsApp

        engine = DesktopApp(self.directory, self.service.stop, self.service.emit, self.service.permission, key='doubao')
        token = '001122aabbcc'
        answer = f'WEBRIDGE-RESULT-{token}\n已收到\nWEBRIDGE-DONE-{token}'
        for switched in (False, True):
            panel = WindowsApp.__new__(WindowsApp)
            panel.label = '豆包'
            panel.clipboard_restore_failed = False
            panel.connect, panel.await_document, panel.document = Mock(), Mock(), Mock()
            panel.open_new, panel.stage, panel.configure = Mock(), Mock(), Mock()
            panel.texts = Mock(return_value=[])
            panel.document_text = Mock(side_effect=[answer, '另一个会话' if switched else answer])
            panel.session_target = Mock(side_effect=[
                'conversation_100001', None, None, 'conversation_100002', 'conversation_100002'])
            remember = Mock()
            with (
                self.subTest(switched=switched),
                patch('desktop_client.WindowsApp', return_value=panel),
                patch('desktop_client.installed_app', return_value=self.directory / 'Doubao.exe'),
                patch('desktop_client.secrets.token_hex', return_value=token),
                patch('desktop_client._wrg_acquire_gui', return_value=1),
                patch('desktop_client._wrg_release_gui'),
                patch('desktop_client.time.sleep'),
            ):
                result = engine.execute({}, '', lambda _: None, remember, '测试', lambda **_: '')
                self.assertEqual(result, '已收到')
                panel.stage.assert_called_once()
                record = json.loads(remember.call_args.args[1])
                self.assertEqual(record['target'], None if switched else 'conversation_100002')

    def test_doubao_binds_submitted_chat_even_if_reply_times_out(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from acp_client import AcpError
        from desktop_client import DesktopApp

        engine = DesktopApp(self.directory, self.service.stop, self.service.emit, self.service.permission, key='doubao')
        panel = Mock(clipboard_restore_failed=False, document_text=Mock(return_value=''))
        panel.session_target.side_effect = ['conversation_11', None, 'conversation_22']
        panel.request_sent.return_value = True
        panel.texts.return_value = ['WEBRIDGE-REQUEST-001122aabbcc']
        clock = SimpleNamespace(monotonic=Mock(side_effect=[0, 0, 0, 0, 200]), sleep=Mock())
        remember = Mock()
        with (
            patch('desktop_client.WindowsApp', return_value=panel),
            patch('desktop_client.installed_app', return_value=self.directory / 'Doubao.exe'),
            patch('desktop_client.secrets.token_hex', return_value='001122aabbcc'),
            patch('desktop_client._wrg_acquire_gui', side_effect=[None, 1]),
            patch('desktop_client._wrg_release_gui'),
            patch('desktop_client.time', clock),
        ):
            with self.assertRaisesRegex(AcpError, '正在操作窗口'):
                engine.execute({'capability': 'attachments'}, '', lambda _: None, remember, '改图', lambda **_: '')
            panel.connect.assert_not_called()
            remember.assert_not_called()
            with self.assertRaisesRegex(AcpError, '未取得'):
                engine.execute({'capability': 'attachments'}, '', lambda _: None, remember, '改图', lambda **_: '')
        self.assertEqual(json.loads(remember.call_args.args[1])['target'], 'conversation_22')

    @unittest.skipUnless(os.name == 'nt', 'Windows app registration')
    def test_codex_resolves_registered_package_without_path(self):
        from unittest.mock import patch
        from codex_client import find_codex

        registered = self.directory / '应用目录'
        binary = registered / 'app' / 'resources' / 'codex.exe'
        binary.parent.mkdir(parents=True)
        binary.touch()
        missing = self.directory / '旧应用目录'
        result = subprocess.CompletedProcess([], 0, stdout=str(missing) + '\n' + str(registered) + '\n')
        with patch('codex_client.shutil.which', return_value=None), patch('codex_client._package_executable', ''), \
                patch('codex_client.subprocess.run', return_value=result) as query:
            self.assertEqual(find_codex(), str(binary))
            self.assertEqual(find_codex(), str(binary))
        self.assertIn('Get-AppxPackage -Name OpenAI.Codex', query.call_args.args[0][-1])
        self.assertEqual(query.call_count, 1)

    def test_codex_routes_the_final_answer_tools_and_interrupt(self):
        from unittest.mock import patch
        from codex_client import Codex
        from conversation import TurnControl

        class Protocol:
            def __init__(self, frames):
                self.frames = iter(frames)
                self.requests, self.writes = [], []

            def request(self, method, params):
                self.requests.append((method, params))
                return len(self.requests)

            def read(self, _):
                return next(self.frames)

            def response(self, frame):
                return frame['result']

            def write(self, **fields):
                self.writes.append(fields)

            def close(self):
                pass

        def update(method, **fields):
            return {'method': method, 'params': dict(fields, threadId='thread', turnId='turn')}

        start = {'id': 1, 'result': {'turn': {'id': 'turn'}}}
        tool = update('item/tool/call', tool='computer_info', arguments={}) | {'id': 71}
        frames = [start, tool, update('item/completed', item={'id': 'first', 'type': 'agentMessage',
                   'phase': 'commentary', 'text': 'Checking.'}),
                  update('item/completed', item={'id': 'final', 'type': 'agentMessage', 'text': 'OK'}),
                  update('turn/completed', turn={'id': 'turn', 'status': 'completed'})]
        engine = Codex(self.directory, threading.Event(), lambda *_a, **_k: None, lambda _: None, tools={'fixture': 'yes'})
        client = engine.client = Protocol(frames)
        control = TurnControl(1, threading.RLock())
        with patch('codex_client.wechat_tool', return_value={'content': [{'text': 'fixture'}], 'isError': False}) as called:
            self.assertEqual(engine.turn('thread', [], None, control), 'OK')
        self.assertEqual(called.call_args.args[1]['name'], 'computer_info')
        self.assertEqual(client.writes[0]['result']['contentItems'][0]['text'], 'fixture')

        client = engine.client = Protocol([start])
        control.cancelled.set()
        with self.assertRaises(TurnInterrupted):
            engine.turn('thread', [], None, control)
        self.assertEqual(client.requests[-1], ('turn/interrupt', {'threadId': 'thread', 'turnId': 'turn'}))

    def test_codex_confirms_and_reuses_explicit_reasoning(self):
        from unittest.mock import Mock
        from acp_client import AcpError
        from codex_client import Codex

        engine = Codex(self.directory, self.service.stop, self.service.emit, self.service.permission)
        engine.ensure = Mock(return_value=str(self.directory))
        engine.client = Mock()
        engine.turn = Mock(return_value='回复')
        binding = {}
        settings = {'codexReasoning': 'medium'}
        engine.client.call.return_value = {'thread': {'id': 'thread'}, 'reasoningEffort': 'medium'}
        callbacks = ('自定义人设', binding.get, binding.__setitem__, '消息', lambda new: '上下文')
        self.assertEqual(engine.execute(settings, *callbacks), '回复')
        self.assertEqual(engine.client.call.call_args.args[0], 'thread/start')
        self.assertEqual(engine.client.call.call_args.args[1]['config'], {'model_reasoning_effort': 'medium'})
        self.assertEqual(engine.turn.call_args.args[2], 'medium')
        engine.loaded.clear()
        self.assertEqual(engine.execute(settings, *callbacks), '回复')
        self.assertEqual(engine.client.call.call_args.args[0], 'thread/resume')
        self.assertEqual(engine.client.call.call_args.args[1]['config'], {'model_reasoning_effort': 'medium'})
        engine.loaded.clear()
        engine.client.call.return_value['reasoningEffort'] = 'ultra'
        with self.assertRaises(AcpError):
            engine.execute(settings, *callbacks)

    def test_codex_resumes_saved_default_thread_at_low_effort(self):
        import hashlib
        from unittest.mock import Mock
        from acp_client import AcpError
        from codex_client import Codex
        from conversation import SystemPrompt

        engine = Codex(self.directory, self.service.stop, self.service.emit, self.service.permission)
        workspace, instructions = str(self.directory), '人设'
        engine.ensure = Mock(return_value=workspace)
        engine.client, engine.turn = Mock(), Mock(return_value='回复')
        previous_params = {'cwd': workspace, 'model': None, 'developerInstructions': instructions,
                           'sandbox': 'workspace-write', 'approvalPolicy': 'on-request', 'approvalsReviewer': 'user'}
        old_stamp = hashlib.sha256(json.dumps([engine.key, previous_params, None, []], ensure_ascii=False,
                                              sort_keys=True).encode()).hexdigest()
        previous, remember = {old_stamp: 'existing-thread'}.get, Mock()
        engine.client.call.return_value = {'thread': {'id': 'existing-thread'}, 'reasoningEffort': 'low'}
        compact = SystemPrompt('精简人设', instructions)
        args = (compact, previous, remember, '继续', lambda **_: '')
        self.assertEqual(engine.execute({'codexReasoning': ''}, *args), '回复')
        method, params = engine.client.call.call_args.args
        self.assertEqual((method, params['threadId']), ('thread/resume', 'existing-thread'))
        self.assertEqual(params['developerInstructions'], '精简人设')
        self.assertEqual(params['config'], {'model_reasoning_effort': 'low'})
        self.assertEqual(engine.turn.call_args.args[2], 'low')
        remember.assert_not_called()
        engine.loaded.clear()
        engine.turn.reset_mock()
        engine.client.call.return_value['reasoningEffort'] = 'xhigh'
        with self.assertRaisesRegex(AcpError, '未确认所选推理档位'):
            engine.execute({}, *args)
        engine.turn.assert_not_called()

    def test_codex_catalog_exposes_models_from_every_page(self):
        from unittest.mock import Mock
        from codex_client import Codex

        engine = Codex(self.directory, self.service.stop, self.service.emit, self.service.permission)
        engine.ensure = Mock()
        engine.client = Mock()
        engine.client.call.side_effect = [
            {'data': [{'model': 'base', 'isDefault': True}], 'nextCursor': 'more'},
            {'data': [{'model': 'extended', 'defaultReasoningEffort': 'low'},
                      {'model': 'internal', 'hidden': True}], 'nextCursor': None},
        ]
        catalog = engine.catalog({}, '', 'extended')
        self.assertEqual([row['id'] for row in catalog['models']], ['base', 'extended'])
        self.assertEqual(catalog['currentModel'], 'extended')
        self.assertEqual(engine.client.call.call_args.args[1]['cursor'], 'more')

    def test_model_catalog_remains_available_during_a_wechat_turn(self):
        from unittest.mock import Mock

        active = threading.Event()
        unblock = threading.Event()
        router = Mock()
        router.catalog.return_value = {'models': [{'id': 'fixture'}]}
        catalog = threading.Thread(target=self.service.work_catalog, args=(router,), daemon=True)
        self.harness.before_answer = lambda *_: (active.set(), unblock.wait(5))
        self.incoming(text='正在处理的消息')
        try:
            self.assertTrue(active.wait(4))
            catalog.start()
            self.service.desktop({'type': 'model_catalog', 'engine': 'codex', 'model': 'fixture', 'generation': 1})
            event = self.until(lambda: next((data for name, data in self.events if name == 'model_catalog'), None))
            self.assertEqual(event['models'], [{'id': 'fixture'}])
            self.assertEqual(event['engine'], 'codex')
            self.assertFalse(unblock.is_set())
        finally:
            unblock.set()
            self.service.stop.set()
            if catalog.ident:
                catalog.join(2)

    def test_attachment_follows_sender_and_is_delivered_once(self):
        from unittest.mock import patch
        stage_name = TEST_STAGE
        if not stage_name:
            self.skipTest('set WEBRIDGE_TEST_STAGE to test the packaged document worker')
        stage = Path(stage_name)
        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings['workspace'] = str(self.directory)
        settings['routes'][1]['capability'] = 'attachments'
        self.settings.write_text(json.dumps(settings), encoding='utf-8')
        cache = self.directory / 'transport' / 'data' / 'media-cache'
        cache.mkdir(parents=True)
        source = cache / '手机发来的幻灯片.pptx'
        with ZipFile(source, 'w') as deck:
            deck.writestr('ppt/presentation.xml',
                          '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                          '<p:sldIdLst><p:sldId id="256" r:id="rel3"/></p:sldIdLst></p:presentation>')
            deck.writestr('ppt/_rels/presentation.xml.rels',
                          '<Relationships><Relationship Id="rel3" Target="slides/slide9.xml"/></Relationships>')
            deck.writestr('ppt/slides/slide9.xml',
                          '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                          'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:p>'
                          '<a:r><a:t>旧</a:t></a:r><a:r><a:t>标题</a:t></a:r></a:p></p:sld>')
        original = source.read_bytes()
        group = 'group@chatroom'
        self.incoming(chat_id=group, text='收到文件', attachment={'path': str(source), 'name': source.name},
                      attachment_kind='file', attachment_only=True)
        self.assertEqual(self.store.history(self.account, group)[0]['state'], 'attachment')
        self.assertEqual(self.harness.turns, [])
        reports = []

        def act(attachments):
            if not attachments:
                return '未匹配到附件'
            edited = self.service.tool_action({'name': 'document', 'arguments': {'path': attachments[0]['path'],
                'operation': 'replace_text', 'pages': [1], 'find': '旧标题', 'replace': '新标题'}})
            reports.append(edited)
            if not edited['ok']:
                return edited['message']
            result = Path(self.service.exchange) / '手机发来的幻灯片-修改版.pptx'
            reports.append(self.service.tool_action({'name': 'send_file', 'arguments': {'path': str(result)}}))
            reports.append(self.service.tool_action({'name': 'send_file', 'arguments': {'path': str(result)}}))
            return '操作结束'

        self.harness.action = act
        self.incoming(chat_id=group, at_me=True, sender_id='another-sender', text='改 PPT 文件并发给我', msg_id='other')
        other = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(other['text'], '未匹配到附件')
        self.request('/api/reminders/ack', {'id': other['id'], 'ok': True})
        with patch('conversation.__file__', str(stage / 'conversation.py')):
            self.incoming(chat_id=group, at_me=True, text='把 PPT 文件的标题改了并发给我', msg_id='prompt')
            outgoing = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
            self.assertEqual(outgoing['delivery'], 'file')
            self.assertEqual(outgoing['wxid'], group)
            with ZipFile(outgoing['text']) as edited_deck:
                self.assertIn('新标题', edited_deck.read('ppt/slides/slide9.xml').decode())
            self.assertEqual(source.read_bytes(), original)
            self.request('/api/reminders/ack', {'id': outgoing['id'], 'ok': True})
            self.until(lambda: len(reports) == 3)
            self.assertEqual([report['ok'] for report in reports], [True, True, False])

    def test_moments_requires_explicit_owner_message(self):
        settings = json.loads(self.settings.read_text(encoding='utf-8'))
        settings['approvalContact'] = {'account': self.account, 'id': 'private-1'}
        settings['momentsEnabled'] = True
        settings['routes'].append({'id': 'intruder', 'account': self.account})
        self.settings.write_text(json.dumps(settings), encoding='utf-8')
        self.harness.action = lambda _: self.service.tool_action(
            {'name': 'publish_moment', 'arguments': {'text': '这是一段朋友圈发布回执测试用的文字。'}})['message']
        self.incoming(chat_id='intruder', sender_id='intruder', text='帮我发个朋友圈')
        first = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(first['delivery'], 'reply')
        self.assertIn('当前会话未开放', first['text'])
        self.request('/api/reminders/ack', {'id': first['id'], 'ok': True})
        self.incoming(text='帮我发个朋友圈', msg_id='owner')
        moment = self.until(lambda: self.request('/api/reminders/due')['items'])[0]
        self.assertEqual(moment['delivery'], 'moment')
        self.assertTrue(self.request('/api/reminders/permission', {'id': moment['id']})['ok'])
        self.request('/api/reminders/ack', {'id': moment['id'], 'ok': True})

    def test_packaged_pdf_tool_saves_selected_pages(self):
        stage_name = TEST_STAGE
        if not stage_name:
            self.skipTest('set WEBRIDGE_TEST_STAGE to test the packaged PDF worker')
        stage = Path(stage_name)
        wheel = stage / 'libraries' / 'pypdf-7.2.0-py3-none-any.whl'
        sys.path.insert(0, str(wheel))
        try:
            from pypdf import PdfReader, PdfWriter
        finally:
            sys.path.remove(str(wheel))
        source = self.directory / 'source.pdf'
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=500)
        writer.add_blank_page(width=440, height=500)
        writer.write(source)
        worker = stage / 'document_ops.py'
        completed = subprocess.run([sys.executable, '-B', str(worker)], check=True, timeout=15,
                                   input=json.dumps({'path': str(source), 'output': str(self.directory),
                                                     'arguments': {'operation': 'keep_pages', 'pages': [2]}}),
                                   encoding='utf-8', capture_output=True)
        result = json.loads(completed.stdout)
        self.assertTrue(result['ok'], result)
        saved = PdfReader(result['path'])
        self.assertEqual(len(saved.pages), 1)
        self.assertEqual(saved.pages[0].mediabox.width, 440)
        self.assertEqual(len(PdfReader(source).pages), 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)

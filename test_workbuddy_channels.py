"""Offline WorkBuddy 5.13 channel checks. No desktop or WeChat connection."""

import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import desktop_client as desktop
from acp_client import AcpError
from conversation import TurnControl


def control(kind, name, *, identity=1, role=''):
    return Mock(ControlTypeName=kind + 'Control', Name=name, HelpText='', AriaProperties='', AriaRole=role,
                IsEnabled=True, IsOffscreen=False, GetRuntimeId=Mock(return_value=[identity]))


class WorkBuddyChannels(unittest.TestCase):
    def setUp(self):
        p = self.panel = object.__new__(desktop.WorkBuddyWindow)
        p.hwnd = 42
        p.windows = Mock(GetForegroundWindow=Mock(return_value=42))
        p.uia = Mock(ExpandCollapseState=SimpleNamespace(Expanded=1), ToggleState=SimpleNamespace(Off=0))
        self.doc, self.scope = Mock(), control('Group', '', identity=2)
        self.editor = control('Edit', '')
        self.more = control('MenuItem', '更多操作')
        self.mode = control('MenuItem', '模式')
        self.label = control('Text', p.default_description)
        self.ask = control('MenuItem', '仅问答 Ask 仅问答')
        self.switch = control('Button', '仅问答', role='switch')
        self.chip = control('Button', '退出仅问答模式')
        self.menu = control('Menu', '更多操作')
        self.submenu = control('Menu', '模式')
        self.tree = {self.doc: [self.menu, self.submenu], self.scope: [self.more],
                     self.menu: [self.mode], self.submenu: [self.label, self.ask], self.ask: [self.switch]}
        p.document = Mock(return_value=self.doc)
        p.composer = Mock(return_value=(self.editor, self.scope))
        p.controls = lambda root, *args, **kw: self.tree.get(root, [])
        p.editor_text = Mock(return_value='')
        p._menu_point = Mock(return_value=(41, 52))
        self.expand = self.more.GetPattern.return_value
        self.expand.ExpandCollapseState = 0
        self.expand.Expand.side_effect = lambda: setattr(self.expand, 'ExpandCollapseState', 1)
        self.toggle = self.switch.GetPattern.return_value
        self.toggle.ToggleState = 0
        self.toggle.Toggle.side_effect = lambda: self.tree[self.scope].append(self.chip)
        self.cursor = Mock(GetCursorPos=Mock(side_effect=[(4, 5), (41, 52)]))
        self.enterContext(patch.dict(sys.modules, {'win32api': self.cursor}))
        self.enterContext(patch('desktop_client.time.sleep'))

    def add_status(self):
        toolbar = control('Group', '', identity=5)
        bar = control('StatusBar', '', identity=6, role='status')
        toolbar.GetParentControl.return_value = self.scope
        bar.GetParentControl.return_value = toolbar
        self.tree[self.scope].append(bar)
        self.tree[bar] = [control('Text', '仅问答')]
        return bar

    def test_5132_active_ask_without_hover_does_not_toggle_off(self):
        bar = self.add_status()
        self.toggle.ToggleState = 1
        self.label.Name = '当前为问答模式，适合问问题，找思路，无法做执行。'
        self.panel.select_home_mode(quick=True)
        self.assertTrue(self.panel._ask_verified)
        self.expand.Expand.assert_not_called()
        self.toggle.Toggle.assert_not_called()
        self.tree[bar].append(control('Button', '清除仅问答模式'))
        self.panel.editor_text.return_value = '群聊问题'
        self.panel.verify_quick_chat()
        self.tree[self.scope].remove(bar)
        with self.assertRaises(AcpError):
            self.panel.verify_quick_chat()

    def test_new_ask_uses_status_after_switch_and_before_submit(self):
        self.toggle.Toggle.side_effect = self.add_status
        self.panel.select_home_mode(quick=True)
        self.toggle.Toggle.assert_called_once()
        self.panel.editor_text.return_value = '群聊内容'
        self.panel.verify_quick_chat()
        self.editor.GetRuntimeId.return_value = [404]
        with self.assertRaises(AcpError):
            self.panel.verify_quick_chat()

    def test_status_cannot_be_spoofed_by_text_or_another_editor(self):
        self.tree[self.scope].extend([control('Text', '仅问答'), control('Button', '清除仅问答模式')])
        with self.assertRaises(AcpError):
            self.panel.verify_quick_chat()
        bar = self.add_status()
        bar.IsOffscreen = True
        with self.assertRaises(AcpError):
            self.panel.verify_quick_chat()
        bar.IsOffscreen = False
        bar.GetParentControl.return_value.GetParentControl.return_value = control('Group', '', identity=99)
        with self.assertRaises(AcpError):
            self.panel.verify_quick_chat()
        bar.GetParentControl.return_value.GetParentControl.return_value = self.scope
        self.add_status()
        with self.assertRaises(AcpError):
            self.panel.verify_quick_chat()

    def test_placeholder_uses_live_uia_identity_after_composer_refresh(self):
        p = self.panel
        del p.editor_text
        new = control('Edit', '', identity=1)
        p._composer_cache = (new, self.scope, [4])
        self.editor.GetPattern.return_value.Value = '\ufeff\n' + p.work_hint
        self.tree[self.editor] = [control('Text', p.work_hint)]
        button = control('Button', '发送')
        button.IsEnabled = False
        self.tree[self.scope].append(button)
        self.assertEqual(p.editor_text(self.editor), '')
        new.GetRuntimeId.return_value = [3]
        self.assertEqual(p.editor_text(self.editor), p.work_hint)
        new.GetRuntimeId.return_value = [1]
        button.IsEnabled = True
        self.assertEqual(p.editor_text(self.editor), p.work_hint)
        self.editor.GetPattern.return_value.SetValue.assert_not_called()

    def test_workbuddy_new_task_uses_nested_ask_switch_once(self):
        self.panel.select_home_mode(quick=True)
        self.toggle.Toggle.assert_called_once()
        self.expand.Collapse.assert_called_once()
        self.cursor.SetCursorPos.assert_called_with((4, 5))
        self.assertTrue(self.panel._ask_verified)
        self.panel.select_home_mode(quick=True)
        self.toggle.Toggle.assert_called_once()
        self.panel.editor_text.return_value = '待发送'
        self.panel.verify_quick_chat()
        self.editor.GetRuntimeId.return_value = [9]
        with self.assertRaises(AcpError):
            self.panel.verify_quick_chat()

    def test_workbuddy_does_not_enable_unverified_or_duplicate_switch(self):
        for row in ([self.switch, self.switch], [control('Button', '仅问答')], []):
            self.tree[self.ask] = row
            self.assertIsNone(self.panel._ask_switch(self.submenu))
        self.tree[self.ask] = [self.switch]
        self.label.Name = '当前为问答模式，适合问问题，找思路，无法做执行。'
        self.assertIsNone(self.panel._ask_switch(self.submenu))
        self.label.Name = self.panel.default_description
        self.toggle.ToggleState = 1
        with self.assertRaises(AcpError):
            self.panel.select_home_mode(quick=True)
        self.toggle.Toggle.assert_not_called()

    def test_workbuddy_unverified_ask_and_work_task_are_not_interchangeable(self):
        self.toggle.Toggle.side_effect = None
        self.tree[self.scope].append(control('Text', '退出仅问答模式'))
        with self.assertRaises(AcpError):
            self.panel.select_home_mode(quick=True)
        self.toggle.Toggle.assert_called_once()
        self.tree[self.scope].extend([self.chip, control('Button', '完全访问权限')])
        with self.assertRaises(AcpError):
            self.panel.verify_quick_chat()

    def test_workbuddy_draft_or_lost_focus_prevents_mode_switch(self):
        self.panel.editor_text.return_value = '用户草稿'
        with self.assertRaises(AcpError):
            self.panel.select_home_mode(quick=True)
        self.panel.editor_text.return_value = ''
        self.panel.windows.GetForegroundWindow.return_value = 999
        with self.assertRaises(AcpError):
            self.panel.select_home_mode(quick=True)
        self.expand.Expand.assert_not_called()
        self.toggle.Toggle.assert_not_called()

    def test_workbuddy_ask_never_selects_a_history_button_named_question(self):
        self.tree[self.doc].append(control('Button', '问答'))
        self.panel.select_home_mode(quick=True)
        self.toggle.Toggle.assert_called_once()
        self.tree[self.scope].remove(self.chip)
        self.panel.editor_text.return_value = '退出仅问答模式'
        with self.assertRaises(AcpError):
            self.panel.verify_quick_chat()

    def test_workbuddy_owner_does_not_open_ask_menu(self):
        self.panel.select_home_mode(quick=False)
        self.expand.Expand.assert_not_called()
        self.toggle.Toggle.assert_not_called()

    def test_workbuddy_ask_restores_only_restricted_tasks_and_rechecks_mode(self):
        saved = dict(task=False, mode='ask', token='a' * 12)
        self.panel.restore_session = Mock(return_value=saved)
        self.assertIsNone(self.panel.restore_quick_session(dict(saved, task=True), Mock()))
        self.panel.restore_session.assert_not_called()
        with self.assertRaises(AcpError):
            self.panel.restore_quick_session(saved, Mock())
        self.tree[self.scope].append(self.chip)
        self.assertEqual(self.panel.restore_quick_session(saved, Mock()), saved)

    def test_workbuddy_groups_have_separate_ask_bindings_and_no_local_paths(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        engine = desktop.DesktopApp(tmp, threading.Event(), Mock(), None, key='workbuddy')
        panel = Mock(clipboard_restore_failed=False, _ask_verified=True)
        panel.session_target.return_value = None
        panel.restore_quick_session.side_effect = lambda record, _: record
        def submit(prompt, token, files, active, can_submit, remember, verify_destination):
            self.assertNotIn('private-path', prompt)
            self.assertFalse(files)
            verify_destination()
            self.assertTrue(can_submit())
        panel.stage.side_effect = submit
        self.enterContext(patch('desktop_client.WorkBuddyWindow', return_value=panel))
        self.enterContext(patch('desktop_client.installed_app', return_value=tmp/'WorkBuddy.exe'))
        self.enterContext(patch('desktop_client._WrgGuiMutex'))
        self.enterContext(patch.dict(sys.modules, {'uiautomation': MagicMock()}))
        turn = self.enterContext(patch('desktop_client.workbuddy_turn'))
        bindings = {}
        for n, group in enumerate(('群A', '群B', '群A')):
            previous = bindings.setdefault(group, {})
            ctrl = TurnControl(n + 1, threading.Lock())
            ctrl.capability = 'attachments'
            settings = dict(capability=ctrl.capability, permission='read-only',
                            accessLevel=desktop.access_level(ctrl.capability), taskOutput='private-path')
            turn.return_value = dict(id=group, answer='收到')
            answer = engine.execute(settings, '', previous.get, previous.__setitem__, '总结内容',
                                    lambda **kw: '文档节选', [{'mime': 'application/pdf',
                                    'path': 'private-path/test.pdf'}], ctrl)
            self.assertEqual(answer, '收到')
            record = json.loads(next(iter(previous.values())))
            self.assertEqual((record['workbuddyId'], record['mode'], record['task']), (group, 'ask', False))
            self.assertEqual(turn.call_args.args[1], group if n == 2 else '')
        self.assertEqual(panel.open_new.call_count, 2)
        self.assertEqual(panel.restore_quick_session.call_count, 1)
        panel.restore_session.assert_not_called()
        panel.configure.assert_not_called()


if __name__ == '__main__':
    unittest.main()

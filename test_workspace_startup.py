"""Offline regression for the desktop's automatic workspace selection."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acp_client import Harness, AcpError, WorkspaceError, resolve_workspace
from codex_client import Codex
from conversation import ConversationService, Store, engine_failure_text
from diagnostics import export_logs, snapshot


class WorkspaceStartup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / '中文目录' / 'state'
        self.root.mkdir(parents=True)
        self.home = self.base / 'harness'
        self.enterContext(patch.dict(os.environ, DSH_HOME=str(self.home), CODEX_HOME=str(self.base/'cli')))
        self.h = Harness(self.root, threading.Event(), Mock(), Mock(), home=self.home)
        self.c = Codex(self.root, threading.Event(), Mock(), Mock())

    def projects(self, selected, choices):
        p = self.home/'storages/workspace.json'
        p.parent.mkdir(exist_ok=True,parents=True)
        p.write_text(json.dumps({'global':{'defaultWorkspaceId':selected,'workspaceIds':list(choices)},
                                 'tables':{'workspaces':{i:dict(path=str(v)) for i,v in choices.items()}}}), encoding='utf-8')

    def test_no_project_first_use_and_empty_save_resolve_same_directories(self):
        for engine,key,folder in [(self.h,'workspace','dsh-workspace'),(self.c,'codexWorkspace','codex-workspace')]:
            for val in ({},{key:''},{key:None},{key:'  '}):
                with self.subTest(key=key,value=val):
                    path=Path(engine.workspace(val))
                    self.assertTrue(path.is_dir())
                    self.assertEqual(path,(self.root/folder).resolve())

    def test_default_project_is_used_and_explicit_choice_wins(self):
        self.projects('ok',{'ok':self.base})
        self.assertEqual(Path(self.h.workspace({})),self.base.resolve())
        for engine,key in ((self.h,'workspace'),(self.c,'codexWorkspace')):
            self.assertEqual(Path(engine.workspace({key:str(self.root)})),self.root.resolve())

    def test_invalid_choice_never_switches_to_other_user_directory(self):
        self.projects('other',{'other':self.base})
        for engine,key in ((self.h,'workspace'),(self.c,'codexWorkspace')):
            for value in (str(self.base/'deleted'),'relative/path',42):
                with self.subTest(key=key,value=value):
                    with self.assertRaisesRegex(AcpError,'工作区'):
                        engine.workspace({key:value})

    def test_missing_default_is_not_an_invitation_to_open_another_project(self):
        self.projects('deleted',{'other':self.base})
        self.assertEqual(Path(self.h.workspace({})),(self.root/'dsh-workspace').resolve())

    def test_malformed_project_lists_do_not_break_discovery(self):
        self.projects('ok', {'ok': self.base})
        path = self.home/'storages/workspace.json'
        data = json.loads(path.read_text(encoding='utf8'))
        data['global']['workspaceIds'] = [None, [], {}, 'ok']
        path.write_text(json.dumps(data), encoding='utf8')
        self.assertEqual(Path(self.h.workspace({})), self.base.resolve())
        path.write_text('{"global":', encoding='utf8')
        self.assertEqual(Path(self.h.workspace({})), (self.root/'dsh-workspace').resolve())

    def test_no_owner_workspace_fallback_for_non_owner(self):
        self.projects('other',{'other':self.base})
        for engine in (self.h,self.c):
            with self.subTest(adapter=type(engine).__name__):
                with self.assertRaises(AcpError):
                    engine.workspace({'capability':'chat'})
                self.assertEqual(Path(engine.workspace({'capability':'chat','workspace':str(self.root)})),self.root.resolve())

    def test_file_blocking_automatic_directory_yields_actionable_error(self):
        for engine,folder in ((self.h,'dsh-workspace'),(self.c,'codex-workspace')):
            collision=self.root/folder
            collision.write_text('do not replace',encoding='utf8')
            with self.subTest(folder=folder):
                with self.assertRaisesRegex(AcpError,'专用工作区'):
                    engine.workspace({})
            self.assertEqual(collision.read_text(encoding='utf8'),'do not replace')

    def test_catalog_and_execution_use_same_state(self):
        db=Store(':memory:')
        self.addCleanup(db.close)
        svc=ConversationService('test',self.root/'settings.json',db,Mock())
        for engine,adapter in [('deepseek',self.h),('codex',self.c)]:
            with self.subTest(engine=engine):
                router=Mock()
                def record(options,*_):
                    svc.stop.set()
                    return {}
                router.catalog.side_effect=record
                svc.stop.clear()
                svc.catalog_requests.put(('',1,engine,False))
                svc.work_catalog(router)
                opts=router.catalog.call_args.args[0]
                self.assertEqual(opts.get('workspace' if engine=='deepseek' else 'codexWorkspace'),
                                 adapter.workspace({}))
                scoped=svc.execution_settings({'engine':engine},'attachments')
                self.assertEqual(Path(adapter.workspace(scoped)),(self.root/'scoped-chat').resolve())

    def test_group_approval_does_not_create_or_substitute_a_project(self):
        db = Store(':memory:')
        self.addCleanup(db.close)
        service = ConversationService('test', self.root/'settings.json', db, Mock())
        group = service.computer_tasks
        self.projects('gone', {'other': self.base})
        self.assertEqual(group.workspace({}, 'deepseek'), '')
        self.assertFalse((self.root/'dsh-workspace').exists())
        for engine, adapter, key in (('deepseek', self.h, 'workspace'), ('codex', self.c, 'codexWorkspace')):
            with self.subTest(engine=engine):
                workspace = adapter.workspace({})
                self.assertEqual(group.workspace({}, engine), workspace)
                self.assertEqual(group.workspace({key: str(self.base/'missing')}, engine), '')
                self.assertEqual(group.workspace({key: str(self.base)}, engine), str(self.base.resolve()))

    def test_read_only_check_does_not_create_or_use_blocked_paths(self):
        for engine in ('deepseek', 'codex'):
            with self.subTest(engine=engine):
                name, source = resolve_workspace(self.root, {}, engine, prepare=False)
                self.assertEqual(source, 'automatic_pending')
                self.assertFalse(Path(name).exists())
                Path(name).write_text('keep', encoding='utf8')
                with self.assertRaises(WorkspaceError) as caught:
                    resolve_workspace(self.root, {}, engine, prepare=False)
                self.assertEqual(caught.exception.code, 'automatic_unavailable')
                self.assertIn('模型与推理', engine_failure_text(caught.exception, owner=True))
                self.assertNotIn(str(self.root), engine_failure_text(caught.exception, owner=False))

    @patch('diagnostics.find_codex', return_value='fixture')
    @patch('diagnostics.find_harness', return_value='fixture')
    @patch('diagnostics.read_wechat_elevation', return_value=False)
    @patch('diagnostics._hidden', side_effect=OSError)
    def test_diagnostic_distinguishes_workspace_states_without_storing_paths(self, *_):
        self.projects('ok', {'ok': self.base})
        checks = [
            ({'engine': 'deepseek'}, 'dsh_default', True),
            ({'engine': 'codex'}, 'automatic_pending', None),
            ({'engine': 'codex', 'codexWorkspace': str(self.base/'PRIVATE-MISSING')}, 'selected_missing', False),
            ({'engine': 'deepseek', 'workspace': str(self.base)}, 'selected', True),
        ]
        for settings, status, ok in checks:
            with self.subTest(state=status):
                report = snapshot(self.base, self.root, settings, {}, None, False, 0, 1)
                report['appVersion'] = '1.4.0'
                row = next(item for item in report['items'] if item['name'] == '引擎工作区')
                self.assertIs(row['ok'], ok)
                with ZipFile(export_logs(self.root, report, False)) as archive:
                    raw = archive.read('diagnostics.json').decode()
                data = json.loads(raw)
                self.assertEqual((data['appVersion'], data['engine'], data['workspaceState']),
                                 ('1.4.0', settings['engine'], status))
                self.assertNotIn('PRIVATE', raw)
                self.assertNotIn(self.base.name, raw)
        self.assertFalse((self.root/'codex-workspace').exists())

    def test_diagnostic_redaction_retains_real_delivery_format(self):
        directory=self.root/'transport/data'
        directory.mkdir(parents=True)
        (directory/'transport.log').write_text('2026-12-27 19:15:10,810 [19:15:10] INFO [delivery] stage=receipt elapsed_ms=31 result=confirmed\n'
            '[18:30:01] INFO 微信回复未发出： len=27 uia_target_unverified\n'
            '[18:30:01] INFO [sticker] stage=delivery result=skip reason=no_job_in_reply name=PRIVATE\n'
            '[19:15:10] INFO [delivery] stage=receipt elapsed_ms=3 result=secret_name\n'
            'person PRIVATE-NAME, C:/PRIVATE-FOLDER',encoding='utf-8')
        with ZipFile(export_logs(self.root,dict(runtime='test',items=[],paths=[]),False)) as z:
            log=z.read('bridge/transport.log').decode()
        self.assertIn('confirmed',log)
        self.assertIn('2026-12-27 19:15:10',log)
        self.assertIn('no_job_in_reply',log)
        self.assertIn('uia_target_unverified',log)
        self.assertNotIn('PRIVATE',log)
        self.assertNotIn('secret_name',log)


if __name__ == '__main__':
    unittest.main()

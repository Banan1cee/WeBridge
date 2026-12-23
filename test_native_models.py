"""Model selection contracts. No live inference, credentials or desktop windows."""

from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acp_client import AcpError, Harness
from codex_client import Codex


class NativeModels(unittest.TestCase):
    def test_dsh_routes_same_name_and_updates_reasoning_after_selection(self):
        engine = Harness(Path.cwd(), threading.Event(), Mock(), Mock())
        engine.ensure = Mock(return_value=('work', 'stamp'))
        engine.client = Mock()
        official = '["deepseek-account","demo"]'
        local = '["local","demo"]'
        engine.model_profile = dict(provider='local', model='demo', reasoning='high')
        self.assertEqual(engine.configured_route({}), ('local', 'demo'))
        self.assertEqual(engine.configured_route({'modelChoice': official}), ('deepseek-account', 'demo'))
        groups = [{'group': provider, 'name': name, 'options': [{'value': key, 'name': 'Same'}]}
                  for provider, name, key in [('deepseek-account', 'DSH', official), ('local', '本地', local)]]
        model = dict(id='model', currentValue=official, options=groups)
        effort = dict(id='reasoning_effort', currentValue='',
                      options=[{'value': ''}, {'value': 'off'}, {'value': 'high'}])
        engine.client.call.side_effect = [
            dict(sessionId='s', configOptions=[model]),
            dict(configOptions=[dict(model, currentValue=local), effort]), {}]
        catalog = engine.catalog({}, '', local)
        self.assertEqual([r['id'] for r in catalog['models']], [official, local])
        self.assertEqual(catalog['models'][1]['name'], 'Same · 本地')
        self.assertEqual([e['id'] for e in catalog['reasoning']], ['off', 'high'])
        self.assertEqual(catalog['currentReasoning'], 'high')
        self.assertEqual(engine.client.call.call_args_list[1].args[1]['value'], local)

    def test_dsh_removed_selection_can_be_replaced_without_borrowing_default_efforts(self):
        engine = Harness(Path.cwd(), threading.Event(), Mock(), Mock())
        engine.ensure = Mock(return_value=('work', 'stamp'))
        engine.client = Mock()
        options = [dict(id='model', currentValue='new', options=[dict(value='new')]),
                   dict(id='thought_level', currentValue='high', options=[dict(value='high')])]
        engine.client.call.return_value = dict(sessionId='s', configOptions=options)
        catalog = engine.catalog({'modelChoice': 'old'}, '', 'old')
        self.assertEqual(catalog['models'][0]['id'], 'new')
        self.assertEqual(catalog['reasoning'], [])
        self.assertIn('message', catalog)
        with self.assertRaises(AcpError):
            engine.select_config('s', options, 'old')

    def test_codex_uses_supported_default_and_omits_effort_for_plain_model(self):
        for allowed, expected in [(['high'], 'high'), ([], None), (['low', 'high'], 'low')]:
            with self.subTest(allowed=allowed):
                engine = Codex(Path.cwd(), threading.Event(), Mock(), Mock())
                engine.ensure = Mock(return_value='work')
                engine.client, engine.turn = Mock(), Mock(return_value='OK')
                engine.client.call.side_effect = [
                    {'data': [dict(model='local', defaultReasoningEffort='high' if allowed else None,
                                   supportedReasoningEfforts=[dict(reasoningEffort=x) for x in allowed])]},
                    {'thread': {'id': 't'}, 'reasoningEffort': expected}]
                catalog = engine.catalog({}, '', 'local')
                self.assertEqual([e['id'] for e in catalog['reasoning']], allowed)
                self.assertEqual(catalog['currentReasoning'], expected or '')
                engine.execute({'codexModelChoice': 'local'}, '', lambda _: None, Mock(), 'test', Mock())
                params = engine.client.call.call_args.args[1]
                self.assertEqual(params['model'], 'local')
                self.assertEqual(params.get('config'), {'model_reasoning_effort': expected} if expected else None)
                self.assertEqual(engine.turn.call_args.args[2], expected)

    def test_codex_exposes_configured_model_missing_from_catalog_without_inventing_efforts(self):
        engine = Codex(Path.cwd(), threading.Event(), Mock(), Mock())
        engine.ensure = Mock(return_value='work')
        engine.client, engine.turn = Mock(), Mock(return_value='OK')
        engine.default_model = 'my-local'
        engine.client.call.side_effect = [
            {'data': [dict(model='other', supportedReasoningEfforts=[dict(reasoningEffort='high')])]},
            {'thread': {'id': 't'}}]
        catalog = engine.catalog({}, '')
        self.assertEqual(catalog['currentModel'], 'my-local')
        self.assertIn('my-local', [row['id'] for row in catalog['models']])
        self.assertEqual((catalog['reasoning'], catalog['currentReasoning']), ([], ''))
        engine.execute({'codexModelChoice': 'my-local'}, '', lambda _: None, Mock(), 'test', Mock())
        params = engine.client.call.call_args.args[1]
        self.assertEqual(params['model'], 'my-local')
        self.assertNotIn('config', params)
        self.assertIsNone(engine.turn.call_args.args[2])

    def test_codex_default_on_later_page_is_not_duplicated_or_unhidden(self):
        for hidden in (True, False):
            engine = Codex(Path.cwd(), threading.Event(), Mock(), Mock())
            engine.ensure = Mock(return_value='work')
            engine.client = Mock()
            engine.default_model = 'configured'
            engine.client.call.side_effect = [
                {'data': [], 'nextCursor': 'page2'},
                {'data': [dict(id='configured', displayName='Custom', hidden=hidden)]}]
            catalog = engine.catalog({}, '')
            self.assertEqual([row['name'] for row in catalog['models']], [] if hidden else ['Custom'])

    def test_codex_never_uses_another_models_efforts_for_missing_model(self):
        engine = Codex(Path.cwd(), threading.Event(), Mock(), Mock())
        engine.ensure = Mock(return_value='work')
        engine.client = Mock()
        engine.client.call.return_value = {'data': [
            dict(model='first', isDefault=True, supportedReasoningEfforts=[dict(reasoningEffort='low')])]}
        catalog = engine.catalog({}, '', 'missing')
        self.assertEqual(catalog['reasoning'], [])
        self.assertEqual(catalog['currentReasoning'], '')


if __name__ == '__main__':
    unittest.main()

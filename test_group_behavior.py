"""Offline contracts. Synthetic identities, in-memory DB and no real engine requests."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conversation import ConversationService, Store, TurnControl


class GroupFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.svc = ConversationService('fake', Path(tmp.name) / 'none', self.store, Mock())
        self.account = 'account'
        self.chat = 'alpha@chatroom'
        self.rule = dict(id=self.chat, account=self.account, mode='group', group={})
        self.options = dict(wechatAccount=self.account, persona={'name': '海星'}, replyDelayMs=0,
                            approvalContact=dict(account=self.account, id='master'),
                            routes=[self.rule, dict(id='beta@chatroom', account=self.account, mode='group')])
        self.enterContext(patch('conversation.settings_at', return_value=self.options))
        self.svc.bind_bridge(self.account, 'test')
        self.svc.ready = True
        self.serial = 0

    def incoming(self, sender='one', text='今天太阳很好', **kw):
        self.serial += 1
        data = dict(chat_id=self.chat, sender_id=sender, account_id=self.account,
                    senderName='同名', text=text, msg_id='msg-' + str(self.serial))
        self.svc.receive(dict(data, **kw))

    def next(self, expected=True):
        row = self.store.next(self.account)
        if expected:
            self.assertIsNotNone(row)
        else:
            self.assertIsNone(row)
        return row

    def test_group_owner_can_speak_without_private_privileges(self):
        self.incoming('master')
        row = self.next()
        self.assertFalse(self.svc.owner_turn(self.options, row))
        self.assertEqual(self.svc.capability(self.options, row), 'chat')
        self.store.finish(row, 'OK', 'completed', capability='chat')
        item = self.store.take_delivery(self.account, lambda r: self.svc.delivery_authorized(self.options, r))
        self.assertEqual(item['wxid'], self.chat)

    def test_probability_is_per_member_per_chat_and_not_rerolled(self):
        self.options['groupDefaults'] = dict(mode='chance', chance=0)
        self.rule['group'] = dict(chance=100, members={'one': {'mode': 'chance', 'chance': 0}})
        self.incoming('one')
        self.incoming('two', chat_id='beta@chatroom')
        self.next(False)
        self.incoming('two')
        row = self.next()
        self.assertFalse(json.loads(row['details'])['at_me'])
        self.assertEqual(json.loads(row['details'])['sender'], 'two')
        self.incoming('two', msg_id='msg-3')
        self.next(False)

    def test_reply_to_bot_and_followup_do_not_admit_bystander(self):
        self.incoming(reply_to_bot=True)
        row = self.next()
        self.store.finish(row, 'reply', 'completed', capability='chat')
        self.incoming('two', '我在说别的事')
        self.next(False)
        self.incoming('one', '再解释一下')
        self.assertEqual(self.next()['text'], '再解释一下')

    def process(self, response='收到'):
        row = self.next()
        self.svc.harness = Mock()
        self.svc.harness.execute.return_value = response
        ctrl = TurnControl(row['id'], self.svc.turn_lock, (row['account'], row['chat']))
        self.svc.process_turn(row, ctrl)
        return row

    def due(self):
        return self.svc.route('GET', '/api/reminders/due', {})[1]['items']

    def ack(self, body='收到'):
        items = self.due()
        self.assertEqual([i['text'] for i in items], [body])
        self.assertTrue(self.svc.route('POST', '/api/reminders/permission', {'id': items[0]['id']})[1]['ok'])
        self.svc.route('POST', '/api/reminders/ack', {'id': items[0]['id'], 'ok': True})

    def test_actual_router_all_four_engines_group_identity_but_no_privilege(self):
        from engines import EngineRouter, ENGINES
        calls = []

        def record(settings, system, previous, remember, text, context, **kwargs):
            calls.append((settings['engine'], settings['capability'], context(new=True)))
            return '已收到'

        factories = {engine: Mock(return_value=Mock(execute=record)) for engine in ENGINES}
        self.svc.harness = EngineRouter(self.svc.settings_path.parent, self.svc.stop, Mock(), Mock(), {}, factories)
        self.assertEqual(set(ENGINES), {'deepseek', 'codex', 'doubao', 'workbuddy'})
        with patch('conversation.compose', return_value={}):
            for engine in ENGINES:
                self.options['engine'] = engine
                self.incoming('master', '天气怎么样')
                row = self.next()
                self.svc.process_turn(row, TurnControl(row['id'], self.svc.turn_lock))
                self.assertEqual(calls[-1][:2], (engine, 'chat'))
                self.assertIn('群内主人称呼', calls[-1][2])
                self.ack('已收到')
                self.incoming('one', '大家随便聊')
                self.next(False)
        self.assertEqual(len(calls), 4)

    def test_one_draw_then_live_rechecks_on_queue_permission_and_ack(self):
        self.rule['group'] = dict(mode='chance', chance=25)
        with patch('group_behavior.random.random', side_effect=[.25, .24]) as roll:
            self.incoming(msg_id='skip')
            self.incoming(msg_id='skip')
            self.next(False)
            self.incoming(msg_id='admit')
            self.incoming(msg_id='admit')
            self.process()
            self.ack()
            self.assertEqual(roll.call_count, 2)

    def test_same_name_and_group_member_priority(self):
        self.rule['group'] = dict(members={
            'one': dict(mode='chance', chance=100), 'two': dict(mode='direct'),
            'three': dict(mode='always'), 'four': dict(mode='mute')})
        for whom, at, replied in [('two', False, False), ('four', True, False),
                                  ('one', False, True), ('three', False, True), ('two', True, True)]:
            self.incoming(whom, at_me=at)
            self.next(replied)

    def test_ordinary_high_chance_never_overrides_address_guard(self):
        self.rule['group'].update(mode='chance', chance=100)
        self.incoming('one', '@别人\u2005你好', mentioned_names=['别人'])
        self.incoming('one', '你再想想')
        self.incoming('master', '@别人\u2005你好')
        self.incoming('two', '不错', addressed_elsewhere=True)
        self.next(False)
        self.incoming('one', '@海星\u2005你好', at_me=True)
        self.assertEqual(self.next()['text'], '你好')

    def test_disable_direct_triggers(self):
        self.rule['group'].update(atReplies=False, quoteReplies=False, masterAlwaysReply=False)
        self.incoming('master', '@海星\u2005帮我', at_me=True)
        self.incoming('one', '请解释', reply_to_bot=True)
        self.incoming('master', '天气好')
        self.next(False)

    def test_disabled_followups_no_leak(self):
        self.rule['group'].update(followups=False)
        self.incoming('one', '@海星 你好', at_me=True)
        self.process()
        self.ack()
        self.incoming('one', '你继续说')
        self.next(False)

    def test_silence_can_only_be_ended_by_direct_owner(self):
        self.incoming('one', '@海星 闭嘴', at_me=True)
        self.incoming('two', '@海星 在吗', at_me=True)
        self.incoming('master', '我来了')
        self.next(False)
        self.incoming('master', '出来', reply_to_bot=True)
        self.process()
        self.ack()
        self.incoming('two', '@海星 在吗', at_me=True)
        self.next()

    def test_group_only_master_has_no_authority_or_other_room_identity(self):
        self.rule['group'].update(members={'one': {'master': True}})
        self.incoming('one')
        row = self.next()
        self.assertTrue(json.loads(row['details'])['groupMaster'])
        self.assertFalse(self.svc.owner_turn(self.options, row))
        self.assertEqual(self.svc.capability(self.options, row), 'chat')
        self.incoming('one', chat_id='beta@chatroom')
        self.next(False)

    def test_bare_before_or_after_question_keeps_correct_sender(self):
        self.incoming('two', '天气怎么样？')
        self.incoming('one', '@海星', at_me=True)
        self.process()
        self.ack('在，怎么啦？')
        self.incoming('one', '你还记得吗？')
        self.assertEqual(self.next()['text'], '你还记得吗？')
        self.incoming('two', '@海星', at_me=True)
        self.assertEqual(self.next()['text'], '天气怎么样？')

    def test_queue_and_inflight_respect_pause_policy_change_and_member_mute(self):
        self.rule['group'].update(mode='chance', chance=100)
        self.incoming()
        row = self.next()
        self.rule.update(enabled=False)
        self.svc.harness = Mock()
        self.svc.process_turn(row, TurnControl(row['id'], self.svc.turn_lock))
        self.svc.harness.execute.assert_not_called()
        self.rule.update(enabled=True)
        self.incoming()
        self.process()
        item = self.due()[0]
        self.rule['group'].update(members={'one': {'mode': 'mute'}})
        self.assertFalse(self.svc.route('POST','/api/reminders/permission', {'id':item['id']})[1]['ok'])

    def test_earlier_delivery_cancelled_by_silence(self):
        self.incoming('one', '@海星 天气怎么样', at_me=True)
        self.process()
        self.incoming('two', '海星，先别说话了')
        self.assertFalse(self.due())

    def test_group_only_cooldown_and_minutes(self):
        self.rule['group'].update(mode='chance', chance=100, cooldownSec=60, maxPerMinute=5)
        self.incoming()
        self.process()
        self.ack()
        self.incoming()
        self.next(False)
        for i in range(4):
            self.incoming('one', '@海星 你好', at_me=True)
            self.process()
            self.ack()
        self.incoming('one', '@海星 你好', at_me=True)
        self.next(False)
        self.incoming('one', '@海星 你好', at_me=True, chat_id='beta@chatroom')
        self.next()

    def test_group_limit_counts_unfinished_turns_and_not_bubbles(self):
        self.rule['group'].update(mode='all', maxPerMinute=5)
        for i in range(12):
            self.incoming(str(i))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM turns WHERE state='queued'").fetchone()[0],5)

    def test_batch_bound_and_no_sender_mixing(self):
        self.rule['group'].update(mode='all', settleMs=5000, maxBatchMs=1500)
        with patch('time.time', return_value=1900000000) as now:
            self.incoming(text='第一句')
            now.return_value += 1
            self.incoming(text='第二句')
            self.incoming('two', '另一个人')
            now.return_value += .51
            self.assertEqual(self.next()['text'], '第一句\n第二句')
            self.next(False)
            now.return_value += 1
            self.assertEqual(self.next()['text'], '另一个人')

    def test_idle_requires_activity_and_cancels_on_new_unaddressed_message(self):
        import time
        self.rule['group'].update(idleEnabled=True, idleStart='00:00', idleEnd='00:00', idleMinutes=5)
        self.rule['capability'] = 'attachments'
        self.svc.last_heartbeat = time.monotonic()
        now = time.time()
        self.svc.groups.idle_tick(self.options, now)
        self.next(False)
        self.incoming()
        self.svc.groups.idle_tick(self.options, now+290)
        self.next(False)
        self.svc.groups.idle_tick(self.options, now+310)
        row = self.process()
        self.assertEqual(self.svc.capability(self.options, row), 'chat')
        self.incoming('two', '有人来了')
        self.assertFalse(self.due())
        self.svc.groups.idle_tick(self.options, now+360)
        self.next(False)

    def test_legacy_at_and_auto_unchanged(self):
        self.options['groupDefaults'] = dict(mode='all')
        self.rule['mode'] = 'at'
        self.incoming('master')
        self.next(False)
        self.incoming('one', '@海星', at_me=True)
        self.incoming('two', '别人说话')
        self.next(False)
        self.incoming('one', '后续一句')
        self.next()
        self.rule['mode'] = 'auto'
        self.incoming('two', '没点名')
        self.next()

    def test_only_requested_group_can_return_a_roster(self):
        self.svc.desktop({'type':'group_members', 'account':self.account, 'chat':self.chat})
        request = dict(account=self.account, account_dir=self.account)
        poll = '/api/wechat/members/poll'
        result = '/api/wechat/members/result'
        self.assertEqual(self.svc.route('POST', poll, request)[1]['chat'],self.chat)
        self.assertEqual(self.svc.route('POST',poll,dict(request,account='other'))[0],403)
        rows = [dict(id=who, name='同名') for who in ('one', 'two', self.account)]
        self.assertEqual(self.svc.route('POST',result,dict(request,chat='beta@chatroom',items=rows))[0],409)
        self.assertEqual(self.svc.route('POST',result,dict(request,chat=self.chat,items=rows))[0],200)
        self.assertEqual([i['id'] for i in self.svc.emit.call_args.kwargs['items']],['one','two'])
        self.assertNotIn('chat',self.svc.route('POST',poll,request)[1])

    def test_preview_roster_for_a_visible_group_does_not_activate_it(self):
        group = 'new@chatroom'
        query = dict(type='group_members', account=self.account, chat=group)
        who = dict(account=self.account, account_dir=self.account)
        poll = '/api/wechat/members/poll'
        self.svc.desktop(query)
        self.assertNotIn('chat', self.svc.route('POST', poll, who)[1])
        self.svc.route('POST', '/api/wechat/contacts/sync',
                       dict(who,source='sessions',items=[dict(wxid=group,name='新群')]))
        self.svc.desktop(query)
        self.assertEqual(self.svc.route('POST',poll,who)[1].get('chat'), group)
        self.incoming('master','@海星 帮我看看', chat_id=group,at_me=True)
        self.next(False)
        self.assertNotIn(group,self.svc.active())
        self.svc.route('POST','/api/wechat/contacts/sync',dict(who,source='sessions',items=[]))
        self.assertNotIn('chat',self.svc.route('POST',poll,who)[1])
        self.svc.desktop(dict(query,account='different'))
        self.assertNotIn('chat',self.svc.route('POST',poll,who)[1])

    def test_model_silence_and_text_delivery(self):
        self.incoming('master', '@海星 先歇歇', at_me=True)
        self.process('好的((silence:5))')
        self.ack('好的')
        self.incoming('two', '@海星 测试', at_me=True)
        self.next(False)

    def test_staged_receive_quote_names_alias_and_roster_without_uia(self):
        import os
        import subprocess
        from webridge import config_for_bridge

        stage = Path(os.environ.get('WEBRIDGE_TEST_STAGE') or 'stage').resolve()
        if not (stage / 'bridge_entry.py').is_file():
            self.skipTest('Requires a packaged bridge')
        root = self.svc.settings_path.parent
        self.options['groupDefaults'] = {'aliases':'小鱼，星星'}
        (root/'config.json').write_text(json.dumps(config_for_bridge({}, 'fixture')), encoding='utf8')
        (root/'settings.json').write_text(json.dumps(self.options), encoding='utf8')
        code = """
import sys,json,sqlite3,threading
from pathlib import Path
from unittest.mock import Mock,patch
sys.path.insert(0,'.')
import bridge_entry as e
from runtime_kernel_api import KernelApi

rt = e.WeBridge.__new__(e.WeBridge)
rt.db = Mock(wxid='account',account='account')
rt.db.get_nickname.return_value = 'A'
rt.db._run_msg_query.return_value = []
rt.self_identity_ids = lambda: {'account'}
rt.display_name = lambda chat: 'Fixture'
rt._pat_self_names = lambda chat: ['机器人']
rt.retry_wake = threading.Event()
rt.pending = e.DATA/'fake.sqlite3'
rt.followup_lock = threading.Lock()
rt.followups = {}
rt.bot_url = 'http://127.0.0.1:1/webhook/wechat'
rt.token = 'test'
with sqlite3.connect(rt.pending) as db:
 db.execute('CREATE TABLE inbox(id TEXT PRIMARY KEY,payload TEXT,created INTEGER)')
 def read(i, token, quoted=None):
  kind = '文本' if quoted is None else '引用'
  xml = ('<msg><appmsg><type>57</type><title>'+token+'</title><refermsg><fromusr>alpha@chatroom</fromusr>'
         '<chatusr>'+str(quoted)+'</chatusr><displayname>机器人</displayname><content>@海星 旧消息</content>'
         '</refermsg></appmsg></msg>')
  msg = dict(type=kind,content=token if quoted is None else xml,shard='s',local_id=i)
  rt.forward(msg,'alpha@chatroom','one')
  row = db.execute('SELECT payload FROM inbox WHERE id=?',('alpha@chatroom:s:'+str(i),)).fetchone()
  assert row, i
  return json.loads(row[0])
 q=read(1,'继续','account')
 assert q['reply_to_bot'] and not q['at_me'] and q['reply_text']=='继续'
 q=read(2,'继续','another')
 assert not q['reply_to_bot'] and not q['at_me'] and q['addressed_elsewhere']
 assert read(3,'@小鱼 你好')['at_me']
 assert read(4,'@海星 你好')['at_me']
 assert read(5,'@别人 你好')['mentioned_names']
 assert not read(6,'普通消息')['at_me']
 rt.db._run_msg_query.return_value=[dict(shard='s',source='<atuserlist>another</atuserlist>')]
 assert not read(7,'@海星 你好')['at_me']
 assert not read(8,'<refermsg><chatusr>account</chatusr></refermsg>').get('reply_to_bot')
 rt.db.get_group_members.return_value=[dict(username=x,nick_name='同名') for x in ('account','one','two')]
 with patch.object(KernelApi, 'post', side_effect=[{'chat':'alpha@chatroom'},{}]) as post:
  rt.sync_requested_roster()
  assert [m['id'] for m in post.call_args.kwargs['json']['items']]==['one','two']
 rt.roster_groups=('account',{'pick@chatroom'})
 with patch.object(KernelApi, 'post', side_effect=[{'chat':'pick@chatroom'},{}]) as post:
  rt.sync_requested_roster()
  assert post.call_count==2 and post.call_args.kwargs['json']['chat']=='pick@chatroom'
 rt.roster_groups=('other',{'pick@chatroom'})
 with patch.object(KernelApi, 'post', return_value={'chat':'pick@chatroom'}) as post:
  rt.sync_requested_roster()
  assert post.call_count==1
"""
        result = subprocess.run([str(stage/'python/python.exe'), '-B', '-X', 'utf8', '-c', code],
                                cwd=stage, timeout=35, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env=dict(os.environ, WEBRIGE_SETTINGS=str(root/'settings.json'),
                                         WEBRIGE_STATE=str(root), WEBRIGE_BRIDGE_DATA=str(root)))
        self.assertEqual(result.returncode, 0, result.stdout.decode('utf8', 'replace')[-1500:])

    def test_group_nickname_can_wake_but_other_mention_and_substrings_do_not(self):
        self.rule['group']['aliases'] = '小鱼，星星'
        self.incoming(text='我家的小鱼干很好吃')
        self.incoming(text='@其他人 小鱼，帮我看看')
        self.next(False)
        self.incoming(text='小鱼，帮我看看')
        self.assertEqual(json.loads(self.next()['details'])['groupTrigger'], 'nickname')
        self.svc.desktop(dict(type='forget', chat=self.chat))
        self.rule['group']['names'] = False
        self.incoming(text='小鱼，帮我看看')
        self.next(False)

    def test_owner_message_to_others_respects_guard_and_own_member_override(self):
        self.incoming('master','@别人 看看')
        self.next(False)
        self.rule['group'].update(guardOwner=False)
        self.incoming('master','@别人 看看')
        self.assertEqual(json.loads(self.next()['details'])['groupTrigger'],'master')
        self.rule['group'].update(members={'master':dict(mode='chance',chance=0)})
        self.incoming('master','天气真好')
        self.next(False)
        self.incoming('master','@海星 看看',at_me=True)
        self.next()

    def test_idle_cannot_send_after_expiry_or_bridge_restart(self):
        import time
        self.rule['group'].update(idleEnabled=True,idleStart='00:00',idleEnd='00:00',idleMinutes=5)
        self.svc.last_heartbeat = time.monotonic()
        base = time.time()
        self.incoming()
        with patch('time.time',return_value=base+301):
            self.svc.groups.idle_tick(self.options,base+301)
            self.process('来聊聊呀')
        with patch('time.time',return_value=base+422):
            self.assertFalse(self.due())
        self.incoming()
        self.svc.bind_bridge(self.account,'new')
        self.svc.ready=True
        self.svc.last_heartbeat=time.monotonic()
        self.svc.groups.idle_tick(self.options,base+86400)
        self.next(False)

    def test_chance_grid_and_other_users_settings_do_not_revoke_this_turn(self):
        import group_behavior as g
        for percent in (0, .1, 6, 25, 100):
            p = dict(g.DEFAULTS, member='', master=False, mode='chance', chance=percent)
            hits = sum(bool(g.decide(p,{},'one','普通闲聊',now=1900000000,roll=lambda:(i+.5)/1000))
                       for i in range(1000))
            self.assertEqual(hits,round(10*percent))
        self.incoming('master')
        self.process()
        self.rule['group']['members']={'two':dict(mode='mute')}
        self.ack()

    def test_session_quota_is_per_account_and_persists_after_reopen(self):
        file = self.svc.settings_path.parent/'groups.sqlite3'
        store = Store(file)
        try:
            with store.db:
                store.groups.save('a',self.chat,{'silent':1900000000})
            for n in range(30):
                store.add('a',str(n)+'@chatroom',str(n),'member','test')
            self.assertTrue(store.groups.full('a','new@chatroom',15,1900000000))
            self.assertFalse(store.groups.full('b','new@chatroom',15,1900000000))
        finally:
            store.close()
        store = Store(file)
        try:
            self.assertEqual(store.groups.read('a',self.chat)['silent'],1900000000)
            self.assertEqual(store.groups.read('b',self.chat),{})
            store.forget('a',self.chat)
            self.assertEqual(store.groups.read('a',self.chat),{})
        finally:
            store.close()

    def test_snapshot_no_ordinary_or_group_tool_invocation_for_mute_or_owner(self):
        self.rule['group'].update(members={'one': {'mode':'mute'}})
        self.incoming('one','@海星 你在吗',at_me=True)
        self.next(False)
        self.rule['group']['members']['one']={'mode':'always'}
        self.incoming('one')
        self.process()
        self.rule['mode']='at'
        self.assertFalse(self.due())

    def test_no_idle_for_never_selected_or_reused_human_epoch(self):
        import group_behavior as g
        p=dict(g.DEFAULTS,idleEnabled=True,idleStart='00:00',idleEnd='00:00')
        now=1900000000
        self.assertFalse(g.idle_eligible(p,{},now))
        state=dict(human=now-3700)
        self.assertTrue(g.idle_eligible(p,state,now))
        g.claim_idle(state,now)
        self.assertFalse(g.idle_eligible(p,state,now+86400))
        state['human']=now+20
        self.assertFalse(g.idle_eligible(p,state,now+3800))
        self.assertTrue(g.idle_eligible(p,state,now+7300))
        self.assertFalse(g.idle_eligible(dict(p,idleEnabled=False),state,now+7300))
        state['silent']=now+8100
        self.assertFalse(g.idle_eligible(p,state,now+7300))

    def test_actual_persona_runtime_gets_group_identity_without_private_commands(self):
        import os
        import subprocess
        stage=Path(os.environ.get('WEBRIDGE_TEST_STAGE') or 'stage').resolve()
        if not (stage / 'persona-runtime/node.exe').exists():
            self.skipTest('Requires staged Node')
        code = """
import sys,json
from pathlib import Path
sys.path.insert(0,'.')
from persona_engine import compose
result = compose({'persona':dict(name='海星',ownerName='船长')}, Path(sys.argv[1]),
                 dict(chat='group@chatroom',sender='A',text='帮忙看看'),False,2,'测试群',
                 dict(relationship='群内身份',reason='at',members=['A','B'],avgLength=14,expressions=['好耶']))
body = json.dumps(result,ensure_ascii=False)
assert '群内绑定的主人' in body and '船长' in body and '不增加任何工具' in body
assert '14 个字' in body and '好耶' in body
"""
        run=subprocess.run([str(stage/'python/python.exe'),'-B','-X','utf8','-c',code,str(self.svc.settings_path.parent)],
                           cwd=stage,capture_output=True,timeout=20)
        self.assertEqual(run.returncode,0,run.stderr.decode('utf8','replace')[-700:])

    def test_running_reply_cannot_be_restarted_after_the_groups_batch_deadline(self):
        self.rule['group'].update(mode='all',settleMs=100,maxBatchMs=500)
        with patch('time.time',return_value=1900000000) as now:
            self.incoming(text='第一句')
            now.return_value+=.2
            first=self.next()
            self.svc.turn_control=TurnControl(first['id'],self.svc.turn_lock)
            now.return_value+=5
            self.incoming(text='第二句')
            self.assertFalse(self.svc.turn_control.cancelled.is_set())
            now.return_value+=.15
            self.assertEqual(self.next()['text'],'第二句')

    def test_running_batch_uses_first_message_clock_even_on_interruption(self):
        self.rule['group'].update(mode='all',settleMs=200,maxBatchMs=500)
        with patch('time.time',return_value=1900000000) as now:
            self.incoming(text='第一句')
            now.return_value+=.45
            first=self.next()
            self.svc.turn_control=TurnControl(first['id'],self.svc.turn_lock)
            self.incoming(text='立即补充')
            self.assertTrue(self.svc.turn_control.cancelled.is_set())
            now.return_value+=.06
            self.assertEqual(self.next()['text'],'第一句\n立即补充')

    def test_group_nickname_can_wake_but_other_mention_and_substrings_do_not(self):
        self.rule['group']['aliases'] = '小鱼，星星'
        self.incoming(text='我家的小鱼干很好吃')
        self.incoming(text='@其他人 小鱼，帮我看看')
        self.next(False)
        self.incoming(text='小鱼，帮我看看')
        self.assertEqual(json.loads(self.next()['details'])['groupTrigger'], 'nickname')
        self.svc.desktop(dict(type='forget', chat=self.chat))
        self.rule['group']['names'] = False
        self.incoming(text='小鱼，帮我看看')
        self.next(False)

    def test_owner_message_to_others_respects_guard_and_own_member_override(self):
        self.incoming('master','@别人 看看')
        self.next(False)
        self.rule['group'].update(guardOwner=False)
        self.incoming('master','@别人 看看')
        self.assertEqual(json.loads(self.next()['details'])['groupTrigger'],'master')
        self.rule['group'].update(members={'master':dict(mode='chance',chance=0)})
        self.incoming('master','天气真好')
        self.next(False)
        self.incoming('master','@海星 看看',at_me=True)
        self.next()

    def test_idle_cannot_send_after_expiry_or_bridge_restart(self):
        import time
        self.rule['group'].update(idleEnabled=True,idleStart='00:00',idleEnd='00:00',idleMinutes=5)
        self.svc.last_heartbeat = time.monotonic()
        base = time.time()
        self.incoming()
        with patch('time.time',return_value=base+301):
            self.svc.groups.idle_tick(self.options,base+301)
            self.process('来聊聊呀')
        with patch('time.time',return_value=base+422):
            self.assertFalse(self.due())
        self.incoming()
        self.svc.bind_bridge(self.account,'new')
        self.svc.ready=True
        self.svc.last_heartbeat=time.monotonic()
        self.svc.groups.idle_tick(self.options,base+86400)
        self.next(False)

    def test_chance_grid_and_other_users_settings_do_not_revoke_this_turn(self):
        import group_behavior as g
        for percent in (0, .1, 6, 25, 100):
            p = dict(g.DEFAULTS, member='', master=False, mode='chance', chance=percent)
            hits = sum(bool(g.decide(p,{},'one','普通闲聊',now=1900000000,roll=lambda:(i+.5)/1000))
                       for i in range(1000))
            self.assertEqual(hits,round(10*percent))
        self.incoming('master')
        self.process()
        self.rule['group']['members']={'two':dict(mode='mute')}
        self.ack()

    def test_session_quota_is_per_account_and_persists_after_reopen(self):
        file = self.svc.settings_path.parent/'groups.sqlite3'
        store = Store(file)
        try:
            with store.db:
                store.groups.save('a',self.chat,{'silent':1900000000})
            for n in range(30):
                store.add('a',str(n)+'@chatroom',str(n),'member','test')
            self.assertTrue(store.groups.full('a','new@chatroom',15,1900000000))
            self.assertFalse(store.groups.full('b','new@chatroom',15,1900000000))
        finally:
            store.close()
        store = Store(file)
        try:
            self.assertEqual(store.groups.read('a',self.chat)['silent'],1900000000)
            self.assertEqual(store.groups.read('b',self.chat),{})
            store.forget('a',self.chat)
            self.assertEqual(store.groups.read('a',self.chat),{})
        finally:
            store.close()

    def test_snapshot_no_ordinary_or_group_tool_invocation_for_mute_or_owner(self):
        self.rule['group'].update(members={'one': {'mode':'mute'}})
        self.incoming('one','@海星 你在吗',at_me=True)
        self.next(False)
        self.rule['group']['members']['one']={'mode':'always'}
        self.incoming('one')
        self.process()
        self.rule['mode']='at'
        self.assertFalse(self.due())

    def test_no_idle_for_never_selected_or_reused_human_epoch(self):
        import group_behavior as g
        p=dict(g.DEFAULTS,idleEnabled=True,idleStart='00:00',idleEnd='00:00')
        now=1900000000
        self.assertFalse(g.idle_eligible(p,{},now))
        state=dict(human=now-3700)
        self.assertTrue(g.idle_eligible(p,state,now))
        g.claim_idle(state,now)
        self.assertFalse(g.idle_eligible(p,state,now+86400))
        state['human']=now+20
        self.assertFalse(g.idle_eligible(p,state,now+3800))
        self.assertTrue(g.idle_eligible(p,state,now+7300))
        self.assertFalse(g.idle_eligible(dict(p,idleEnabled=False),state,now+7300))
        state['silent']=now+8100
        self.assertFalse(g.idle_eligible(p,state,now+7300))

    def test_actual_persona_runtime_gets_group_identity_without_private_commands(self):
        import os
        import subprocess
        stage=Path(os.environ.get('WEBRIDGE_TEST_STAGE') or 'stage').resolve()
        if not (stage / 'persona-runtime/node.exe').exists():
            self.skipTest('Requires staged Node')
        code = """
import sys,json
from pathlib import Path
sys.path.insert(0,'.')
from persona_engine import compose
result = compose({'persona':dict(name='海星',ownerName='船长')}, Path(sys.argv[1]),
                 dict(chat='group@chatroom',sender='A',text='帮忙看看'),False,2,'测试群',
                 dict(relationship='群内身份',reason='at',members=['A','B'],avgLength=14,expressions=['好耶']))
body = json.dumps(result,ensure_ascii=False)
assert '群内绑定的主人' in body and '船长' in body and '不增加任何工具' in body
assert '14 个字' in body and '好耶' in body
"""
        run=subprocess.run([str(stage/'python/python.exe'),'-B','-X','utf8','-c',code,str(self.svc.settings_path.parent)],
                           cwd=stage,capture_output=True,timeout=20)
        self.assertEqual(run.returncode,0,run.stderr.decode('utf8','replace')[-700:])


if __name__ == '__main__':
    unittest.main()

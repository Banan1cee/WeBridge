import json
import random
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import affinity
from conversation import ConversationService, Store

class AffinityRules(unittest.TestCase):
    def test_bounds_modes_and_refusal_rate(self):
        self.assertEqual(affinity.apply(100, '谢谢', lambda: 0)['score'], 100)
        self.assertEqual(affinity.apply(-999, '辱骂', lambda: 0)['score'], -999)
        self.assertEqual(affinity.mode(19), 'normal')
        self.assertEqual(affinity.mode(20), 'buddy')
        self.assertEqual(affinity.mode(50), 'spoiled')
        self.assertEqual(affinity.mode(80), 'couple')
        self.assertEqual(affinity.address(50), '宝宝')
        self.assertEqual(affinity.address(80), '老公')
        self.assertEqual(affinity.refusal_rate(-25), .5)
        self.assertEqual(affinity.refusal_rate(-50), 1.0)

    def test_update_then_random_decision_and_recovery(self):
        self.assertTrue(affinity.apply(-24, '垃圾', lambda: .49)['refused'])  # becomes -25, 50%
        self.assertFalse(affinity.apply(-24, '垃圾', lambda: .50)['refused'])
        self.assertEqual(affinity.apply(-11, '叫爸爸', lambda: 1)['score'], -1)
        self.assertEqual(affinity.apply(0, '谢谢你', lambda: 1)['score'], 1)
        self.assertEqual(affinity.apply(0, '普通提问', lambda: 0)['delta'], 0)

    def test_preset_50_and_minus_50_replay_design_rules(self):
        # +50 is the spoiled tier: positive input remains helpful and addresses 宝宝.
        plus = affinity.apply(50, '请帮我看看', lambda: 1)
        self.assertEqual((plus['score'], plus['mode'], plus['address']), (50, 'spoiled', '宝宝'))
        plus = affinity.apply(50, '谢谢你，辛苦了', lambda: 1)
        self.assertEqual(plus['score'], 51)
        # -50 is the refusal ceiling: update first, then every negative draw refuses.
        minus = affinity.apply(-50, '普通请求', lambda: 0.999999)
        self.assertEqual(minus['refusal_rate'], 1.0)
        self.assertTrue(minus['refused'])
        minus = affinity.apply(-50, '叫爸爸', lambda: 1)
        self.assertEqual((minus['score'], minus['refusal_rate']), (-40, .8))
        self.assertFalse(minus['refused'])

    def test_store_isolated_by_account_group_sender(self):
        db = sqlite3.connect(':memory:')
        db.row_factory = sqlite3.Row
        affinity.ensure_table(db)
        affinity.update(db, 'a', 'g1@chatroom', 'u', '谢谢', 1, lambda: 1)
        affinity.update(db, 'a', 'g2@chatroom', 'u', '谢谢', 1, lambda: 1)
        affinity.update(db, 'a', 'g1@chatroom', 'v', '谢谢', 1, lambda: 1)
        self.assertEqual(affinity.get(db, 'a', 'g1@chatroom', 'u')['score'], 1)
        self.assertEqual(affinity.get(db, 'a', 'g2@chatroom', 'u')['score'], 1)
        self.assertEqual(affinity.get(db, 'a', 'g1@chatroom', 'v')['score'], 1)
        self.assertEqual(affinity.get(db, 'a', 'private', 'u')['score'], 0)

class AffinityIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = self.addCleanup
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.svc = ConversationService('fake', Path.cwd() / 'none', self.store, Mock())
        self.account = 'account'
        self.chat = 'alpha@chatroom'
        self.rule = dict(id=self.chat, account=self.account, mode='group', group={})
        self.options = dict(wechatAccount=self.account, persona={'name':'海星'}, replyDelayMs=0,
                            approvalContact=dict(account=self.account, id='master'), routes=[self.rule])
        self.svc.bind_bridge(self.account, 'test')
        self.svc.ready = True

    def incoming(self, sender='u', text='@海星 你好', **kw):
        n = getattr(self, '_n', 0) + 1; self._n = n
        with patch('conversation.settings_at', return_value=self.options):
            self.svc.receive(dict(chat_id=self.chat, sender_id=sender, account_id=self.account,
                                  senderName=sender, text=text, msg_id='m'+str(n), at_me=True, **kw))

    def test_target_updates_and_refusal_skips_queue(self):
        self.store.db.execute('INSERT INTO group_affinity(account,chat,sender,score) VALUES(?,?,?,?)',
                              (self.account, self.chat, 'u', -24))
        with patch('affinity.random.random', return_value=0):
            self.incoming(text='@海星 垃圾')
            self.assertIsNone(self.store.next(self.account))
        row = self.store.db.execute('SELECT score FROM group_affinity WHERE account=? AND chat=? AND sender=?',
                                    (self.account, self.chat, 'u')).fetchone()
        self.assertEqual(row['score'], -25)

    def test_private_message_does_not_create_table_row(self):
        with patch('conversation.settings_at', return_value=self.options):
            self.svc.receive(dict(chat_id='private', sender_id='u', account_id=self.account,
                                  senderName='u', text='谢谢', msg_id='p1', at_me=True))
        self.assertIsNone(self.store.db.execute('SELECT 1 FROM group_affinity').fetchone())

if __name__ == '__main__':
    unittest.main()

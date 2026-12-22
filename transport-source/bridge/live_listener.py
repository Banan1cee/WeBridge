"""Seed newly registered WeBridge conversations without consuming their first live message."""

import time
import re
import sqlite3
import xml.etree.ElementTree as ET

from wechatauto.db import Listener


FILE_CODE = (6 << 32) | 49


def file_card(content):
    if not isinstance(content, str) or len(content) > 2 * 1024 * 1024 or '<!' in content.replace('<![CDATA[', ''):
        return False
    try:
        root = ET.fromstring(re.sub(r'^[^<\r\n]+:\s*', '', content.strip(), count=1))
    except ET.ParseError:
        return False
    apps = [root] if root.tag == 'appmsg' else root.findall('appmsg') if root.tag == 'msg' else []
    return len(apps) == 1 and apps[0].findtext('type', '').strip() == '6'


def is_file(msg):
    code = msg.get('local_type', msg.get('type_code'))
    return (code == FILE_CODE or (code is None and msg.get('type') == '文件') or
            (code in (49, None) and msg.get('type') in ('文件', '文件/链接/卡片') and file_card(msg.get('content'))))


class LiveListener(Listener):
    def __init__(self, db, started_at, file_chats=None, **options):
        super().__init__(db, **options)
        self.started_at = int(started_at)
        self.last_success = time.monotonic()
        self.file_chats = file_chats
        self.next_check = 0
        self.files = {}

    def _dispatch(self, user, msgs):
        # Both paths run on the poll thread. Use the same per-chat worker and
        # never advance a cursor for a file ahead of the normal polling range.
        batch = []
        for msg in msgs:
            if is_file(msg) and msg.get('sender_username'):
                key = user, msg.get('shard'), msg['local_id']
                if key in self.files:
                    continue
                self.files[key] = msg['create_time']
            batch.append(msg)
        if batch:
            super()._dispatch(user, batch)

    def recover_files(self, user, since):
        end = max(self._watermark.get(user, 0), self._inflight.get(user, 0))
        if not end or not self._callbacks.get(user):
            return

        def recent(tables):
            rows = self.db._shard_rows(tables,
                'WHERE sort_seq BETWEEN ? AND ? AND create_time >= ? AND local_type IN (49, ?)',
                (since * 1000, end, since, FILE_CODE), 'ORDER BY sort_seq DESC', per_shard_limit=100)
            rows = [row for row in rows if (user, row['shard'], row['local_id']) not in self.files]
            if not rows:
                return []
            maps = self.db._shard_maps(tables)
            return [self.db._msg_row_to_dict(row, maps) for row in sorted(rows, key=lambda r: r['sort_seq'])]

        rows = self.db._run_msg_query(user, recent) or []
        found = [msg for msg in rows if msg.get('sender_username') and is_file(msg)]
        if found:
            print(f'WEBRIDGE: 补查发现 {len(found)} 条文件消息。', flush=True)
            self._dispatch(user, found)

    def _poll_once(self):
        super()._poll_once()
        self.last_success = time.monotonic()
        if getattr(self, 'file_chats', None) and self.last_success >= self.next_check:
            self.next_check = self.last_success + 4
            since = max(self.started_at, int(time.time()) - 110)
            self.files = {k: ts for k, ts in self.files.items() if ts >= since}
            for user in self.file_chats():
                try:
                    self.recover_files(user, since)
                except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
                    print('WEBRIDGE: 微信文件补查失败 ' + type(exc).__name__, flush=True)

    def stalled(self):
        return time.monotonic() - self.last_success > 180

    def add_listener(self, user, callback):
        if user not in self._watermark:
            def initial_sequence(tables):
                live = self.db._shard_rows(tables, 'WHERE create_time >= ? AND sort_seq > 0', (self.started_at,),
                                           'ORDER BY sort_seq ASC', per_shard_limit=1)
                if live:
                    return min(row['sort_seq'] for row in live) - 1
                history = self.db._shard_rows(tables, 'WHERE create_time < ? AND sort_seq > 0', (self.started_at,),
                                              'ORDER BY sort_seq DESC', per_shard_limit=1)
                return max((row['sort_seq'] for row in history), default=None)

            # For a new table not yet visible in the database snapshot, WeChat's sort sequence is epoch ms.
            initial = self.db._run_msg_query(user, initial_sequence)
            self._watermark[user] = max(0, initial if initial is not None else self.started_at * 1000 - 1)
        return super().add_listener(user, callback)

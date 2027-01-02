"""Connect the packaged Windows transport to WeBridge's local service."""

import os
import json
import sqlite3
import _thread
from contextvars import ContextVar
from hashlib import sha256
from pathlib import Path
import sys
import threading
import time


ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ['WEBRIGE_BRIDGE_DATA'])
STATE = Path(os.environ.get('WEBRIGE_STATE') or DATA.parent.parent)
SETTINGS = Path(os.environ.get('WEBRIGE_SETTINGS') or STATE / 'settings.json')
DELIVERY_ID = ContextVar('delivery_id', default=None)
TEXT_WINDOW = ContextVar('text_window', default=None)
sys.path.insert(0, str(ROOT))
from attachments import fingerprint, make_directory
from delivery_status import DISCOVERY, NOTES
from conversation import group_mentions_only, routes, settings_at, option
import group_behavior as groups
from media_features import asr_runtime, section, sticker_enabled
from wechat_accounts import account_directory
sys.path[:0] = [str(ROOT / 'bridge'), str(ROOT / 'examples')]

import engine as bridge
from chat_images import MAX_WAIT, RecentImages, select_image
from app import BridgeRuntime
import moments
from pat import looks_like_pat, parse_pat, targets_self

# Keep the installed UIA provider selection separate from the verified
# foreground sender. Both providers must pass the same checks before paste.
bridge.WEBRIGE_UIA_ONLY = True
bridge.WEBRIGE_NATIVE_UIA = os.environ.get('WEBRIGE_NATIVE_UIA') == '1'
bridge.WEBRIGE_REQUIRE_WINDOW_OWNERSHIP = True


# The original bridge paths derive from the installation root. Its mutable files
# belong to this user's WeBridge directory instead.
bridge.CONFIG_PATH = str(DATA / 'config.json')
bridge.bridge_config.configure(ROOT, bridge.CONFIG_PATH)
bridge.bridge_log.configure(log_file=str(DATA / 'transport.log'), boot_log=str(DATA / 'transport-boot.log'), level='info')
bridge.ROOT = str(DATA.parent)
bridge.CONFIG_MTIME_AT_START = os.path.getmtime(bridge.CONFIG_PATH)
bridge.LOG_FILE = str(DATA / 'transport.log')
bridge.SKIP_OLDER_THAN = 0
bridge.voice_runtime = lambda cfg=None: asr_runtime(STATE, settings_at(SETTINGS))
if not bridge.reload_config():
    raise RuntimeError('WeBridge 传输配置无法加载。')


class DisabledMoments:
    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        return self

    def stop(self):
        pass


moments.MomentsReader = DisabledMoments


class WeBridge(BridgeRuntime):
    def warmup(self):
        # Heartbeat already observes the window. Starting a second provider
        # probe here races it and can toggle WeChat while the user is typing.
        bridge.log('[delivery] stage=warmup probe=passive')

    def delivery_progress(self, phase):
        """Only report stage names. Never retry an input because reporting failed."""
        from runtime_kernel_api import KernelApiError
        identifier = DELIVERY_ID.get()
        if identifier:
            try:
                self.delivery_api.post('/api/reminders/progress', json={'id': identifier, 'phase': phase},
                                       timeout=0.6, require_ok=False)
            except KernelApiError:
                bridge.log('[delivery] progress unavailable: ' + phase)

    def make_listener(self, listener_type):
        from live_listener import LiveListener

        self.pending = DATA / ('pending-' + sha256(self.db.wxid.encode()).hexdigest() + '.sqlite3')
        self.followups = {}
        self.followup_lock = threading.Lock()
        self.recent_images = RecentImages()
        with sqlite3.connect(self.pending) as db:
            db.execute('CREATE TABLE IF NOT EXISTS inbox(id TEXT PRIMARY KEY, payload TEXT, created INTEGER)')
            db.execute('PRAGMA secure_delete=ON')
            expired = db.execute('DELETE FROM inbox WHERE created < ?', (time.time() - 86400,)).rowcount
            if expired:
                print(f'WEBRIDGE: 已过期的未接收消息 {expired} 条，未自动重放。', flush=True)
        self.uia_activity = threading.Event()
        self.retry_wake = threading.Event()
        self.post_lock = threading.Lock()
        self.folder_autosave = None
        try:
            from folder_autosave import FolderAutosave
            self.folder_autosave = FolderAutosave(self)
        except Exception as exc:
            bridge.log('folderImage init failed: %s' % type(exc).__name__)
        threading.Thread(target=self.retry_pending, daemon=True, name='wechat-inbox').start()
        threading.Thread(target=self.backfill_history, daemon=True, name='wechat-history').start()
        def file_chats():
            return [chat for chat, rule in routes(settings_at(SETTINGS), self.db.wxid).items()
                    if rule.get('enabled', True)]
        return LiveListener(self.db, bridge.START_TS, interval=0.4, file_chats=file_chats)

    def backfill_history(self):
        from receiver_mixin import parse_quote_content, quote_content_text
        for chat, rule in routes(settings_at(SETTINGS), self.me).items():
            if (not chat.endswith('@chatroom') or not rule.get('enabled', True)
                    or rule.get('recordGroup') is not True or rule.get('backfillGroup') is not True):
                continue
            try:
                items = []
                for msg in reversed(self.db.get_messages(chat, limit=100)):
                    sender = msg.get('sender_username')
                    created = msg.get('create_time') or 0
                    if (not sender or sender == self.me or created >= int(bridge.START_TS)
                            or time.time() - created > 30 * 86400 or rule.get('sender') not in (None, '', sender)):
                        continue
                    content = bridge._GROUP_SENDER_PREFIX_RE.sub('', msg.get('content') or '', count=1).strip()
                    if msg.get('type') != '文本':
                        content = quote_content_text(parse_quote_content(content)) or '[%s]' % msg.get('type')
                    items.append(dict(sender=sender, name=self.db.get_nickname(sender) or '微信联系人',
                                      text=content[:2000], created=created,
                                      source='%s:%s:%s' % (chat, msg.get('shard') or '', msg['local_id'])))
                if items:
                    from runtime_kernel_api import KernelApi
                    api = KernelApi(bridge.LOCAL_HTTP, self.bot_url.rsplit('/webhook', 1)[0], self.token)
                    api.post('/api/wechat/history', json={'account': self.me, 'chat': chat, 'items': items})
            except Exception as exc:
                print('WEBRIDGE: 未能补录最近群消息 ' + type(exc).__name__, flush=True)

    def retry_pending(self):
        while True:
            self.retry_wake.clear()
            try:
                self.flush_pending()
            except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                print('WEBRIDGE: 微信收件队列异常 ' + type(exc).__name__, flush=True)
            self.retry_wake.wait(5)

    def flush_pending(self):
        from runtime_kernel_api import KernelApi, KernelApiError
        api = KernelApi(bridge.LOCAL_HTTP, self.bot_url.rsplit('/webhook', 1)[0], self.token)
        with self.post_lock, sqlite3.connect(self.pending) as db:
            db.execute('PRAGMA secure_delete=ON')
            while True:
                row = db.execute('SELECT id,payload FROM inbox ORDER BY rowid LIMIT 1').fetchone()
                if not row:
                    return
                try:
                    api.post('/webhook/wechat', json=json.loads(row[1]), timeout=10)
                except (KernelApiError, ValueError):
                    bridge.log_throttled('inbox-retry', '内核未确认接收，消息已保留并等待重试。', ttl=30)
                    return
                db.execute('DELETE FROM inbox WHERE id=?', (row[0],))
                db.commit()

    def _pat_feature_on(self):
        return settings_at(SETTINGS).get('patEnabled') is True

    def account_send_allowed(self, where, engine=None):
        selected = account_directory(settings_at(SETTINGS))
        if not selected or selected != self.db.account or not super().account_send_allowed(where, engine):
            return False
        # The parent verifies the current HWND and its PID every time. Only
        # reuse the expensive open-file evidence inside this one send attempt.
        proof = TEXT_WINDOW.get()
        pid = self.ACCOUNT.get('pid')
        if proof is None:
            return self._window_account_matches(pid) is True
        def identity():
            return (self.db, self.db.account, self.db.wxid, self.db.account_dir,
                    self.ACCOUNT.get('hwnd'), self.ACCOUNT.get('pid'), self.ACCOUNT.get('verified'))
        key = identity()
        if (not pid or not self.ACCOUNT.get('hwnd') or not self.ACCOUNT.get('verified')
                or not self.wechat_window_alive()):
            return False
        if proof and proof[0] != key:
            return False
        if proof and time.monotonic() < proof[1]:
            return True
        start = time.monotonic()
        valid = self._window_account_matches(pid) is True
        elapsed = time.monotonic() - start
        bridge.log('[delivery] stage=account elapsed_ms=%d verified=%s' % (elapsed * 1000, valid))
        if (not valid or key != identity() or selected != account_directory(settings_at(SETTINGS))
                or not self.wechat_window_alive() or not super().account_send_allowed(where, engine)
                or key != identity()):
            return False
        proof[:] = [key, time.monotonic() + 4.0]
        return True

    def send_policy_allows(self, chat_username, chat_display_name):
        identifier = DELIVERY_ID.get()
        return ((identifier is None or self.media_allowed(identifier))
                and super().send_policy_allows(chat_username, chat_display_name))

    def attachment_kind(self, msg):
        from live_listener import is_file
        if msg.get('local_type', msg.get('type_code')) == (57 << 32) | 49:
            return ''
        if msg.get('type') == '图片':
            return 'image'
        if is_file(msg):
            return 'file'
        return ''

    def get_attachment(self, msg, kind):
        from receiver_mixin import run_media_with_timeout

        # Image understanding is intentionally saved-image-only.  Do not fall
        # back to encrypted media-cache reads, key discovery, or screenshots.
        # The folder_autosave hook owns the explicit UIA Save As route.
        if kind == 'image':
            bridge.log('图片附件跳过媒体缓存：仅允许另存到看图文件夹后识别')
            return None

        cache = DATA / 'media-cache'
        digest = sha256(repr((self.db.wxid, msg['username'], msg.get('shard'), msg['local_id'])).encode()).hexdigest()
        dest = make_directory(cache / digest)
        chat, lid, shard = msg['username'], int(msg['local_id']), msg.get('shard')
        timeout = 20
        if kind == 'image':
            budget = option(settings_at(SETTINGS), 'imageWait', MAX_WAIT, 0, MAX_WAIT)
            deadline = time.monotonic() + budget
            timeout = budget + 0.4

        def collect():
            media = self._get_media()
            if kind == 'image':
                def read_full():
                    return media.download_image(chat, lid, save_dir=str(dest), shard=shard, tier='full')

                def request_original(until):
                    return self.image_ui_fallback(msg, original_deadline=until)

                return select_image(read_full, dest, deadline,
                                    None if msg.get('quoted') or msg.get('passive_image') else request_original,
                                    bridge.log, prefer_original=msg.get('prefer_original', False))
            else:
                for delay in (0, 0.5, 1.5, 3, 4, 4, 4):
                    time.sleep(delay)
                    try:
                        path = media.download_file(chat, lid, save_dir=str(dest), shard=shard)
                    except (OSError, sqlite3.Error):
                        continue
                    if path:
                        name = Path(path).name.removeprefix(f'{chat}_{lid}_')
                        return path, name
            return None

        outcome = run_media_with_timeout(collect, '图片' if kind == 'image' else '文件', msg, bridge.log, timeout=timeout)
        if outcome:
            path, name = outcome
            path, _ = fingerprint(path, cache)
            return {'path': path, 'name': name or Path(path).name}
        return None

    def on_message(self, msg, listener):
        chat = msg.get('username') or ''
        sender = msg.get('sender_username') or ''
        raw = msg.get('content') or ''
        mtype = msg.get('type')
        type_code = msg.get('local_type', msg.get('type_code'))
        structured_pat = mtype in {'系统消息', '文件/链接/卡片'} or type_code in {62, (62 << 32) | 49}
        event = parse_pat(raw) if structured_pat and looks_like_pat('系统消息', raw) else None
        if event and not sender and not chat.endswith('@chatroom'):
            sender = chat
        try:
            created = float(msg.get('create_time') or 0)
        except (TypeError, ValueError):
            return
        # A real chat update can expose the native controls after startup.
        # Signal the heartbeat without doing COM work on the listener thread.
        if chat and created >= int(bridge.START_TS) and msg.get('local_id'):
            self.uia_activity.set()
        if (not chat or not sender or sender == self.me or not msg.get('local_id') or
                not created or created < int(bridge.START_TS) or time.time() - created > bridge.STALE_AFTER):
            return
        if (not event and mtype not in ('文本', '引用', '引用消息', '语音', '表情', '动画表情')
                and not self.attachment_kind(msg) and not (mtype == '文件/链接/卡片' and '<refermsg' in raw)):
            return
        # Listener already serializes callbacks per chat. Persist before its
        # watermark advances instead of pushing into the lossy batching queue.
        self.forward(dict(msg), chat, sender, event)

    def quoted_file(self, chat, sender, server_id):
        from live_listener import FILE_CODE, is_file
        if not server_id or not server_id.isdecimal() or len(server_id) > 19 or not 0 < int(server_id) < 2**63:
            return None

        def lookup(tables):
            rows = self.db._shard_rows(tables, 'WHERE server_id=? AND local_type IN (49, ?)',
                                       (int(server_id), FILE_CODE), per_shard_limit=2)
            if len(rows) == 1:
                return self.db._msg_row_to_dict(rows[0], self.db._shard_maps(tables))

        original = self.db._run_msg_query(chat, lookup)
        if not original or original.get('sender_username') != sender or not is_file(original):
            return None
        return self.get_attachment(dict(original, username=chat, quoted=True), 'file')

    def quoted_image(self, chat, server_id):
        if not server_id or not server_id.isdecimal() or len(server_id) > 19 or not 0 < int(server_id) < 2**63:
            return None
        rows = self.db._run_msg_query(chat, lambda tables: self.db._shard_rows(
            tables, 'WHERE server_id=? AND local_type=3', (int(server_id),), per_shard_limit=2))
        if not rows or len(rows) != 1:
            return None
        return self.get_attachment(dict(username=chat, local_id=rows[0]['local_id'],
                                        shard=rows[0]['shard'], quoted=True), 'image')

    def quoted_emoji(self, chat, quoted):
        """A quoted sticker only carries its md5 in the quote XML.

        Try the local sticker cache first. If the picture isn't cached, look for
        the original sticker message in the same chat (it has cdnurl + aeskey)
        and fetch its preview the same way a directly received sticker is read.
        """
        from emoji_vision import attributes, load_preview
        attrs = attributes(quoted)
        digest = attrs.get('md5', '').lower()
        if not digest:
            return None
        preview = load_preview(self.db.account_dir, quoted, allow_network=False)
        if preview is not None:
            return preview
        try:
            rows = self.db.get_messages(chat, limit=300) or []
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            rows = []
        for row in reversed(rows):
            text = str(row.get('content') or '')
            if digest in text.lower() and 'cdnurl' in text:
                try:
                    return load_preview(self.db.account_dir, text, allow_network=True)
                except (OSError, RuntimeError, ValueError):
                    return None
        return None

    def forward(self, msg, chat, sender, pat_event=None):
        from receiver_mixin import parse_quote_content, quote_content_text

        group = chat.endswith('@chatroom')
        settings = settings_at(SETTINGS)
        rule = routes(settings, self.db.wxid).get(chat)
        mention_required = group_mentions_only(chat, rule or {})
        content = bridge.fix_garbled((msg.get('content') or '').strip())
        if group:
            content = bridge._GROUP_SENDER_PREFIX_RE.sub('', content, count=1).strip()
        attachment = None
        route_probe = False
        kind = self.attachment_kind(msg)
        quote = None
        quoted_id = ''
        allowed = rule and rule.get('enabled', True) and (not rule.get('sender') or rule['sender'] == sender)
        smart = allowed and groups.smart(chat, rule)
        if pat_event:
            names = self._pat_self_names(chat)
            if (not self._pat_feature_on() or not targets_self(pat_event, names)
                    or targets_self({'target': pat_event.get('source')}, names)
                    or time.time() - float(getattr(self, 'PAT_SENT', {}).get(chat, 0) or 0) < 15):
                return
            content = '对方在微信里拍了拍你。'
        elif kind or msg.get('type') in ('语音', '表情', '动画表情'):
            if not rule or not rule.get('enabled', True) or (rule.get('sender') and rule['sender'] != sender):
                route_probe = True
                content = '收到未开放处理的微信媒体消息。'
            elif not kind and mention_required and msg.get('type') == '语音':
                return
            elif kind:
                image_key = (self.db.wxid, chat, sender)
                with self.followup_lock:
                    if kind == 'image':
                        self.recent_images.remember(image_key, msg)
                    else:
                        self.recent_images.items.pop(image_key, None)
                if kind == 'image' and mention_required:
                    msg = dict(msg, passive_image=True)
                # Images are handled by FolderAutosave below.  Calling the
                # generic attachment reader here would re-enable the old
                # media-key/decrypt route before the safe Save As hook runs.
                if kind == 'image' and getattr(self, 'folder_autosave', None) is not None:
                    attachment = None
                else:
                    try:
                        attachment = self.get_attachment(msg, kind)
                    except (OSError, RuntimeError, ValueError):
                        attachment = None
                if attachment:
                    content = '收到微信' + ('图片' if kind == 'image' else '文件') + '附件。'
                else:
                    print('WEBRIDGE: 附件读取未完成，请确认微信已下载对应消息。', flush=True)
                    if mention_required and kind not in ('file', 'image'):
                        return
                    content = '微信收到了附件消息，但没有取得文件。请在电脑微信完成下载，再引用原消息追问。'
            elif msg.get('type') == '语音':
                content = self.transcribe_voice(msg)
            else:
                from emoji_vision import load_preview, save_original
                collect = section(settings, 'stickers').get('collect') is True
                recognize = settings.get('recognizeStickers') is True
                if not (collect or recognize):
                    return
                folder = STATE / 'stickers' / '收到的表情包'
                save = lambda raw, fmt: save_original(str(folder), raw, fmt)
                # Animation stickers often are not in the local Emoticon cache
                # yet.  The parser only permits trusted *.tc.qq.com URLs and
                # verifies the MD5 after download, so use the same bounded
                # network fallback as quoted stickers instead of dropping the
                # message immediately.
                preview = load_preview(self.db.account_dir, msg.get('content'), allow_network=True,
                                       on_original=save if collect else None)
                if not recognize:
                    return
                kind = 'image'
                content = '收到微信表情，未能读取画面，请勿猜测。'
                if preview:
                    target = make_directory(DATA / 'media-cache' / sha256(preview[0]).hexdigest()) / '表情.png'
                    target.write_bytes(preview[0])
                    attachment = {'path': str(target), 'name': target.name}
                    content = '收到微信表情。'
        elif msg.get('type') != '文本':
            parsed = parse_quote_content(content, include_file=True)
            quote = parsed[:4] if parsed else None
            if smart and quote:
                quoted_id = groups.quote_sender(content)
            if parsed and parsed[4] is not None:
                kind = 'file'
                content = '（引用了文件）' + quote[2]
            else:
                content = quote_content_text(quote) if quote else ''
        if not content:
            return
        display = self.db.get_nickname(sender) or '微信联系人'
        if not pat_event and bridge.is_system_notice(chat, display, content):
            return
        addressed_text = quote[2] if quote else content
        names = self._pat_self_names(chat) if group and ('@' in addressed_text or '＠' in addressed_text) else []
        if smart:
            names = bridge.mention.build_names(names, groups.aliases(settings, rule),
                                               groups.mapping(settings.get('persona')).get('name'))
        mention = bool(group and not pat_event and bridge.mention_meta.group_addressed(
            self.db, chat, msg, addressed_text, self.self_identity_ids(), lambda: names))
        address_name = max((n for n in names if n and addressed_text[1:].casefold().startswith(n.casefold())),
                           default='', key=len)
        if (allowed and mention_required and (not kind or quote) and rule.get('recordGroup') is not True
                and not pat_event):
            from conversation import strip_address
            now = time.monotonic()
            with self.followup_lock:
                key = (chat, sender)
                self.followups = {k: expiry for k, expiry in self.followups.items() if expiry > now}
                if not mention and key not in self.followups:
                    return
                if mention and not quote and not strip_address(content, [address_name]):
                    self.followups[key] = now + option(settings, 'mentionWait', 15, 0, 60)
        if quote and kind == 'file' and allowed and (not mention_required or mention):
            try:
                attachment = self.quoted_file(chat, sender, parsed[4])
            except (OSError, RuntimeError, ValueError, sqlite3.Error):
                attachment = None
            if not attachment:
                content = '（未取得当前发送者引用的文件，请确认原件已下载）' + quote[2]
        if quote and quote[3] is not None and allowed and (not mention_required or mention):
            kind = 'image'
            try:
                attachment = self.quoted_image(chat, quote[3])
            except (OSError, RuntimeError, ValueError, sqlite3.Error):
                attachment = None
            content = quote_content_text(quote, None if attachment else '')
        if (quote and quote[3] is None and allowed and (not mention_required or mention)
                and '<emoji' in (quote[1] or '').lower()):
            preview = None
            try:
                preview = self.quoted_emoji(chat, quote[1])
            except (OSError, RuntimeError, ValueError, sqlite3.Error):
                preview = None
            if preview:
                kind = 'image'
                target = make_directory(DATA / 'media-cache' / sha256(preview[0]).hexdigest()) / '表情.png'
                target.write_bytes(preview[0])
                attachment = {'path': str(target), 'name': target.name}
                content = '（引用了%s发来的表情）%s' % (quote[0] or '对方', quote[2])
            else:
                content = '（引用了%s发来的表情，但这张表情的图片没有取到）%s' % (quote[0] or '对方', quote[2])
        image_followup = False
        if (allowed and not kind and not quote and not pat_event and msg.get('type') == '文本'
                and (not mention_required or mention) and hasattr(self, 'recent_images')):
            with self.followup_lock:
                previous = self.recent_images.lookup((self.db.wxid, chat, sender), content)
            if previous:
                try:
                    attachment = self.get_attachment(previous, 'image')
                except (OSError, RuntimeError, ValueError):
                    attachment = None
                kind, image_followup = 'image', True
        payload = {'account_id': self.db.wxid, 'chat_id': chat, 'sender_id': sender, 'senderName': display,
                   'text': content, 'at_me': bool(mention),
                   'message_kind': 'pat' if pat_event else 'text' if msg.get('type') == '文本' else 'other',
                   'attachment': attachment, 'attachment_only': bool(kind and not quote and not image_followup), 'attachment_kind': kind,
                   'address_name': address_name,
                   'route_probe': route_probe,
                   'chat_title': self.display_name(chat),
                   'created_at': msg.get('create_time'),
                   'msg_id': '%s:%s:%s' % (chat, msg.get('shard') or '', msg['local_id'])}
        if smart:
            own_ids = self.self_identity_ids()
            if quote:
                payload.update(reply_text=addressed_text, reply_to_bot=bool(quoted_id and quoted_id in own_ids),
                               addressed_elsewhere=bool(quoted_id and quoted_id not in own_ids))
            if '@' in addressed_text or '＠' in addressed_text:
                parsed_names = bridge.mention.analyze(addressed_text, names, payload['chat_title'])
                payload['mentioned_names'] = parsed_names['mentioned_names']
            payload['self_names'] = [name for name in names if name not in own_ids][:30]
        fa = getattr(self, 'folder_autosave', None)
        if fa is not None:
            try:
                if fa.handle_forward(msg, chat, sender, kind, quote, attachment, bool(allowed),
                                     mention_required, bool(mention), image_followup, route_probe,
                                     pat_event, payload, locals().get('parsed'), locals().get('previous')):
                    return
            except Exception as exc:
                bridge.log('folderImage hook failed: %s' % type(exc).__name__)
        if not allowed and (group or chat != sender or chat not in {
                ((settings.get('approvalContacts') or {}).get(self.db.wxid) or {}).get('id'),
                (settings.get('approvalContact') or {}).get('id')}):
            payload.update(text='未接入的微信消息', route_probe=True)
        with sqlite3.connect(self.pending) as db:
            db.execute('INSERT OR IGNORE INTO inbox VALUES(?,?,?)',
                       (payload['msg_id'], json.dumps(payload, ensure_ascii=False), int(time.time())))
        if kind == 'file' and allowed:
            print('WEBRIDGE: 微信文件已入队，' + ('已取得原件。' if attachment else '未取得原件。'), flush=True)
        self.retry_wake.set()

    def care_watch(self):
        pass

    def battery_watch(self):
        pass

    def contacts_sync_once(self):
        from contacts_sync import visible_sessions

        while True:
            try:
                selected = account_directory(settings_at(SETTINGS))
                items = visible_sessions(self.db, selected)
                if self.db.account == selected:
                    self.roster_groups = (selected, {item['wxid'] for item in items
                                                     if isinstance(item.get('wxid'), str) and item['wxid'].endswith('@chatroom')})
                    data = {'account': self.db.wxid, 'account_dir': selected, 'source': 'sessions', 'items': items}
                    base = self.bot_url.rsplit('/webhook', 1)[0]
                    bridge.LOCAL_HTTP.post(base + '/api/wechat/contacts/sync', json=data, timeout=15,
                                           headers={'x-bot-token': self.token, 'x-whale-bridge': '1'})
            except Exception as error:
                print('WEBRIDGE: 会话列表读取失败（' + type(error).__name__ + '）', flush=True)
            for _ in range(5):
                time.sleep(3)
                try:
                    self.sync_requested_roster()
                except Exception as error:
                    bridge.log_throttled('group-roster', '群名单暂时不可用：' + type(error).__name__, ttl=60)

    def sync_requested_roster(self):
        """Local contact metadata only. A roster is read on demand, never via UIA."""
        from runtime_kernel_api import KernelApi
        api = KernelApi(bridge.LOCAL_HTTP, self.bot_url.rsplit('/webhook', 1)[0], self.token)
        identity = {'account': self.db.wxid, 'account_dir': self.db.account}
        chat = api.post('/api/wechat/members/poll', json=identity, timeout=3).get('chat')
        if not chat or not chat.endswith('@chatroom'):
            return
        settings = settings_at(SETTINGS)
        roster_account, visible = getattr(self, 'roster_groups', ('', set()))
        if self.db.account != account_directory(settings) or (
                chat not in routes(settings, self.db.wxid) and not (roster_account == self.db.account and chat in visible)):
            return
        own = self.self_identity_ids()
        items = []
        for m in self.db.get_group_members(chat) or []:
            uid = m.get('username')
            if uid and uid not in own:
                items.append({'id': uid, 'name': m.get('remark') or m.get('nick_name') or uid})
        if self.db.account == identity['account_dir'] and self.db.wxid == identity['account']:
            api.post('/api/wechat/members/result', json=dict(identity, chat=chat, items=items[:2000]), timeout=5)

    def sticker_test_loop(self):
        pass

    def voice_test_loop(self):
        pass

    def sticker_config_now(self):
        settings = settings_at(SETTINGS)
        if not (sticker_enabled(settings, False) or sticker_enabled(settings, True)):
            return None
        return {'sticker': {'dir': str(STATE / 'stickers')}}

    def sticker_gate(self, generation, job_id=''):
        return bool(generation and self.sticker_config_now() and self.media_allowed(job_id or generation))

    def media_allowed(self, identifier):
        from runtime_kernel_api import KernelApiError
        for attempt in range(2):
            try:
                return self.delivery_api.post('/api/reminders/permission', json={'id': identifier}, timeout=3,
                                              require_ok=False).get('ok') is True
            except KernelApiError:
                if not attempt:
                    time.sleep(.2)
        print('WEBRIDGE: 内核两次未确认本次发送权限，本次未放行。', flush=True)
        return False

    def publish_moment(self, identifier, text):
        from moments_worker import publish_isolated

        with self.send_lock, bridge._SendStateScope(budget=110):
            if not self.account_send_allowed('朋友圈发表') or not self.ACCOUNT.get('verified'):
                return 'failed'
            hwnd = self.ACCOUNT.get('hwnd')

            def allowed():
                return (hwnd and self.ACCOUNT.get('hwnd') == hwnd and self.ACCOUNT.get('verified')
                        and self.wechat_window_alive() and self.media_allowed(identifier))

            with self.gui_lock:
                if not allowed() or self.foreground_is_fullscreen():
                    return 'failed'
                status, reason = publish_isolated(self, {'text': text, 'manual': True}, allowed, bridge.log)
                if reason and reason.isascii() and reason.replace('_', '').isalnum():
                    print('WEBRIDGE: 朋友圈回执 ' + status + ' / ' + reason, flush=True)
                return status

    def start_reminder_watch(self):
        from reminder_watch import ReminderRunner, _owned_reminder_send
        from runtime_kernel_api import KernelApi
        from send_attempt import SendResult, last_result
        from sticker_transport import confirm_delivery, db_identity, watermark

        api = self.delivery_api = KernelApi(bridge.LOCAL_HTTP, self.bot_url.rsplit('/webhook', 1)[0], self.token)

        def send_item(item, text):
            target = item['wxid']
            name = self.display_name(target)
            identifier = item['id']
            kind = item.get('delivery', 'reply')
            if kind == 'pat':
                return bool(self.media_allowed(identifier) and self.send_pat(name, target))
            if kind == 'voice' and self.media_allowed(identifier):
                outcome = {}
                if self.send_voice_reply(text, name, target, cancelled=lambda: not self.media_allowed(identifier), outcome=outcome):
                    return SendResult('uncertain', 'voice_may_have_sent', True)
            if kind == 'sticker':
                if not self.media_allowed(identifier):
                    return False
                result = self.send_sticker(text, name, target, generation=identifier, job_id=identifier)
                if result['status'] == 'unconfirmed':
                    return SendResult('uncertain', 'sticker_may_have_sent', True)
                return result['status'] == 'confirmed'
            if kind in ('file', 'moment'):
                if not self.media_allowed(identifier):
                    return False
                if kind == 'file':
                    from sender_mixin import _WrgGuiMutex
                    with _WrgGuiMutex(15000) as mutex:
                        if not mutex.handle:
                            return SendResult('not_sent', 'window_not_ready')
                        token = TEXT_WINDOW.set([])
                        try:
                            result = self.send_sticker(text, name, target, job_id=identifier,
                                                       attachment_root=str(STATE / 'outbox'), attachment_validate=fingerprint)
                        finally:
                            TEXT_WINDOW.reset(token)
                    status = result['status']
                    reason = result.get('reason', '')
                    if not reason and status == 'cancelled':
                        reason = 'file_policy_changed'
                    print('WEBRIDGE: 文件发送回执 ' + status + (' / ' + reason if reason else ''), flush=True)
                    if status == 'unconfirmed':
                        return SendResult('uncertain', reason if reason in ('file_paste_empty', 'file_paste_unverified')
                                          else 'file_unconfirmed', True)
                    if status != 'confirmed':
                        return SendResult('not_sent', reason or 'file_not_sent')
                    return True
                else:
                    status = self.publish_moment(identifier, text)
                if status == 'unconfirmed':
                    return SendResult('uncertain', 'wechat_action_unconfirmed', True)
                return status == 'confirmed'
            if not self.media_allowed(identifier):
                return False
            db = self.db
            baseline = None
            try:
                identity = db_identity(db)
                baseline = watermark(db, target)
            except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
                pass
            def submit():
                token = TEXT_WINDOW.set([])
                started = time.monotonic()
                try:
                    return _owned_reminder_send(self.send_text, (text, name, target), target, text)
                finally:
                    TEXT_WINDOW.reset(token)
                    bridge.log('[delivery] stage=text elapsed_ms=%d' % ((time.monotonic() - started) * 1000))
            for attempt in range(2):
                outcome = submit()
                if outcome is not False:
                    break
                result = last_result()
                if result is None or result.may_have_sent:
                    return SendResult('uncertain', 'receipt_unavailable', True)
                if result.reason in DISCOVERY and bridge.uia_boot and bridge.uia_boot.low_integrity():
                    return SendResult('not_sent', 'restricted_desktop')
                # Only missing controls or a window still restoring qualify.
                # The first attempt must have stopped before opening a chat or touching input.
                if (attempt or kind != 'reply' or result.status != 'not_sent' or result.reason not in DISCOVERY
                        or not bridge.WEBRIGE_NATIVE_UIA):
                    return result if result.reason in NOTES else False
                self.delivery_progress('refresh')
                time.sleep(0.35)
                if self.db is not db or not self.media_allowed(identifier) or not self.account_send_allowed('发送前复查'):
                    return SendResult('not_sent', 'uia_gate_changed')
                # The foreground was already restored and queried several times.
                # An empty tree cannot be fixed by activating the same window again.
                refreshed = self.recover_uia('重新读取微信控件')
                if not refreshed and result.reason == 'uia_tree_not_ready':
                    return result
            if isinstance(outcome, SendResult) and outcome.handled:
                self.delivery_progress('receipt')
                if baseline is None:
                    return SendResult('uncertain', 'receipt_unavailable', True)
            if baseline is not None and isinstance(outcome, SendResult) and outcome.may_have_sent:
                started = time.monotonic()
                with self.send_lock:
                    proof = confirm_delivery(db, target, baseline, identity,
                                             lambda: self.db is db and self.media_allowed(identifier),
                                             timeout=4.0, text=text)
                bridge.log('[delivery] stage=receipt elapsed_ms=%d result=%s' %
                           ((time.monotonic() - started) * 1000, proof['status']))
                if proof['status'] == 'confirmed':
                    return True
                return SendResult('uncertain', 'receipt_missing', True)
            return outcome

        def dispatch(item, text):
            context = DELIVERY_ID.set(item['id'])
            try:
                return send_item(item, text)
            except Exception as exc:
                bridge.log('[delivery] result unknown: ' + type(exc).__name__)
                return SendResult('uncertain', 'receipt_unavailable', True)
            finally:
                DELIVERY_ID.reset(context)

        def ack(item, ok, error, *, uncertain=False):
            return api.post('/api/reminders/ack', json={'id': item['id'], 'ok': ok, 'uncertain': uncertain, 'error': error})

        runner = ReminderRunner(fetch=lambda: api.get('/api/reminders/due'), send=dispatch, ack=ack,
                                log=bridge.log, idle_wait=1.0)

        def run_deliveries():
            from uiautomation import UIAutomationInitializerInThread

            with UIAutomationInitializerInThread():
                runner.run()

        threading.Thread(target=run_deliveries, daemon=True, name='webridge-delivery').start()
        return runner


if __name__ == '__main__':
    def watch_stop():
        flag = os.environ.get('WEBRIGE_STOP_FILE')
        if flag:
            while not Path(flag).exists():
                time.sleep(0.15)
            _thread.interrupt_main()

    threading.Thread(target=watch_stop, daemon=True).start()
    print('WEBRIDGE: 正在检测微信桌面客户端。', flush=True)
    try:
        raise SystemExit(WeBridge().start() or 0)
    except KeyboardInterrupt:
        pass

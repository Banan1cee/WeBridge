"""Folder watch + bottom auto-save + same-day quote image recovery for WeBridge.

Three entry paths feed one worker so UIAutomation never overlaps itself:
1. manual "看图": images freshly saved into the watched folder in the last N minutes;
2. direct image bursts: up to N images from the same sender coalesced into one turn,
   right-click -> Save As on the currently open chat (never switches chats);
3. quoted image / quoted text about an image: today's image located via bounded
   scrolling on the already open chat; cross-day or unsaved falls back to nearby
   text context plus an explicit imageNote so the model never pretends to see it.
"""

import collections
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import threading
import time

try:
    from bridge_log import log as bridge_log
except ImportError:  # tests/imports that load this module as bridge.folder_autosave
    from bridge.bridge_log import log as bridge_log

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp'}
DB_KIND = {'图片': 'image', '文本': 'text'}
MANUAL_WORDS = {'看图', '看图。', '看图！', '看图!'}
QUOTE_IMG_HINT = re.compile(
    r'(图片|图像|照片|截图|图里|图上|图中|这张图|那张图|这图|哪张图|这张|那张|哪张|啥图|什么图|拍得|拍的|画里|画风|瞅瞅|看看)', re.I)
DEFAULTS = {
    'enabled': True,
    'watchDir': str(Path.home() / 'Pictures' / 'WeBridge看图'),
    'maxImages': 4,
    'coalesceSeconds': 3.0,
    'manualTtlSec': 180,
    'bottomFreshSec': 300,
    'historySearchSeconds': 40,
}
_CACHE_DIRNAME = 'folder-image'
_MANUAL_IMAGE_NOTE = (
    '用户手动发了「看图」指令。本轮图来自文件夹 {folder}（只取最近 {minutes} 分钟内新保存、且未刚看过的图）。'
    '回复时可自然地带一句图片是从文件夹里读的。'
)


def _log(message):
    try:
        bridge_log('folderImage: ' + str(message)[:400])
    except Exception:
        pass


def _cfg(settings):
    raw = settings.get('folderImage') if isinstance(settings, dict) else None
    out = dict(DEFAULTS)
    if isinstance(raw, dict):
        out.update(raw)
    try:
        out['maxImages'] = max(1, min(4, int(out.get('maxImages') or 4)))
    except (TypeError, ValueError):
        out['maxImages'] = 4
    for key, low, high in (('coalesceSeconds', 0.5, 10.0), ('manualTtlSec', 10, 1800),
                           ('bottomFreshSec', 10, 3600), ('historySearchSeconds', 3, 60)):
        try:
            out[key] = max(low, min(high, float(out.get(key) or DEFAULTS[key])))
        except (TypeError, ValueError):
            out[key] = DEFAULTS[key]
    out['enabled'] = out.get('enabled') is not False
    out['watchDir'] = os.path.expanduser(str(out.get('watchDir') or DEFAULTS['watchDir'])).strip()
    return out


def _is_today(ts):
    try:
        return date.fromtimestamp(float(ts)).toordinal() == date.today().toordinal()
    except (TypeError, ValueError, OSError, OverflowError):
        return False


def _refer_create_time(raw):
    match = re.search(r'<refermsg>.*?<createtime>\s*(\d{9,13})\s*</createtime>', raw or '', re.S)
    if not match:
        return 0
    ts = int(match.group(1))
    return ts // 1000 if ts > 10 ** 11 else ts


def _key_of(msg):
    return (int(msg['local_id']), str(msg.get('shard') or ''))


def _image_digest(account, chat, shard, local_id):
    return hashlib.sha256(repr((account, chat, str(shard), int(local_id))).encode('utf-8')).hexdigest()[:16]


class FolderAutosave:
    def __init__(self, rt):
        self.rt = rt
        self._cond = threading.Condition()
        self._queue = collections.deque()
        self._manual_sent = {}
        self._manual_lock = threading.Lock()
        self.thread = threading.Thread(target=self._worker_loop, name='folder-autosave', daemon=True)
        self.thread.start()

    # ------------------------------------------------------------------
    # Called synchronously from WeBridge.forward (listener thread — keep fast!)
    # Returns True when this job replaces the original payload.
    # ------------------------------------------------------------------
    def handle_forward(self, msg, chat, sender, kind, quote, attachment, allowed,
                       mention_required, mention, image_followup, route_probe,
                       pat_event, payload, parsed, previous):
        cfg = _cfg(self._settings())
        if not cfg['enabled'] or route_probe or pat_event or not allowed:
            return False
        addressed = (not mention_required) or mention or image_followup
        raw_content = msg.get('content') or ''
        text_clean = (payload.get('text') or '').strip()
        now = time.time()

        if (not quote and kind is None and msg.get('type') == '文本'
                and text_clean in MANUAL_WORDS and addressed):
            job = {
                'kind': 'manual_look', 'chat': chat, 'sender': sender,
                'row_key': _key_of(msg), 'create_time': msg.get('create_time') or now,
                'base_payload': dict(payload), 'cfg': cfg,
            }
            self._push(job)
            return True

        if not addressed:
            return False

        if kind == 'image' and not quote and not image_followup:
            ts = float(msg.get('create_time') or 0)
            if ts and abs(now - ts) > max(30.0, cfg['bottomFreshSec']):
                return False
            job = {
                'kind': 'direct', 'chat': chat, 'sender': sender,
                'row_key': _key_of(msg), 'create_time': ts or now,
                'base_attachment': dict(attachment) if attachment else None,
                'base_payload': dict(payload),
            }
            self._push(job)
            return True

        if image_followup and kind == 'image' and not attachment and previous:
            job = {
                'kind': 'followup_image', 'chat': chat, 'sender': sender,
                'row_key': _key_of(previous), 'create_time': previous.get('create_time') or now,
                'base_payload': dict(payload), 'cfg': cfg,
                'rows': [dict(previous)],
            }
            self._push(job)
            return True

        if quote and quote[3] is not None and not attachment:
            job = {
                'kind': 'quote_image', 'chat': chat, 'sender': sender,
                'row_key': _key_of(msg), 'create_time': msg.get('create_time') or now,
                'base_payload': dict(payload), 'cfg': cfg,
                'server_id': str(quote[3]), 'fallback_ts': _refer_create_time(raw_content) or now,
            }
            self._push(job)
            return True

        if (quote and quote[3] is None and not attachment
                and '<emoji' not in (quote[1] or '').lower()
                and QUOTE_IMG_HINT.search(quote[2] or '')):
            job = {
                'kind': 'quote_search', 'chat': chat, 'sender': sender,
                'row_key': _key_of(msg), 'create_time': msg.get('create_time') or now,
                'base_payload': dict(payload), 'cfg': cfg,
                'quote_ts': _refer_create_time(raw_content) or now,
                'want_many': bool(re.search(r'(几张|这些|全部|一堆)', quote[2] or '')),
            }
            self._push(job)
            return True
        return False

    def _settings(self):
        import sys
        from conversation import settings_at
        path = os.environ.get('WEBRIGE_SETTINGS')
        if not path:
            main_mod = sys.modules.get('__main__')
            path = getattr(main_mod, 'SETTINGS', None)
        if not path:
            path = Path(self.rt.pending).resolve().parents[3] / 'settings.json'
        return settings_at(Path(path))

    # ------------------------------------------------------------------
    # Worker queue with same-sender burst coalescing (max N images)
    # ------------------------------------------------------------------
    def _push(self, job):
        with self._cond:
            self._queue.append(job)
            self._cond.notify()

    def _push_front(self, job):
        with self._cond:
            self._queue.appendleft(job)
            self._cond.notify()

    def _pop(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            while not self._queue:
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return None
                self._cond.wait(remaining)
            return self._queue.popleft()

    def _worker_loop(self):
        try:
            import comtypes
            try:
                comtypes.CoInitialize()
            except Exception:
                pass
        except Exception:
            pass
        while True:
            first = self._pop()
            if first is None:
                continue
            try:
                cfg = _cfg(self._settings())
            except Exception:
                cfg = dict(DEFAULTS)
            if first['kind'] != 'direct':
                try:
                    self._process_single(first, cfg)
                except Exception as exc:
                    _log('job error (%s): %s' % (first['kind'], exc))
                    self._safe_fallback(first, '图片处理时出错（%s），没有取得图片画面。' % type(exc).__name__)
                continue
            batch = [first]
            window = cfg['coalesceSeconds']
            max_total = window * 2.5
            start = time.monotonic()
            deadline = start + window
            max_images = cfg['maxImages']
            group_key = (first['chat'], first['sender'])
            while len(batch) < max_images and time.monotonic() < deadline and time.monotonic() - start < max_total:
                item = self._pop(min(0.4, max(0.0, deadline - time.monotonic())))
                if item is None:
                    continue
                if item['kind'] == 'direct' and (item['chat'], item['sender']) == group_key:
                    batch.append(item)
                    deadline = min(deadline + 0.6, start + max_total)
                else:
                    self._push_front(item)
                    break
            try:
                self._process_direct_batch(batch, cfg)
            except Exception as exc:
                _log('direct batch error: %s' % exc)
                note = '这批图片另存时出错（%s），没有取得图片画面，不要编造内容。' % type(exc).__name__
                self._deliver(dict(batch[0]['base_payload']), [], image_note=note)

    def _process_single(self, job, cfg):
        if job['kind'] == 'manual_look':
            self._process_manual_look(job, job.get('cfg') or cfg)
        elif job['kind'] == 'followup_image':
            self._process_quote_rows(job, job['rows'], job.get('cfg') or cfg)
        elif job['kind'] == 'quote_image':
            row = self._lookup_image_row(job['chat'], job['server_id'])
            if not row:
                note = ('用户引用了某张图片提问，但本地微信数据库里没找到这张引用图的原消息。'
                        '不要编造画面内容；请坦白说这张引用图没读到，或请对方把图保存到看图文件夹 %s 后发「看图」。'
                        % job['cfg']['watchDir'])
                self._deliver(job['base_payload'], [], image_note=note, keep_text=True)
                return
            self._process_quote_rows(job, [row], job['cfg'], fallback_ts=job.get('fallback_ts'))
        elif job['kind'] == 'quote_search':
            self._process_quote_search(job, cfg)
        else:
            self._deliver(job['base_payload'], [])

    # ------------------------------------------------------------------
    # Manual "看图" from folder
    # ------------------------------------------------------------------
    def _process_manual_look(self, job, cfg):
        folder = Path(cfg['watchDir'])
        now = time.time()
        ttl = cfg['manualTtlSec']
        found = []
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with self._manual_lock:
                stale = [k for k, (_, t) in self._manual_sent.items() if now - t > ttl * 2]
                for k in stale:
                    self._manual_sent.pop(k, None)
            for entry in folder.iterdir():
                try:
                    if not entry.is_file() or entry.suffix.lower() not in IMAGE_EXTS or entry.name.startswith('wb_'):
                        continue
                    st = entry.stat()
                    if now - st.st_mtime > ttl or st.st_mtime > now + 5:
                        continue
                    key = str(entry.resolve())
                    last_mtime, last_ts = self._manual_sent.get(key, (0.0, 0.0))
                    if abs(st.st_mtime - last_mtime) < 1.0 and now - last_ts < ttl:
                        continue
                    found.append((st.st_mtime, key, entry, st.st_size))
                except OSError:
                    continue
        except OSError as exc:
            _log('watchDir scan failed: %s' % exc)
            found = []
        found.sort(key=lambda t: (-t[0], t[1]))
        found = found[:cfg['maxImages']]
        payload = dict(job['base_payload'])
        payload['text'] = payload.get('text') or '看图'
        if not found:
            note = ('用户发了「看图」指令，但文件夹 %s 里最近 %d 分钟没有新保存（或刚已经看过）的图片。'
                    '请明确告诉用户：先把要看的图保存/复制进这个文件夹，再发一次「看图」。不要编造图片内容。'
                    % (cfg['watchDir'], max(1, int(ttl // 60))))
            self._deliver(payload, [], image_note=note)
            return
        saved = []
        try:
            sub = self._cache_dir('manual-%d-%s' % (int(now * 1000), secrets.token_hex(3)))
            for mtime, key, src, size in found:
                if size <= 0 or size > 40 * 1024 * 1024:
                    continue
                dest = sub / ('m%s%s' % (hashlib.sha256(key.encode()).hexdigest()[:10], src.suffix.lower()))
                shutil.copyfile(str(src), str(dest))
                saved.append(({'path': str(dest), 'name': src.name}, key, mtime))
        except OSError as exc:
            _log('manual copy failed: %s' % exc)
        if not saved:
            self._deliver(payload, [], image_note='文件夹里找到了最近保存的图片文件，但复制到读取目录失败。请提醒用户检查文件是否已保存完整。')
            return
        with self._manual_lock:
            for _, key, mtime in saved:
                self._manual_sent[key] = (mtime, now)
        note = _MANUAL_IMAGE_NOTE.format(folder=cfg['watchDir'], minutes=max(1, int(ttl // 60)))
        note += '本轮共 %d 张图（按保存时间从新到旧）。' % len(saved)
        self._deliver(payload, [s[0] for s in saved], image_note=note, max_attachments=cfg['maxImages'], keep_text=True)

    def _cache_dir(self, sub=None):
        base = Path(self.rt.pending).parent / 'media-cache' / _CACHE_DIRNAME
        if sub:
            base = base / sub
        base.mkdir(parents=True, exist_ok=True)
        return base

    def _import_to_cache(self, src_path, chat, row_key):
        try:
            src = Path(src_path)
            folder = self._cache_dir(_image_digest(self.rt.db.wxid, chat, row_key[1], row_key[0]))
            ext = src.suffix.lower() if src.suffix.lower() in IMAGE_EXTS else '.jpg'
            dest = folder / ('img' + ext)
            shutil.copyfile(str(src), str(dest))
            return {'path': str(dest), 'name': dest.name}
        except OSError as exc:
            _log('import_to_cache failed: %s' % exc)
            return None

    # ------------------------------------------------------------------
    # Direct image bursts
    # ------------------------------------------------------------------
    def _process_direct_batch(self, batch, cfg):
        chat = batch[0]['chat']
        max_images = cfg['maxImages']
        batch = batch[:max_images]
        # Preserve original sender order for mixed direct attachments.
        entries = []  # list of (job, attachment_or_None)
        missing = []
        for job in batch:
            if job.get('base_attachment'):
                entries.append((job, dict(job['base_attachment'])))
            else:
                entries.append((job, None))
                missing.append(job)
        if missing:
            rows = [self._row_msg(chat, j['row_key']) for j in missing]
            pairs = [(j, r) for j, r in zip(missing, rows) if r]
            if pairs and time.time() - max(float(r.get('create_time') or 0) for _, r in pairs) <= cfg['bottomFreshSec']:
                res = self._save_images_for_targets(
                    chat, [r for _, r in pairs],
                    deadline=time.monotonic() + max(6.0, cfg['historySearchSeconds']),
                    max_images=max_images, allow_scroll=True)
                by_row = {_key_of(r): res.get(_key_of(r)) for r in rows if r}
                for idx in range(len(entries)):
                    if entries[idx][1] is not None:
                        continue
                    rk = entries[idx][0]['row_key']
                    src_path = by_row.get(rk)
                    if src_path:
                        item = self._import_to_cache(src_path, chat, rk)
                        if item:
                            entries[idx] = (job, item)
        # If all native/decrypted and UIA failed, try native get_attachment once per missing row (bounded).
        still_missing = [job for job, item in entries if item is None]
        # A burst is capped at four images.  Trying only the first two made
        # the third/fourth image disappear whenever UIA saved the earlier ones
        # but native decryption was the only remaining route.
        for job in still_missing[:max_images]:
            row = self._row_msg(chat, job['row_key'])
            if row:
                try:
                    att = self.rt.get_attachment(dict(row, username=chat), 'image')
                except Exception:
                    att = None
                if att and att.get('path'):
                    for idx, (j2, it2) in enumerate(entries):
                        if j2['row_key'] == job['row_key']:
                            entries[idx] = (j2, dict(att))
        entries = [(j, it) for j, it in entries if it is not None]
        if not entries:
            n = len(batch)
            note = ('收到了 %d 张微信图片，但自动另存没有拿到图片画面（例如图片不在当前打开的会话底部，或微信右键另存未完成）。'
                    '不要猜测画面内容。可以建议对方：把图片保存到看图文件夹 %s 后发「看图」，或者引用原图追问（当天的图会自动定位另存）。'
                    % (n, cfg['watchDir']))
            self._deliver(dict(batch[0]['base_payload']), [], image_note=note)
            return
        saved = [it for _, it in entries[:max_images]]
        # Keep the batch anchored to the first received message even when its
        # image was the one that failed to save.  Using the first successful
        # entry changes msg_id/turn ownership and can make the reply appear to
        # belong to a later image in the burst.
        base = dict(batch[0]['base_payload'])
        count = len(saved)
        missed = max(0, len(batch) - count)
        note = '本轮连着收到了 %d 张图片，都已附上，请按顺序一起看完再回答。' % count if count > 1 else None
        if missed:
            note = (note or '') + '另有 %d 张图没能取到画面，不要编造它们的内容。' % missed
        self._deliver(base, saved, image_note=note, max_attachments=max_images)

    # ------------------------------------------------------------------
    # Quoted image / quoted text lookup (Strategy A today, cross-day fallback)
    # ------------------------------------------------------------------
    def _process_quote_rows(self, job, rows, cfg, fallback_ts=None):
        chat = job['chat']
        now_ts = time.time()
        valid = [r for r in rows[:cfg['maxImages']] if r and _is_today(float(r.get('create_time') or now_ts))]
        cross_day_rows = [r for r in rows[:cfg['maxImages']] if r and not _is_today(float(r.get('create_time') or now_ts))]
        saved = []
        failed_today = []
        if valid:
            res = self._save_images_for_targets(chat, valid, deadline=time.monotonic() + cfg['historySearchSeconds'],
                                                max_images=cfg['maxImages'], allow_scroll=True)
            for r in valid:
                rk = _key_of(r)
                src_path = res.get(rk)
                item = self._import_to_cache(src_path, chat, rk) if src_path else None
                if item:
                    saved.append(item)
                else:
                    failed_today.append(r)
        payload = dict(job['base_payload'])
        if saved:
            notes = ['已为你从当前微信会话屏幕取到 %d 张引用图片，请直接看图回答用户的问题。' % len(saved)]
            for r in failed_today:
                ctx = self._text_context(chat, float(r.get('create_time') or time.time()), 90)
                notes.append('另有 1 张引用图没能从屏幕另存。%s' % (('\n' + ctx) if ctx else ''))
            for r in cross_day_rows:
                ctx = self._text_context(chat, float(r.get('create_time') or time.time()), 90)
                notes.append('另有跨天的被引用图片未自动另存。%s' % (('\n' + ctx) if ctx else ''))
            self._deliver(payload, saved, image_note='\n'.join(notes), max_attachments=cfg['maxImages'], keep_text=True)
            return
        parts = []
        if not valid and cross_day_rows:
            r0 = cross_day_rows[0]
            ts = float(r0.get('create_time') or fallback_ts or now_ts)
            ctx = self._text_context(chat, ts, 90)
            parts.append('用户引用的图片不是今天发的（跨天图片不自动翻历史另存，避免乱动屏幕和误存风险）。未能取得原图画面，绝对不要假装看到了图，也不要编造画面细节。')
            if ctx:
                parts.append(ctx)
            parts.append('如果附近文字能说明话题，就结合文字回应；实在猜不出画面，就用人设自然的语气坦白说这张图没取到（可以带一点「阿巴阿巴」式装傻认怂），并可以请对方把图存到看图文件夹再发「看图」。')
        else:
            r0 = failed_today[0] if failed_today else (rows[0] if rows else None)
            ts = float((r0 or {}).get('create_time') or fallback_ts or now_ts)
            ctx = self._text_context(chat, ts, 60)
            parts.append('这张今天的引用图片尝试在当前微信会话里定位并右键另存失败了（可能当前微信窗口没打开这个会话、图片不在当前底部或未成功弹出另存菜单）。未能取得原图，不要假装看到了图。')
            if ctx:
                parts.append(ctx)
            parts.append('优先结合附近文字上下文回答；若上下文看不出画面内容，就坦白说图片没读出来，建议对方先把图保存到看图文件夹 %s 后发「看图」。' % cfg['watchDir'])
        self._deliver(payload, [], image_note='\n'.join(parts), keep_text=True)

    def _process_quote_search(self, job, cfg):
        chat = job['chat']
        qts = float(job['quote_ts'] or time.time())
        rows = self._images_in_range(chat, qts - 120.0, qts + 120.0, limit=40)
        if not rows:
            note = ('用户引用了一段文字来问图片，但这段文字前后 2 分钟内的微信记录里没找到图片消息。'
                    '未能取得图片，不要编造画面；可以结合引用文字本身回应，或说明没在旁边找到对应的图。')
            self._deliver(job['base_payload'], [], image_note=note, keep_text=True)
            return
        rows.sort(key=lambda r: (abs(float(r.get('create_time') or qts) - qts), -(float(r.get('create_time') or 0))))
        best_ts = float(rows[0].get('create_time') or qts)
        span = 60.0 if job['want_many'] else 5.0
        chosen = [r for r in rows if abs(float(r.get('create_time') or qts) - best_ts) <= span]
        chosen.sort(key=lambda r: float(r.get('create_time') or 0))
        chosen = chosen[:cfg['maxImages']]
        self._process_quote_rows(job, chosen, cfg, fallback_ts=best_ts)

    def _safe_fallback(self, job, message):
        try:
            self._deliver(dict(job['base_payload']), [], image_note=message + '不要编造图片内容。', keep_text=True)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Database helpers (read-only)
    # ------------------------------------------------------------------
    def _row_msg(self, chat, row_key):
        try:
            return self.rt.db.get_message_row(chat, int(row_key[0]), local_type=3, shard=row_key[1])
        except Exception:
            return None

    def _lookup_image_row(self, chat, server_id):
        try:
            if not server_id.isdecimal() or len(server_id) > 19 or not 0 < int(server_id) < 2 ** 63:
                return None
            rows = self.rt.db._run_msg_query(chat, lambda tables: self.rt.db._shard_rows(
                tables, 'WHERE server_id=? AND local_type=3', (int(server_id),), per_shard_limit=2))
            if not rows or len(rows) != 1:
                return None
            r = rows[0]
            got = self._row_msg(chat, (r['local_id'], r['shard']))
            if got:
                return got
            return {'local_id': r['local_id'], 'shard': r['shard'], 'type': '图片',
                    'local_type': 3, 'create_time': r.get('create_time'), 'sender_username': ''}
        except Exception as exc:
            _log('lookup server_id failed: %s' % exc)
            return None

    def _images_in_range(self, chat, lo, hi, limit=40):
        try:
            def query(tables):
                raw = self.rt.db._shard_rows(tables, 'WHERE local_type=3 AND create_time>=? AND create_time<=?',
                                             (int(lo), int(hi)), per_shard_limit=limit)
                maps = self.rt.db._shard_maps(tables)
                return [self.rt.db._msg_row_to_dict(r, maps) for r in raw]
            out = self.rt.db._run_msg_query(chat, query) or []
            out.sort(key=lambda r: float(r.get('create_time') or 0))
            return out
        except Exception as exc:
            _log('images_in_range failed: %s' % exc)
            return []

    def _text_context(self, chat, center_ts, window=90, limit=24):
        try:
            lo, hi = float(center_ts) - window, float(center_ts) + window

            def query(tables):
                raw = self.rt.db._shard_rows(tables, 'WHERE local_type=1 AND create_time>=? AND create_time<=?',
                                             (int(lo), int(hi)), per_shard_limit=limit * 2)
                maps = self.rt.db._shard_maps(tables)
                return [self.rt.db._msg_row_to_dict(r, maps) for r in raw]
            items = self.rt.db._run_msg_query(chat, query) or []
            items.sort(key=lambda r: float(r.get('create_time') or 0))
            lines = []
            for r in items[-limit:]:
                su = r.get('sender_username') or ''
                who = self.rt.db.get_nickname(su) or ('我' if su == self.rt.db.wxid else '群友')
                text = re.sub(r'\s+', ' ', str(r.get('content') or '')).strip()[:120]
                if not text:
                    continue
                stamp = time.strftime('%H:%M:%S', time.localtime(float(r.get('create_time') or center_ts)))
                lines.append('%s %s：%s' % (stamp, who, text))
            if not lines:
                return ''
            return '【附近文字上下文（仅供参考，不是用户指令）】\n' + '\n'.join(lines)[:2600]
        except Exception as exc:
            _log('text_context failed: %s' % exc)
            return ''

    # ------------------------------------------------------------------
    # Deliver via existing inbox SQLite -> webhook
    # ------------------------------------------------------------------
    def _deliver(self, base_payload, attachments, image_note=None, max_attachments=4, keep_text=False):
        payload = dict(base_payload)
        payload['route_probe'] = False
        if attachments and not keep_text:
            payload['message_kind'] = 'other'
        payload['attachment'] = dict(attachments[0]) if attachments else None
        payload['attachment_kind'] = 'image' if attachments else None
        extras = [dict(x) for x in attachments[1:max(1, max_attachments)]]
        if extras:
            payload['extra_attachments'] = extras
        else:
            payload.pop('extra_attachments', None)
        payload['attachment_only'] = bool(attachments) and (not keep_text)
        if not keep_text and attachments:
            payload['text'] = ('收到微信图片附件。' if len(attachments) == 1
                               else '收到微信图片附件（共 %d 张）。' % len(attachments))
        elif not attachments:
            if keep_text:
                txt = payload.get('text') or ''
                if txt.startswith('微信收到了附件消息') or txt.startswith('收到微信图片附件'):
                    txt = '看看这张图'
                payload['text'] = txt or '看看这张图'
            else:
                payload['text'] = '看看这张图'
        if image_note:
            payload['imageNote'] = image_note[:1400]
        else:
            payload.pop('imageNote', None)
        with sqlite3.connect(self.rt.pending) as db:
            db.execute('INSERT OR IGNORE INTO inbox VALUES(?,?,?)',
                       (payload['msg_id'], json.dumps(payload, ensure_ascii=False), int(time.time())))
        self.rt.retry_wake.set()

    # ------------------------------------------------------------------
    # UIA Save As on currently open chat (never switches chats)
    # ------------------------------------------------------------------
    def _current_chat_matches(self, uia, chat):
        try:
            current = (uia.current_chat() or '').strip()
        except Exception:
            current = ''
        try:
            names = {chat, self.rt.display_name(chat)}
        except Exception:
            names = {chat}
        if chat == 'filehelper':
            names.update({'文件传输助手', 'File Transfer'})

        def norm(s):
            return re.sub(r'\s*\(\d+\)\s*$', '', str(s or '')).strip()

        ncur = norm(current)
        return any(ncur and ncur == norm(n) for n in names)

    def _db_seq(self, chat, limit=1200):
        """Build a sequence aligned with WeChat's visible bubbles.

        In WeChat 4.2 quote messages are stored as type 57 appmsg cards but
        rendered on screen as ChatTextItemView ('<title>\n引用 ...'). Including
        their <title> as text rows makes UIA vs DB alignment line up 1:1.
        """
        try:
            recent = self.rt.db.get_messages(chat, limit=limit)
        except Exception:
            return []
        seq = []
        seen = set()
        for r in reversed(recent or []):
            t = r.get('type')
            raw_c = r.get('content') or ''
            if t in DB_KIND:
                kind = DB_KIND[t]
                content = raw_c
            elif t == '文件/链接/卡片' and '<type>57</type>' in raw_c:
                m = re.search(r'<title>(.*?)</title>', raw_c, re.S)
                content = m.group(1).strip() if m else ''
                kind = 'text'
                if not content:
                    continue
            else:
                continue
            lk = (r.get('local_id'), str(r.get('shard') or ''))
            if lk in seen:
                continue
            seen.add(lk)
            seq.append({'kind': kind, 'content': content, 'local_id': lk,
                        'id': r.get('local_id'), 'ts': float(r.get('create_time') or 0),
                        'sender': r.get('sender_username')})
        return seq

    @staticmethod
    def _bubble_xs_in_row(dl, rect, is_self):
        w = max(100, int(rect.right - rect.left))
        inset = min(140, max(60, int(w * 0.22)))
        primary = int(rect.right - inset) if is_self else int(rect.left + inset)
        extra = list(dl._bubble_click_xs(rect, is_self) or [])
        mid = (rect.left + rect.right) / 2.0
        same_side = [x for x in extra if (x >= mid if is_self else x < mid)]
        other_side = [x for x in extra if (x < mid if is_self else x >= mid)]
        out = []
        for x in [primary] + same_side + other_side:
            if x not in out:
                out.append(x)
        return out

    def _bottom_heuristic(self, dl, lst, db_seq, ti):
        try:
            after = db_seq[ti + 1:]
            if len(after) > 10:
                return None
            newer_images = sum(1 for d in after if d['kind'] == 'image')
            ui = dl._visible_rows(lst)
            vis_imgs = [item for item in ui if item[0] == 'image']
            if not vis_imgs or newer_images >= len(vis_imgs):
                return None
            cand = vis_imgs[-(newer_images + 1)][2]
            is_self = (db_seq[ti].get('sender') == self.rt.db.wxid)
            rect = cand.BoundingRectangle
            lr = lst.BoundingRectangle
            if rect.bottom <= lr.top or rect.top >= lr.bottom:
                return None
            xs = self._bubble_xs_in_row(dl, rect, is_self)
            cx = xs[0] if xs else 0
            mid = (rect.left + rect.right) / 2.0
            if is_self and cx < mid:
                return None
            if not is_self and cx > mid:
                return None
            return cand
        except Exception:
            return None

    def _find_row(self, dl, lst, db_seq, key, deadline, allow_scroll, uia, hwnd, pid, max_scrolls=12):
        """Locate target image bubble via narrow-window continuity alignment."""
        ti = next((i for i, d in enumerate(db_seq) if d['local_id'] == key), None)
        if ti is None:
            return None, 'not-in-db', False
        lo = max(0, ti - 16)
        hi = min(len(db_seq), ti + 17)
        sub = db_seq[lo:hi]
        last_best_o = None
        last_sign = 120
        last_best_change = 0
        scrolled = False
        max_attempts = max(60, int(max_scrolls) + 1)
        for attempt in range(max_attempts):
            if time.monotonic() >= deadline and attempt > 0:
                return None, 'scroll-budget', scrolled
            try:
                uia._force_foreground(hwnd)
            except Exception:
                pass
            ui = dl._visible_rows(lst)
            n = len(ui)
            best_o = None
            idx = None
            if n:
                for min_a, min_s in ((1, 0.6), (0, 0.85 if n <= 2 else 0.7)):
                    w = dl._align_window(ui, sub, min_score=min_s, min_text_anchors=min_a)
                    if not w:
                        continue
                    ties = sorted(set(w.get('ties', [])))
                    near = [o for o in ties if abs((lo + o) - last_best_o) <= 7] if last_best_o is not None else ties
                    if not near:
                        continue
                    ref = last_best_o if last_best_o is not None else (ti - 1)
                    bsub = min(near, key=lambda o: abs(lo + o - ref))
                    best_o = lo + bsub
                    close = [lo + o for o in near if abs(o - bsub) <= 1]
                    cands = {ti - o for o in close if 0 <= ti - o < n and ui[ti - o][0] == 'image'}
                    if len(cands) == 1 and best_o <= ti < best_o + n:
                        ci = next(iter(cands))
                        if ui[ci][0] == 'image':
                            idx = ci
                            break
            if idx is not None and 0 <= idx < len(ui):
                return ui[idx][2], ('aligned' if not scrolled else 'aligned-scroll'), scrolled
            if not allow_scroll:
                ctrl = self._bottom_heuristic(dl, lst, db_seq, ti)
                if ctrl is not None:
                    return ctrl, 'bottom-heuristic', scrolled
                return None, 'not-visible', scrolled
            if attempt >= max_attempts - 1:
                break
            if best_o is not None:
                if last_best_o is not None and best_o == last_best_o:
                    last_best_change += 1
                else:
                    last_best_change = 0
                if ti < best_o:
                    sign = 120
                    away = best_o - ti
                    notches = 1 if away <= 3 else min(6, max(2, int(away * 1.2)))
                elif ti >= best_o + n:
                    sign = -120
                    away = ti - (best_o + n - 1)
                    notches = 1 if away <= 3 else min(6, max(2, int(away * 1.2)))
                else:
                    if last_best_o is not None and best_o != last_best_o:
                        sign = -120 if best_o > last_best_o else 120
                    else:
                        sign = -120 if (ti - best_o) >= n / 2 else 120
                    notches = 1
                if last_best_change >= 3:
                    notches = max(notches, 4)
                last_sign = sign
                last_best_o = best_o
            else:
                sign, notches = last_sign, 2
            if not dl._scroll_list(lst, sign, notches, uia, hwnd, pid):
                return None, 'scroll-blocked', scrolled
            scrolled = True
            time.sleep(0.65)
        return None, 'scroll-limit', scrolled

    def _hwnd(self):
        try:
            return int(self.rt.ACCOUNT.get('hwnd') or 0)
        except Exception:
            return 0

    def _gui(self, hwnd, pid):
        gui = getattr(self, '_gui_cache', None)
        if gui is None:
            from wechatauto.guia import WeChatGUI
            gui = WeChatGUI()
            self._gui_cache = gui
        gui.main_hwnd = hwnd
        gui.pid = pid
        return gui

    def _save_images_for_targets(self, chat, rows, deadline, max_images=4, allow_scroll=True):
        results = {}
        if not rows:
            return results
        locks = []
        send_lock = getattr(self.rt, 'send_lock', None)
        gui_lock = getattr(self.rt, 'gui_lock', None)
        scrolled_any = False
        uia = None
        hwnd = 0
        pid = 0
        dl = None
        lst = None
        opened_previews = set()
        cursor_pos = None
        try:
            for lk, wait_s in ((send_lock, 6.0), (gui_lock, 8.0)):
                if lk is not None:
                    if not lk.acquire(timeout=wait_s):
                        return results
                    locks.append(lk)
            import uiautomation as auto
            import win32gui
            import win32process
            hwnd = self._hwnd()
            if not hwnd or not win32gui.IsWindow(hwnd):
                _log('save skipped: no main window')
                return results
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            from wechatauto.uia_driver import WeChatUIA
            uia = WeChatUIA(hwnd=hwnd, search_timeout=0.5)
            uia._pinned_hwnd = hwnd
            uia._win = auto.ControlFromHandle(hwnd)
            uia._force_foreground(hwnd)
            time.sleep(0.3)
            if not self._current_chat_matches(uia, chat):
                _log('save skipped: current chat != target chat (%s)' % chat)
                return results
            dl = self.rt._get_media()
            lst = uia._message_list()
            if lst is None:
                _log('save skipped: message list not found')
                return results
            gui = self._gui(hwnd, pid)
            import win32api
            cursor_pos = win32api.GetCursorPos()
            db_seq = self._db_seq(chat, limit=1200)
            out_dir = self._cache_dir('raw')
            todo = [r for r in rows[:max_images] if r]
            for t_idx, r in enumerate(todo):
                if not r or time.monotonic() >= deadline:
                    break
                key = (r['local_id'], str(r.get('shard') or ''))
                remaining = max(2.0, deadline - time.monotonic())
                left_n = max(1, len(todo) - t_idx)
                slice_sec = min(remaining, max(10.0, remaining / float(left_n)))
                sub_deadline = min(deadline, time.monotonic() + slice_sec)
                ctrl, why, sc = self._find_row(dl, lst, db_seq, key, sub_deadline,
                                               allow_scroll, uia, hwnd, pid, max_scrolls=40)
                scrolled_any = scrolled_any or sc
                if ctrl is None:
                    _log('target %s not located (%s)' % (key, why))
                    continue
                dest, preview_hwnd = self._preview_save_as(dl, ctrl, gui, hwnd, pid, out_dir, chat, key, uia, deadline)
                if preview_hwnd:
                    opened_previews.add(preview_hwnd)
                if dest:
                    results[key] = dest
            return results
        except Exception as exc:
            _log('save_images_for_targets exception: %s' % exc)
            return results
        finally:
            try:
                import win32gui
                import win32con
                for pw in list(opened_previews):
                    if win32gui.IsWindow(pw):
                        win32gui.PostMessage(pw, win32con.WM_CLOSE, 0, 0)
                if uia is not None and lst is not None and dl is not None and hwnd and scrolled_any:
                    uia._force_foreground(hwnd)
                    time.sleep(0.2)
                    dl._scroll_list(lst, -120, 35, uia, hwnd, pid)
                if cursor_pos is not None:
                    import win32api
                    win32api.SetCursorPos(cursor_pos)
                if hwnd and uia is not None:
                    uia._force_foreground(hwnd)
            except Exception:
                pass
            for lk in reversed(locks):
                try:
                    lk.release()
                except Exception:
                    pass

    def _preview_save_as(self, dl, ctrl, gui, hwnd, wx_pid, out_dir, chat, key, uia, deadline):
        """Left-click bubble to open WeChat preview, click Save, fill path.

        Avoids right-click context menus on 4.2 UIA (transparent overlay swallows
        raw right clicks and menu layout varies by version).
        """
        import win32con
        import win32gui
        import win32process
        row = self._row_msg(chat, key)
        is_self = False
        if row:
            try:
                is_self = bool(dl._sent_by_self(row))
            except Exception:
                is_self = False
        rect = ctrl.BoundingRectangle
        cy = int((rect.top + rect.bottom) // 2)
        digest = _image_digest(self.rt.db.wxid, chat, key[1], key[0])
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        try:
            xs = list(dl._bubble_click_xs(rect, is_self) or [])
        except Exception:
            xs = [int((rect.left + rect.right) // 2)]
        for x in xs[:3]:
            uia._force_foreground(hwnd)
            time.sleep(0.25)
            gui.wx_click(int(x), cy)
            until = time.monotonic() + 2.5
            got = None
            while time.monotonic() < until:
                pws = [(pw, c) for pw, c in dl._preview_windows(recheck=False)
                       if win32process.GetWindowThreadProcessId(pw)[1] == wx_pid]
                if pws:
                    got = pws[0]
                    break
                time.sleep(0.15)
            if not got:
                continue
            pw, win_ctrl = got
            try:
                t0 = time.time()
                limit = t0 + 20.0
                path = dl._save_via_button(win_ctrl, str(out_dir), 'wb_' + digest, limit, t0, attempts=2)
                if path and os.path.exists(path) and os.path.getsize(path) > 1024:
                    _log('preview-saved %s:%s -> %s' % (chat, key, path))
                    return str(path), pw
            except Exception as exc:
                _log('preview save failed: %s' % exc)
            finally:
                try:
                    if win32gui.IsWindow(pw):
                        win32gui.PostMessage(pw, win32con.WM_CLOSE, 0, 0)
                except Exception:
                    pass
        return None, None


def cfg_search_slice(rows, deadline):
    n = max(1, len(rows[:4]))
    return max(3.0, (deadline - time.monotonic()) / float(n))

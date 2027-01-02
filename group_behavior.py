"""WeBridge's group conversation policy, adapted from Whale Girl 4.6.3.1.

See src/core/{trigger,addressing,sessionState,replyQuota}. No model, transport
or tool permissions here. All decisions use the verified sender, never a nickname.
"""
import hashlib
import json
import math
import random
import re
import time
import affinity


DEFAULTS = dict(mode='named', chance=6, masterAlwaysReply=True, guardOwner=True,
                atReplies=True, quoteReplies=True, addressGuard=True, followups=True, names=True,
                cooldownSec=0, maxPerMinute=15, engagedMinutes=6, silentMinutes=10,
                maxBatchMs=5000, idleMinutes=60, idleCooldown=120, idleMax=2,
                idleStart='09:00', idleEnd='23:00', aliases='')
LIMITS = dict(chance=(0, 100), cooldownSec=(0, 3600), maxPerMinute=(5, 30),
              engagedMinutes=(1, 1440), silentMinutes=(1, 10080), settleMs=(0, 10000),
              maxBatchMs=(0, 60000), idleMinutes=(5, 1440), idleCooldown=(5, 1440), idleMax=(1, 20))
QUESTION = re.compile(r'[?？]|吗|呢|怎么|为什么|啥|多少|几点|谁|哪|是不是|能不能|要不要')
DIRECTED = re.compile(r'来(给|和)?(大家|群里|群友)?说|跟大家(说|聊)|开麦|说句话|出来说|你说两句')
STOP = re.compile(r'换个话题|不说这个|不聊这个|算了不聊|聊点别的|跳过这个话题|别聊了|没你事|跟你没关系|不关你事|没问你|别接话|不用接')
DISMISS = re.compile(r'^(?:麻烦|请)?(?:你|你先|先|给我|赶紧|快点|马上|请你|可以)?'
                     r'(?:滚(?:蛋|开|出去)?|走开|消失|退下|下去|闭嘴|安静|别说话|少说话|别接话|别插嘴|别吵|歇着|退场)'
                     r'(?:一会儿?|一下|了|吧|啦|啊|行吗|好吗|可以吗|点)*$')
SILENCE_MARK = re.compile(r'\(\(\s*silence(?:\s*[:：]\s*(\d{1,5}))?\s*\)\)', re.I)
TIME = re.compile(r'(?:[01]\d|2[0-3]):[0-5]\d')


def mapping(value):
    return value if isinstance(value, dict) else {}


def number(value, default, bounds):
    if type(value) not in (int, float) or (isinstance(value, float) and not math.isfinite(value)):
        return default
    return max(bounds[0], min(value, bounds[1]))


def smart(chat, rule):
    return chat.endswith('@chatroom') and mapping(rule).get('mode') == 'group'


def policy(settings, rule, sender, owner_id):
    """Materialize only this sender's preferences. Editing B must not cancel A."""
    local = mapping(rule.get('group'))
    base = mapping(settings.get('groupDefaults'))
    out = dict(DEFAULTS, settleMs=number(settings.get('replyDelayMs'), 1500, LIMITS['settleMs']))
    for source in (base, local):
        for key, old in out.items():
            if key not in source:
                continue
            value = source[key]
            if key in LIMITS:
                out[key] = number(value, old, LIMITS[key])
            elif isinstance(old, bool) and isinstance(value, bool):
                out[key] = value
            elif key == 'mode' and value in ('named', 'chance', 'all'):
                out[key] = value
            elif key == 'aliases' and isinstance(value, str):
                out[key] = value[:500]
            elif key in ('idleStart', 'idleEnd') and isinstance(value, str) and TIME.fullmatch(value):
                out[key] = value
    # Opening a topic is opt-in for each individual room, even with global defaults.
    out['idleEnabled'] = local.get('idleEnabled') is True
    member = mapping(mapping(local.get('members')).get(sender))
    out['master'] = bool(sender and (sender == owner_id or member.get('master') is True))
    out['member'] = member.get('mode') if member.get('mode') in ('chance', 'always', 'direct', 'mute') else ''
    if out['member'] == 'chance':
        out['chance'] = number(member.get('chance'), 0, LIMITS['chance'])
    return out


def fingerprint(p):
    return hashlib.sha256(json.dumps(p, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def aliases(settings, rule):
    p = policy(settings, rule, '', '')
    return [x.strip() for x in re.split(r'[,，、\n]', p['aliases']) if x.strip()][:40] if p['names'] else []


def quote_sender(xml):
    """Only call after the transport parsed a genuine quote. Never trust displayname."""
    from xml.etree import ElementTree
    try:
        root = ElementTree.fromstring(xml[:xml.rindex('</msg>') + 6])
    except (ValueError, ElementTree.ParseError):
        return ''
    refs = root.findall('appmsg/refermsg') + root.findall('refermsg')
    if root.tag != 'msg' or len(refs) != 1:
        return ''
    for tag in ('chatusr', 'fromusr'):
        value = refs[0].findtext(tag, '').strip()
        if value and not value.endswith('@chatroom') and len(value) <= 180:
            return value
    return ''


def speaker_names(p, settings, data):
    names = []
    if p['names']:
        names.append(mapping(settings.get('persona')).get('name'))
        names.extend(re.split(r'[,，、\n]', p['aliases']))
        if isinstance(data.get('self_names'), list):
            names.extend(data['self_names'][:30])
    return [x.strip() for x in names if isinstance(x, str) and 0 < len(x.strip()) <= 80]


def called_by_name(text, names):
    """A vocative, not a substring of a longer nickname, email or another @."""
    if '@' in text or '＠' in text:
        return False
    for name in names:
        alias = re.escape(name)
        if re.match(r'^\s*' + alias + r'(?=$|[\s，,：:！!~～…?？。\-—你我他她它今明昨在有是想要能会可帮给跟来去看听说问怎为干做吃喝睡别快先再这那真太好还就又请把让])', text, re.I):
            return True
        if len(name) >= 2 and re.search(r'[\s，,：:！!？?。]' + alias + r'(?=$|[\s，,：:！!？?。])', text, re.I):
            return True
    return False


def dismissal(text, names, direct):
    text = re.sub(r'[\s，。！、；？!?,.~～：:]', '', text)
    for prefix in sorted(set(names + ['机器人']), key=len, reverse=True):
        if text.startswith(prefix):
            return bool(DISMISS.fullmatch(text[len(prefix):]))
        for verb in ('让', '叫', '喊', '请', '把'):
            if text.startswith(verb + prefix):
                return bool(DISMISS.fullmatch(text[len(verb + prefix):]))
    if re.match(r'^(让|叫|喊|请|把)(她|它)', text):
        return bool(DISMISS.fullmatch(text[2:]))
    return direct and bool(DISMISS.fullmatch(text))


def engage(state, sender, now, p):
    if p['followups']:
        state['speaker'] = sender
        state['until'] = now + 60 * p['engagedMinutes']


def silence(state, now, minutes):
    state.update(until=0, speaker='', silent=max(state.get('silent', 0), now + 60 * minutes))


def decide(p, state, sender, text, *, now, at=False, quote=False, others=False, names=(),
           follow=False, roll=None):
    """Evaluate a fresh message once. Empty reason means listen without replying."""
    if p['member'] == 'mute':
        return ''
    master = p['master']
    direct = at or quote
    if direct and not ((at and p['atReplies']) or (quote and p['quoteReplies'])):
        return ''
    targets = {k: t for k, t in state.get('targets', {}).items() if t > now}
    if direct:
        targets.pop(sender, None)
    elif others:
        targets[sender] = now + 60
    if len(targets) > 1000:
        targets = dict(sorted(targets.items(), key=lambda pair: pair[1])[-1000:])
    state['targets'] = targets
    named = p['names'] and any(name in text for name in names if name)
    elsewhere = others or (sender in targets and not named and re.search('你|您', text))
    if not direct and elsewhere and (p['guardOwner'] if master else p['addressGuard']):
        return ''
    if p['member'] == 'direct' and not (direct or follow):
        return ''
    if dismissal(text, list(names), direct or master):
        silence(state, now, p['silentMinutes'])
        return 'dismiss' if master else ''
    if state.get('silent', 0) > now:
        if not (direct and master):
            return ''
        state['silent'] = 0
    if direct:
        engage(state, sender, now, p)
        return 'at' if at else 'quote'
    if follow:
        engage(state, sender, now, p)
        return 'after_at'
    if not text or re.fullmatch(r'[?？\s]+', text):
        return ''
    if p['names'] and called_by_name(text, names):
        engage(state, sender, now, p)
        return 'nickname'
    if STOP.search(text) and (sender == state.get('speaker') or master):
        state.update(until=0, speaker='')
        return ''
    if DIRECTED.search(text):
        engage(state, sender, now, p)
        return 'directed'
    if p['member'] == 'always':
        return 'member'
    if master and p['masterAlwaysReply'] and p['member'] != 'chance':
        return 'master'
    talking = p['addressGuard'] and (
        others or (re.search('他|她|楼上|楼下|那谁|某人|刚才那个', text) and '你' not in text))
    last = state.get('lastBot', 0)
    if p['followups'] and state.get('until', 0) > now:
        if not talking and state.get('speaker') == sender and (len(text) <= 30 or QUESTION.search(text)):
            engage(state, sender, now, p)
            return 'engaged'
        if (last and now - last < 90 and len(text) <= 60 and not talking
                and (named or not p['addressGuard'] and re.search('你|咱', text))):
            return 'engaged_group'
        # No random interjections while another member is having a conversation.
        if p['mode'] != 'all' or p['member'] == 'chance':
            return ''
    if (p['followups'] and last and now - last < 180 and len(text) <= 60 and not talking
            and ('你' in text or named)):
        return 'followup'
    if talking:
        return ''
    if p['member'] != 'chance' and p['mode'] == 'named':
        return ''
    if max(last, state.get('lastInterjection', 0)) + p['cooldownSec'] > now:
        return ''
    chance = 100 if p['mode'] == 'all' and p['member'] != 'chance' else p['chance']
    if chance and (chance == 100 or (roll or random.random)() < chance / 100):
        state['lastInterjection'] = now
        return 'interject'
    return ''


def within_window(p, now):
    current = time.strftime('%H:%M', time.localtime(now))
    start, end = p['idleStart'], p['idleEnd']
    return start <= current < end if start < end else current >= start or current < end


def idle_eligible(p, state, now):
    last = state.get('human', 0)
    return bool(p['idleEnabled'] and last and last > state.get('idleEpoch', 0)
                and state.get('silent', 0) <= now and state.get('until', 0) <= now
                and now - max(last, state.get('lastBot', 0)) >= 60 * p['idleMinutes']
                and now - state.get('idleAt', 0) >= 60 * p['idleCooldown']
                and within_window(p, now)
                and (state.get('idleDay') != time.strftime('%Y%m%d', time.localtime(now))
                     or state.get('idleCount', 0) < p['idleMax']))


def claim_idle(state, now):
    day = time.strftime('%Y%m%d', time.localtime(now))
    count = state.get('idleCount', 0) if state.get('idleDay') == day else 0
    state.update(idleDay=day, idleCount=count + 1, idleAt=now, idleEpoch=state['human'])



class GroupLedger:
    """Only IDs and clocks are persisted here. Store owns the lock and transaction."""

    def __init__(self, db):
        self.db = db
        affinity.ensure_table(db)
        db.executescript('''
            CREATE TABLE IF NOT EXISTS group_activity(
                account TEXT, chat TEXT, data TEXT NOT NULL, PRIMARY KEY(account, chat));
            CREATE INDEX IF NOT EXISTS group_replies ON turns(account,finished_at);
            CREATE INDEX IF NOT EXISTS group_pending ON turns(account,state,chat);
        ''')

    def read(self, account, chat):
        row = self.db.execute('SELECT data FROM group_activity WHERE account=? AND chat=?',
                              (account, chat)).fetchone()
        return json.loads(row[0]) if row else {}

    def save(self, account, chat, state):
        self.db.execute('INSERT OR REPLACE INTO group_activity VALUES(?,?,?)',
                        (account, chat, json.dumps(state, separators=(',', ':'))))

    def sent(self, account, chat):
        state = self.read(account, chat)
        if state:
            state['lastBot'] = time.time()
            self.save(account, chat, state)

    def full(self, account, chat, cap, now):
        # Count turns, not bubbles. Reserve queued/running work, including replies
        # still awaiting delivery, so a slow engine cannot build a flood of replies.
        recent = self.db.execute("""
            SELECT chat FROM turns WHERE account=? AND state IN ('queued','running')
            UNION ALL
            SELECT chat FROM turns WHERE account=? AND finished_at>? AND state IN ('completed','failed')
            UNION ALL
            SELECT t.chat FROM turns t WHERE t.account=? AND t.finished_at<=? AND t.state IN ('completed','failed')
            AND t.id IN (SELECT turn FROM deliveries WHERE account=? AND state IN ('sending','queued'))
        """, (account, account, now - 60, account, now - 60, account)).fetchall()
        return len(recent) >= 30 or sum(r[0] == chat for r in recent) >= cap


class GroupConversations:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.reset()

    def reset(self):
        self.questions = {}
        self.pending_roster = None
        self.visible_groups = set()
        self.next_idle = 0
        self.live_activity = {}

    def preferences(self, settings, rule, sender):
        return policy(settings, rule, sender, self.service.approval_contact(settings))

    def allow(self, settings, rule, account, chat, details):
        # The original result is authoritative: revalidate policy, never reroll.
        trigger = details.get('groupTrigger')
        if not smart(chat, rule):
            return not trigger and (not chat.endswith('@chatroom') or rule.get('mode', 'at') != 'at'
                                    or details.get('at_me') is True)
        sender = details.get('sender')
        if not trigger or not sender:
            return False
        p = self.preferences(settings, rule, sender)
        if p['member'] == 'mute' or details.get('groupPolicy') != fingerprint(p):
            return False
        with self.store.lock:
            state = self.store.groups.read(account, chat)
        if details.get('epoch', 0) != state.get('epoch', 0):
            return False
        now = time.time()
        if state.get('silent', 0) > now and trigger != 'dismiss' and not details.get('selfSilence'):
            return False
        if trigger == 'idle':
            return (p['idleEnabled'] and within_window(p, now)
                    and details.get('activity') == state.get('activity')
                    and details.get('activity') == self.live_activity.get((account, chat))
                    and now < details.get('validUntil', 0)
                    and state.get('silent', 0) <= now and not rule.get('sender'))
        return True

    def prepare(self, settings, rule, data, details, text, sender_name, account, chat, source, strip):
        """Return (text, deferred, delay, max_wait) or None. Called under turn_lock."""
        now = time.time()
        sender = details['sender']
        key = account, chat, sender
        p = self.preferences(settings, rule, sender)
        at = details['at_me']
        quote = data.get('reply_to_bot') is True
        names = speaker_names(p, settings, data)
        own_text = data.get('reply_text') if isinstance(data.get('reply_text'), str) else text
        own_text = own_text.strip()[:5000]
        if at:
            own_text = strip(own_text, [data.get('address_name'), *names])
            if 'reply_text' not in data:
                text = own_text
        others = bool(data.get('addressed_elsewhere') or data.get('mentioned_names')
                      or not at and not quote and re.search(r'(?:^|\s)[@＠]\S+', own_text))
        bare = at and not own_text and not quote and not details.get('attachment_kind')
        ledger = self.store.groups
        with self.store.lock, self.store.db:
            if self.store.db.execute('SELECT 1 FROM seen WHERE account=? AND chat=? AND source=?',
                                     (account, chat, source)).fetchone():
                return None
            state = ledger.read(account, chat)
            state.update(human=now, activity=source)
            if p['idleEnabled']:
                self.live_activity[account, chat] = source
            else:
                self.live_activity.pop((account, chat), None)
            self.questions = {k: v for k, v in self.questions.items() if v[0] > now}
            recent = self.questions.pop(key, None)
            follow = bool(recent and recent[1] == 'wait' and not others and not bare)
            if bare and recent and recent[1] == 'question':
                text = own_text = recent[2]
                bare = False
            prior = dict(state)
            reason = decide(p, state, sender, own_text, now=now, at=at, quote=quote,
                            names=names, others=others, follow=follow)
            # Affinity is deliberately evaluated only after the existing target
            # decision. Ordinary group chatter and private chats never touch it.
            if reason and reason not in ('dismiss', 'bare'):
                result = affinity.update(self.store.db, account, chat, sender, own_text, now)
                details['affinity'] = result['score']
                details['affinityMode'] = result['mode']
                details['affinityAddress'] = result['address']
                details['affinityEvent'] = result['event']
                details['affinityRefusalRate'] = result['refusal_rate']
                if result['refused']:
                    self.store.mark_decision(account, chat, source)
                    ledger.save(account, chat, state)
                    return None
                if result['score'] < 0:
                    details['affinityAnnoy'] = True
            if state.get('silent', 0) > prior.get('silent', 0):
                state['epoch'] = prior.get('epoch', 0) + 1
            if reason and ledger.full(account, chat, p['maxPerMinute'], now):
                if reason != 'dismiss':
                    state = prior
                reason = ''
            if not reason and state.get('silent', 0) <= now and not others and not at and not quote and (
                    p['member'] not in ('direct', 'mute') and not details.get('attachment_kind') and QUESTION.search(own_text)
                    and len(own_text) > 1 and not re.fullmatch(r'[?？\s]+', own_text)):
                self.questions[key] = (now + 180, 'question', own_text)
            if bare and reason:
                wait = number(settings.get('mentionWait'), 15, (0, 60))
                if wait:
                    self.questions[key] = (now + wait, 'wait', '')
                text = '（单独 @）'
                reason = 'bare'
            if len(self.questions) > 512:
                self.questions.pop(next(iter(self.questions)))
            ledger.save(account, chat, state)
            if not reason:
                if (details.get('attachment_kind') in ('image', 'file') and data.get('attachment_only')
                        and p['member'] != 'mute' and state.get('silent', 0) <= now):
                    return text, True, 0, 0
                if rule.get('recordGroup') is True and text and p['member'] != 'mute':
                    self.store.record_ambient(account, chat, source, sender_name, text, now)
                self.store.mark_decision(account, chat, source)
                return None
            details.update(groupTrigger=reason, groupPolicy=fingerprint(p), groupMaster=p['master'],
                           epoch=state.get('epoch', 0), quotedBot=quote)
            if isinstance(data.get('mentioned_names'), list):
                details['mentionedNames'] = [s[:48] for s in data['mentioned_names'][:6] if isinstance(s, str)]
            if reason in ('dismiss', 'bare'):
                details['mergeable'] = False
            maximum = p['maxBatchMs'] / 1000
            delay = min(p['settleMs'] / 1000, maximum)
            return text, False, delay, maximum

    def idle_tick(self, settings, now):
        if now < self.next_idle:
            return
        self.next_idle = now + 10
        service = self.service
        account = service.account
        if not service.ready or not service.accepts_bridge(settings) or not account:
            return
        if not service.last_heartbeat or time.monotonic() - service.last_heartbeat > 45:
            return
        for chat, rule in service.active(settings).items():
            if not smart(chat, rule) or rule.get('sender') or mapping(rule.get('group')).get('idleEnabled') is not True:
                continue
            p = self.preferences(settings, rule, '@idle')
            with self.store.lock, self.store.db:
                ledger = self.store.groups
                state = ledger.read(account, chat)
                if (self.live_activity.get((account, chat)) != state.get('activity') or not idle_eligible(p, state, now)
                        or ledger.full(account, chat, p['maxPerMinute'], now)):
                    continue
                if self.store.db.execute("SELECT 1 FROM turns WHERE account=? AND chat=? AND state IN ('queued','running') "
                                         "UNION ALL SELECT 1 FROM deliveries WHERE account=? AND chat=? "
                                         "AND state IN ('queued','sending') LIMIT 1", (account, chat, account, chat)).fetchone():
                    continue
                claim_idle(state, now)
                ledger.save(account, chat, state)
                details = dict(groupTrigger='idle', groupPolicy=fingerprint(p), sender='@idle', at_me=False,
                               chat_title=rule.get('name', ''), epoch=state.get('epoch', 0), activity=state['activity'],
                               validUntil=now + 120)
                identifier = self.store.add(account, chat, 'idle:' + state['activity'], '冷场开话题',
                                            '请自然地在群里开启一个轻松话题，只发一句。没有人刚刚提问，不要点名、催促或执行任务。',
                                            details, delay=0)
                if identifier:
                    return

    def mark_silence(self, row, details, minutes):
        with self.store.lock, self.store.db:
            ledger = self.store.groups
            state = ledger.read(row['account'], row['chat'])
            silence(state, time.time(), max(1, min(60, minutes)))
            state['epoch'] = state.get('epoch', 0) + 1
            details.update(selfSilence=True, epoch=state['epoch'])
            self.store.db.execute('UPDATE turns SET details=? WHERE id=?',
                                  (json.dumps(details, ensure_ascii=False), row['id']))
            ledger.save(row['account'], row['chat'], state)

    def context(self, settings, row, details):
        """Names and short style cues only. Never add ignored messages as instructions."""
        result = {'reason': details['groupTrigger'], 'quotedBot': bool(details.get('quotedBot'))}
        if 'affinity' in details:
            result.update(affinity=details['affinity'], affinityMode=details.get('affinityMode', 'normal'),
                          affinityAddress=details.get('affinityAddress', ''))
        if details.get('mentionedNames'):
            result['mentions'] = details['mentionedNames']
        if details.get('groupMaster'):
            result['relationship'] = '群内主人称呼，仅限聊天'
            result['addressAs'] = str(mapping(settings.get('persona')).get('ownerName') or '主人')[:24]
        if details.get('chat_title'):
            result['group'] = details['chat_title'][:80]
        limit = int(number(settings.get('groupHistory'), 12, (0, 30)))
        if not limit:
            return result
        account, chat = row['account'], row['chat']
        rule = self.service.active(settings).get(chat, {})
        with self.store.lock:
            prior = self.store.db.execute(
                "SELECT sender,text,created FROM turns WHERE account=? AND chat=? AND id<? "
                "AND state='completed' ORDER BY id DESC LIMIT ?", (account, chat, row['id'], limit)).fetchall()
            if rule.get('recordGroup') is True:
                prior += self.store.db.execute(
                    "SELECT sender,text,created FROM ambient WHERE account=? AND chat=? AND created<=? "
                    "AND created>=? ORDER BY created DESC LIMIT ?",
                    (account, chat, row['created'], int(time.time()) - 30 * 86400, limit)).fetchall()
        recent = sorted(prior, key=lambda item: item['created'], reverse=True)[:limit]
        if recent:
            result['members'] = list(dict.fromkeys(item['sender'][:32] for item in recent))[:16]
            result['avgLength'] = round(sum(len(item['text']) for item in recent) / len(recent))
            phrases = ('哈哈', '笑死', '好家伙', '确实', '离谱', '绷不住', '收到', '可以', '辛苦了', '好耶', '没事', '懂了')
            freq = {s: sum(s in item['text'] for item in recent) for s in phrases}
            result['expressions'] = [k for k in sorted(freq, key=freq.get, reverse=True) if freq[k] >= 2][:3]
        return result

    def can_preview_members(self, account, chat, settings):
        # Previewing a roster must never create an active route or enable replies.
        registered = any(isinstance(r, dict) and r.get('account') == account and r.get('id') == chat
                         for r in settings.get('routes', []))
        return registered or (account == self.service.account and chat in self.visible_groups
                              and self.service.ready and self.service.accepts_bridge(settings))

    def request_members(self, account, chat, settings):
        from wechat_accounts import account_directory, account_wxid
        if (not account or account != account_wxid(account_directory(settings))
                or not self.can_preview_members(account, chat, settings)):
            return
        # Show recent senders instantly. A fresh, complete roster is requested only
        # when the user opens this group's settings, never saved as a contact dump.
        items = {}
        with self.store.lock:
            rows = self.store.db.execute(
                'SELECT sender, details FROM turns WHERE account=? AND chat=? ORDER BY id DESC LIMIT 500',
                (account, chat)).fetchall()
        for row in rows:
            uid = json.loads(row['details']).get('sender')
            if uid and uid not in (account, '@idle', 'unknown') and uid not in items:
                items[uid] = dict(id=uid, name=row['sender'])
        live = self.service.account == account and self.service.accepts_bridge(settings) and self.service.ready
        self.pending_roster = (account, chat, time.monotonic() + 25) if live else None
        self.service.emit('group_members', account=account, chat=chat, items=list(items.values()),
                          source='waiting' if live else 'recent')

    def roster_route(self, path, data, settings):
        service = self.service
        if (not service.accepts_bridge(settings) or data.get('account') != service.account
                or data.get('account_dir') != service.bridge_binding[0]):
            return 403, {'ok': False}
        pending = self.pending_roster
        if not pending or pending[0] != service.account or time.monotonic() > pending[2]:
            return 200, {'ok': True}
        account, chat, _ = pending
        if not self.can_preview_members(account, chat, settings):
            self.pending_roster = None
            return 200, {'ok': True}
        if path.endswith('/poll'):
            return 200, {'ok': True, 'chat': chat}
        if data.get('chat') != chat or not isinstance(data.get('items'), list):
            return 409, {'ok': False}
        items = {}
        for row in data['items'][:2000]:
            uid = mapping(row).get('id')
            if (isinstance(uid, str) and uid.strip() and len(uid) <= 180 and not uid.endswith('@chatroom')
                    and uid not in (account, '@idle', 'unknown', 'filehelper')):
                items[uid] = dict(id=uid, name=str(row.get('name') or uid)[:80])
        self.pending_roster = None
        service.emit('group_members', account=account, chat=chat, items=list(items.values()), source='wechat')
        return 200, {'ok': True}

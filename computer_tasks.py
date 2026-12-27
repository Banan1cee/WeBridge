"""Explicit, one-shot handoff from a named group member to the bound owner.

No room or participant is upgraded to owner. Only the owner's real, fresh
private confirmation can create a task. The transient ticket never survives a
bridge restart and the model never sees its confirmation code.
"""
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import secrets
import time
import unicodedata

from group_behavior import mapping, smart


PREFIX = re.compile(r'^电脑任务\s*[:：]')
ANSWER = re.compile(r'^(确认任务|拒绝任务) +([0-9a-fA-F]{8})[。!！]?$')
APPROVAL_TTL = 120
ENGINES = {'deepseek':'DeepSeek Harness', 'codex':'Codex', 'doubao':'豆包', 'workbuddy':'WorkBuddy'}
SCOPE_FIELDS = ('engine', 'permission', 'workspace', 'codexWorkspace', 'doubaoWorkspace',
                'workbuddyWorkspace', 'harness', 'codexPath', 'model', 'modelChoice',
                'codexModelChoice', 'doubaoModelChoice', 'workbuddyModelChoice')


def plain(value):
    return isinstance(value, str) and all(unicodedata.category(x) not in ('Cc','Cf','Cs','Zl','Zp') for x in value)


def label(value, default):
    value = ''.join(x for x in str(value or '') if plain(x))[:48]
    return json.dumps(value or default, ensure_ascii=False)


def fresh(stamp, earliest):
    try:
        stamp = float(stamp)
        return math.isfinite(stamp) and earliest <= stamp <= time.time() + 5
    except (TypeError, ValueError, OverflowError):
        return False


def builtin(task):
    """Small, exact intents. No user-provided executable, pathname or arguments."""
    match = re.fullmatch(r'(?:请|帮我|请帮我)?(?:检查|查询|查看|看看)?(?:这台电脑|电脑|系统)?'
                         r'(?:当前|现在)?(?:有)?(?:多少个?进程|进程(?:数量|数目|总数))',task.rstrip('。？?'))
    if match:
        return 'process_count'
    match = re.fullmatch(r'(?:请|帮我|请帮我)?打开(?:系统)?(计算器|记事本)',task.rstrip('。！!'))
    return match[1] if match else None


def local_action(intent, read_only):
    if intent == 'process_count':
        import psutil
        return f'当前 WeBridge 可见 {len(psutil.pids())} 个进程。'
    if read_only:
        return '主人工作区当前设置为只读，未启动应用。'
    import ctypes
    import subprocess
    filename = {'计算器':'calc.exe', '记事本':'notepad.exe'}[intent]
    system = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemDirectoryW(system, len(system))
    if not 0 < length < len(system) or not Path(system.value).is_absolute():
        raise OSError('Windows system directory is unavailable')
    program = Path(system.value) / filename
    subprocess.Popen([str(program)], shell=False, cwd=system.value, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f'已向 Windows 提交打开{intent}的请求。'


@dataclass(frozen=True)
class Ticket:
    origin: dict
    task: str
    created: int
    deadline: float
    delivery: int


class ComputerTasks:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.pending = {}
        self.queued = {}
        self.limits = {}
        self.generation = 0

    def reset(self):
        with self.store.lock:
            for ticket in self.pending.values():
                self.store.cancel_approval(ticket.delivery)
            self.pending.clear()
            self.queued.clear()
            self.limits.clear()
            self.generation += 1

    def forget(self, account, chat):
        """Clearing either end of the handoff also revokes unconsumed tickets."""
        with self.store.lock:
            def related(t):
                return (t.origin['account']==account and
                        chat in (t.origin['group'],t.origin['approver']))
            for code,ticket in list(self.pending.items()):
                if related(ticket):
                    self.pending.pop(code)
                    self.store.cancel_approval(ticket.delivery)
            for turn,(_,ticket) in list(self.queued.items()):
                if related(ticket):
                    self.queued.pop(turn)

    def workspace(self, settings, engine):
        """Use the owner's current choice without changing the active engine/session."""
        state = self.service.settings_path.parent
        if engine in ('deepseek', 'codex'):
            from acp_client import resolve_workspace, WorkspaceError
            try:
                # Derive the same target as execution, without creating a folder on a group request.
                selected, _ = resolve_workspace(state, settings, engine, prepare=False)
            except WorkspaceError:
                return ''
        else:
            selected = settings.get(engine + 'Workspace') or str(state / 'desktop-app-tasks' / engine)
        if not selected or not plain(selected) or not Path(selected).is_absolute():
            return ''
        try:
            path = Path(selected)
            # Keep the existing DSH requirement for a live directory before requesting approval.
            if engine == 'deepseek' and not path.is_dir():
                return ''
            return str(path.resolve())
        except (ValueError, OSError, RuntimeError):
            return ''

    def scope(self, settings, chat, sender, local=False):
        service = self.service
        account, owner = service.account, service.approval_contact(settings)
        if not owner or not service.ready or not service.accepts_bridge(settings):
            return None
        routes = service.active(settings)
        rule, private = routes.get(chat), routes.get(owner)
        if (not private or not smart(chat, rule) or sender in ('', 'unknown', 'filehelper', account)
                or sender.endswith('@chatroom') or not plain(sender) or not plain(chat)
                or rule.get('sender') not in (None, '', sender) or private.get('sender') not in (None, '', owner)):
            return None
        cfg = mapping(rule.get('group'))
        who = mapping(mapping(cfg.get('members')).get(sender))
        grant = mapping(who.get('computerGrant'))
        if (not isinstance(grant.get('id'), str) or not grant['id']
                or grant.get('account') != account or grant.get('chat') != chat
                or grant.get('sender') != sender or grant.get('approver') != owner
                or who.get('mode') == 'mute' or (sender != owner and who.get('master') is not True)):
            return None
        if not service.groups.preferences(settings, rule, sender)['atReplies']:
            return None
        engine = settings.get('engine', 'deepseek')
        if not isinstance(engine,str) or engine not in ENGINES:
            return None
        state = self.store.groups.read(account, chat)
        if state.get('silent', 0) > time.time():
            return None
        workspace = '' if local else self.workspace(settings, engine)
        if not local and (not workspace or len(workspace)>500):
            return None
        fields = [settings.get(k) for k in SCOPE_FIELDS] + [grant['id'], state.get('epoch', 0), workspace]
        binding = hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        return dict(account=account, group=chat, actor=sender, approver=owner, engine=engine,
                    binding=binding, local=local)

    def current(self, settings, origin):
        with self.store.lock:
            return bool(isinstance(origin,dict) and isinstance(origin.get('group'),str)
                        and isinstance(origin.get('actor'),str)
                        and self.scope(settings, origin['group'], origin['actor'], origin.get('local')) == origin)

    def sweep(self, settings):
        with self.store.lock:
            now = time.monotonic()
            for code, ticket in list(self.pending.items()):
                if (now >= ticket.deadline or not self.current(settings, ticket.origin)
                        or self.store.delivery_status(ticket.delivery) in ('cancelled','failed','uncertain')):
                    self.pending.pop(code, None)
                    self.store.cancel_approval(ticket.delivery)
            for turn, job in list(self.queued.items()):
                if now >= job[0] or not self.current(settings, job[1].origin):
                    self.queued.pop(turn, None)
            self.limits = {k:v for k,v in self.limits.items() if v>now}

    def approval_allowed(self, settings, item):
        with self.store.lock:
            return any(t.delivery == item['id'] and item['chat'] == t.origin['approver']
                       and time.monotonic() < t.deadline and self.current(settings, t.origin)
                       for t in self.pending.values())

    def event(self, status, message):
        self.service.emit('log', stage='computer_request', status=status, message=message)

    def handle(self, settings, data, chat, sender, text, source, strip_address, blocked):
        """Returns true for reserved commands, including malformed or denied ones."""
        service = self.service
        account = service.account
        if (data.get('account_id')!=account or data.get('sender_id')!=sender or data.get('chat_id')!=chat
                or data.get('msg_id')!=source):
            return True
        group = chat.endswith('@chatroom')
        confirmation = ANSWER.fullmatch(text)
        if confirmation or re.match(r'^(确认任务|拒绝任务)(?:\s|[0-9a-fA-F]{8}|$)', text):
            if (not confirmation or group or sender != chat or chat != service.approval_contact(settings)
                    or not self.text_only(data) or data.get('at_me')):
                return True
            self.confirm(settings, data, source, sender, confirmation)
            return True
        if not group:
            return False
        command = strip_address(text, [data.get('address_name'),mapping(settings.get('persona')).get('name')])
        match = PREFIX.match(command)
        if not match:
            return False
        task = command[match.end():].strip()
        if (not self.text_only(data) or not text.startswith(('@','＠')) or data.get('at_me') is not True
                or data.get('addressed_elsewhere') or data.get('mentioned_names') or data.get('route_probe')
                or not task or len(task)>500 or not plain(task) or not plain(command)
                or data.get('text','').strip()!=text or blocked(task)
                or not fresh(data.get('created_at'),int(time.time())-90)):
            self.event('invalid','电脑任务只接受新发的 @ 单行文字，不能使用引用、附件或受限操作。')
            return True
        with self.store.lock:
            self.sweep(settings)
            local = builtin(task) is not None
            origin = self.scope(settings, chat, sender, local)
            if not origin:
                self.event('not_allowed','未接收电脑任务，请核对成员授权、主人私聊和引擎工作区。')
                return True
            if not self.store.mark_decision(account, chat, source):
                return True
            now = time.monotonic()
            if (len(self.pending)+len(self.queued)>=4 or (chat,sender) in self.limits
                    or any(t.origin['group']==chat and t.origin['actor']==sender for t in self.pending.values())):
                self.event('busy','已有电脑任务等待确认或申请过于频繁，本次未提交。')
                return True
            code = secrets.token_hex(4)
            while code in self.pending:
                code = secrets.token_hex(4)
            room = label(service.active(settings)[chat].get('name'),'群聊')
            who = label(data.get('senderName'),'群成员')
            engine = 'WeBridge 内置操作' if local else ENGINES[origin['engine']]
            policy = '只读' if settings.get('permission')=='read-only' else '允许工作区编辑'
            if local:
                policy = '只读统计' if builtin(task)=='process_count' else '只读，应用不会启动' if policy=='只读' else '启动指定应用'
            if not local and origin['engine'] in ('doubao','workbuddy'):
                policy = '只用问答模式' if settings.get('permission')=='read-only' else '按桌面客户端的实际授权执行'
            location = '' if local else '工作区 '+self.workspace(settings,origin['engine'])+'\n'
            body = (f'【WeBridge 群电脑任务申请】\n群聊 {room}（{chat}）\n申请人 {who}（{sender}）\n'
                    f'引擎 {engine} · {policy}\n{location}任务全文 {json.dumps(task, ensure_ascii=False)}\n'
                    '请核对整条任务，确认后将使用本机主人权限处理。结果只回本私聊。\n'
                    f'两分钟内单独回复「确认任务 {code}」或「拒绝任务 {code}」。')
            delivery = self.store.send_action(0,account,origin['approver'],body,'approval','group_request')
            self.pending[code] = Ticket(origin,task,int(time.time()),now+APPROVAL_TTL,delivery)
            self.limits[chat,sender] = now+20
        self.event('pending','有群电脑任务等待绑定主人在私聊中确认，申请两分钟后失效。')
        return True

    @staticmethod
    def text_only(data):
        return (data.get('message_kind')=='text' and not any(data.get(k) for k in
                ('attachment','attachment_kind','attachment_only','reply_to_bot','reply_text','quote','route_probe')))

    def confirm(self, settings, data, source, owner, match):
        code = match.group(2).lower()
        with self.store.lock:
            self.sweep(settings)
            ticket = self.pending.get(code)
            if not ticket or ticket.origin['approver']!=owner:
                return
            sent = self.store.db.execute("SELECT finished_at FROM deliveries WHERE id=? AND state='sent'",
                                         (ticket.delivery,)).fetchone()
            if not sent or not fresh(data.get('created_at'),max(ticket.created,int(sent[0]))):
                return
            account = ticket.origin['account']
            if match.group(1)=='拒绝任务':
                if self.store.mark_decision(account,owner,source):
                    del self.pending[code]
                    self.event('declined','绑定主人已拒绝群电脑任务。')
                return
            # The turn belongs to the private confirmation, not the group. Its
            # text is exactly the one displayed, not the rest of the conversation.
            details=dict(sender=owner,computerTask=ticket.origin,mergeable=False)
            turn=self.store.add(account,owner,source,'主人确认的群任务',ticket.task,details,delay=0)
            if not turn:
                return
            del self.pending[code]
            self.queued[turn]=(time.monotonic()+APPROVAL_TTL,ticket)
        self.service.wake.set()
        self.service.publish(owner)
        self.event('approved','群电脑任务已由主人逐次确认，本轮使用独立上下文。')

    def claim(self, settings, row, origin):
        with self.store.lock:
            job = self.queued.pop(row['id'],None)
            if not job or job[0]<=time.monotonic():
                return False
            ticket=job[1]
            return bool(origin == ticket.origin and row['text']==ticket.task
                        and row['account']==origin['account'] and row['chat']==origin['approver']
                        and self.current(settings,origin))

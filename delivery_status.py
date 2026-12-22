"""Delivery states shared by the local service and its foreground WeChat worker."""
import json
import time


# Only the worker can report a known pre-input failure. No timeout, ambiguous
# receipt, login change or unclassified exception qualifies for resubmission.
DISCOVERY = frozenset({'uia_tree_not_ready', 'uia_unavailable', 'uia_foreground_unavailable'})
MANUAL = DISCOVERY | {'wechat_draft_present', 'wechat_editor_unverified', 'uia_editor_focus_unavailable',
                      'uia_clipboard_unavailable', 'uia_editor_changed', 'uia_foreground_lost'}
RETRY_SECONDS = 600
PHASES = {'window': '核验微信窗口', 'refresh': '重新读取微信控件', 'target': '定位目标会话',
          'editor': '检查输入框', 'input': '粘贴并核对', 'receipt': '等待微信回执'}
STATES = {'queued': '待发送', 'sending': '发送中', 'sent': '微信已确认', 'failed': '发送失败',
          'uncertain': '发送结果待核对', 'cancelled': '已取消', 'retried': '已重新排队'}
KINDS = {'reply': '文字', 'file': '文件', 'voice': '语音', 'file_feedback': '文件状态提示',
         'engine_feedback': '引擎状态提示', 'sticker': '表情包'}
NOTES = {
    'restricted_desktop': '当前桥接的 Windows 权限低于普通桌面，无法可靠操作微信。请退出 WeBridge，从安装目录直接打开后重试。',
    'wechat_obscured': '微信账号已核验，但会话标题或输入框被遮挡，未执行发送。请让微信主窗口完整显示在前台。',
    'wechat_draft_present': '微信目标会话中已有草稿，已保留原文，本条未发出。请先处理草稿。',
    'wechat_editor_unverified': '已找到目标聊天，但未读到微信输入框的内容，无法确认微信输入框为空。本条未粘贴、未发送。',
    'file_policy_changed': '发送文件前会话权限或任务状态已改变，已取消。',
    'wechat_pointer_failed': '微信前台点击失败，请检查微信和 WeBridge 是否均以普通权限运行。',
    'file_composer_unavailable': '已核验微信账号，但未能确认目标会话或空输入框，文件未粘贴。',
    'window_not_ready': '回传文件失败，已绑定的微信窗口没有切到前台。',
    'uia_foreground_unavailable': '回复已生成，但绑定的微信窗口未进入前台，本次未发送。',
    'uia_unavailable': '回复已生成，但读不到绑定微信窗口的发送控件，本次未发送。请查看「诊断 → UIA 自检」。',
    'uia_clipboard_unavailable': '回复已生成，但 Windows 剪贴板未能写入正文，本次未粘贴。',
    'uia_editor_focus_unavailable': '已找到目标会话，但微信输入框没有取得键盘焦点，本次未粘贴。',
    'uia_editor_changed': '发送准备期间微信窗口、输入框或剪贴板状态发生变化，本次未粘贴。',
    'uia_gate_changed': '发送前核对发现账号、目标或权限变化，本次未发送。',
    'uia_target_unverified': '未能核对目标聊天，请确认微信中能找到该联系人或群聊。',
    'uia_foreground_lost': '需要前台的发送阶段微信没有保持前台，本次未发送。',
    'uia_tree_not_ready': '已核验微信账号，但窗口没有提供可用的聊天控件。本条未粘贴、未发送。收到新消息后会重新检查控件。',
    'file_paste_empty': '粘贴文件后微信输入框仍为空，未按发送。请核对会话并检查微信和 WeBridge 的运行权限。',
    'file_paste_unverified': '粘贴后无法核对微信会话或附件，未确认发送。请检查输入框和发出记录，不会自动重发。',
    'receipt_unavailable': '微信回执暂时不可用，请核对原会话和草稿，不会自动重发。',
    'receipt_missing': '未找到唯一对应的微信发出记录，请先核对原会话，不会自动重发。',
    'bridge_stopped': '发送期间桥接中断，请核对微信原会话和草稿，不会自动重发。',
    'deadline': '等待微信发送结果超时，请核对原会话和草稿，不会自动重发。',
    'earlier_reply': '前一段文字未确认，已停止后续发送。',
    'policy_changed': '账号、会话或权限已改变，已停止发送。',
}


def note(status, reason):
    if status == 'sent':
        return '微信已确认发出回复。'
    if status == 'uncertain' and reason not in ('file_paste_empty', 'file_paste_unverified',
                                                'receipt_missing', 'receipt_unavailable', 'bridge_stopped', 'deadline'):
        return '微信发送状态不确定，请核对原会话。不会自动重发。'
    return NOTES.get(reason, '回传微信失败，请检查窗口状态。')


def trace_add(raw, phase):
    stages = json.loads(raw)
    if len(stages) >= 12 or (stages and stages[-1][0] == phase):
        return raw
    stages.append([phase, time.time()])
    return json.dumps(stages, separators=(',', ':'))


def can_retry(row):
    return (row['purpose'] == 'reply' and row['capability'] != 'filehelper_check'
            and row['state'] == 'failed' and row['reason'] in MANUAL
            and time.time() - RETRY_SECONDS <= row['enqueued_at'] <= time.time()
            and not any(phase in ('input', 'receipt') for phase, _ in json.loads(row['trace'])))


def duration(seconds):
    return ('%.2f 秒' % max(0, seconds)) if seconds < 60 else '%d 分 %02d 秒' % divmod(seconds, 60)


def describe_turn(item, jobs):
    """Build a bounded history view. It never contains stored message bodies or raw exceptions."""
    lines = []
    start, finish, queued = item.pop('started_at'), item.pop('finished_at'), item.pop('queued_at')
    if start and queued:
        lines.append('等待处理 ' + duration(start - queued))
    if finish and start:
        lines.append('本轮处理 ' + duration(finish - start) + '（含工具等待）')
    for job in jobs:
        status, reason = job['state'], job['reason']
        name = KINDS[job['purpose']]
        stages = json.loads(job['trace'])
        points = [('queued', job['enqueued_at']), *stages]
        if job['finished_at']:
            points.append((status, job['finished_at']))
        parts = [PHASES.get(p, '排队') + ' ' + duration(b - a)
                 for (p, a), (_, b) in zip(points, points[1:]) if a and b]
        phase = PHASES.get(stages[-1][0]) if stages and status == 'sending' else None
        state = phase or STATES.get(status, status)
        lines.append(name + ' · ' + state + ('\n' + ' → '.join(parts) if parts else ''))
        if phase:
            item['progress'] = phase
        if status in ('failed', 'uncertain') or status == 'cancelled' and reason == 'policy_changed':
            why = note(status, reason)
            lines.append(why)
            item.setdefault('task_issue', why)
        if can_retry(job):
            item['retry_id'] = str(job['id'])
    if lines:
        item['task_detail'] = '\n'.join(lines)

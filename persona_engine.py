"""Run the original persona implementation against WeBridge conversation data."""

import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent


def compose(settings, state, row, owner, count, group_title='', group_context=None):
    config = settings.get('persona') or {}
    message = {'text': row['text'], 'senderName': row['sender'],
               'chatType': 'group' if row['chat'].endswith('@chatroom') else 'private',
               'isMaster': owner, 'chatTitle': group_title}
    if group_context and message['chatType'] == 'group':
        # This relationship affects speech only. Never set the private owner bit.
        message.update(groupMaster=bool(group_context.get('relationship')),
                       groupParticipants=group_context.get('members', []),
                       mentionedNames=group_context.get('mentions', []),
                       addressedToBot=group_context.get('reason') in ('at', 'quote', 'after_at', 'nickname'))
        if group_context.get('avgLength'):
            style = f"这个群最近每句约 {group_context['avgLength']} 个字。"
            if group_context.get('expressions'):
                style += '常用语有' + '、'.join(group_context['expressions']) + '。'
            message['groupStyleText'] = style
    payload = {'persona': config, 'state': str(state), 'message': message, 'count': count}
    program = ROOT / 'persona-runtime' / 'node.exe'
    if not program.is_file():
        raise FileNotFoundError('人设运行时缺失，请重新安装 WeBridge。')
    result = subprocess.run([str(program), str(ROOT / 'persona-runtime' / 'persona.cjs')],
                            input=json.dumps(payload, ensure_ascii=False), capture_output=True,
                            encoding='utf-8', check=True, timeout=10,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return json.loads(result.stdout)

"""Publish WeBridge's scoped actions to an engine through MCP stdio."""

import json
import os
import sys
from urllib.request import Request, urlopen


def definition(name, description, field, detail):
    return {'name': name, 'description': description,
            'inputSchema': {'type': 'object', 'properties': {field: {'type': 'string', 'description': detail}},
                            'required': [field], 'additionalProperties': False}}


TOOLS = [
    definition('library_search', '在当前聊天获准访问的资料库内搜索普通文档或图片。', 'keyword', '文件名关键词'),
    definition('library_send', '按明确的发送请求，将本轮搜索命中的资料发回当前聊天。', 'path', '本轮搜索结果中的相对路径'),
    {'name': 'pat', 'description': '按当前私聊联系人明确提出的请求，在当前微信私聊拍对方一下。',
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    {'name': 'computer_info', 'description': '读取 WeBridge 所在这台 Windows 电脑的实际 CPU 型号。只在用户询问 CPU 或处理器型号时调用。',
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    definition('ocr', '用本机 Windows OCR 识别本轮微信图片上的文字。', 'path', '本轮微信图片附件的路径'),
    definition('send_file', '按当前聊天的请求发送已选文件或成果，已要求回传时无需再确认。只发送最终文件，禁止发送测试文件。', 'path', '本轮输出文件或原附件的路径'),
    definition('publish_moment', '按已绑定本人账号的明确指令发表一条微信朋友圈文字。', 'text', '8 至 120 个字的朋友圈正文'),
    {'name': 'document', 'description': '读取或编辑本轮 DOCX、PDF、PPTX，扫描 PDF 自动 OCR。ZIP/APK 可用 read 只读查看文件清单和包内小文本资源（AndroidManifest.xml 等二进制文件只列名称）。用 export_pdf 或 export_docx 从 MD、TXT、DOCX 或 text 正文生成真正的文档。用 send_file 回传返回的路径。',
     'inputSchema': {'type': 'object', 'properties': {
         'path': {'type': 'string', 'description': '当前微信附件的文件路径'},
         'operation': {'type': 'string', 'enum': ['read', 'replace_text', 'keep_pages', 'fill_fields', 'export_pdf', 'export_docx']},
         'text': {'type': 'string', 'description': '导出时可直接传入新正文，path 填成果名称。最多 50000 字。'},
         'pages': {'type': 'array', 'items': {'type': 'integer'}, 'description': '从 1 开始的页码，扫描页每次最多 5 页。DOCX 按每 4000 字一段，每次最多 2 段。'},
         'find': {'type': 'string', 'description': 'DOCX 或 PPTX 段内唯一原文'},
         'replace': {'type': 'string', 'description': '替换值，可为空字符串'},
         'edits': {'type': 'array', 'description': 'DOCX 批量修改，按顺序替换段内唯一原文，最多 24 处。',
                   'items': {'type': 'object', 'properties': {'find': {'type': 'string'}, 'replace': {'type': 'string'}},
                             'required': ['find', 'replace'], 'additionalProperties': False}},
         'fields': {'type': 'object', 'additionalProperties': {'type': 'string'}, 'description': 'PDF 表单的字段名和值'},
     }, 'required': ['path', 'operation'], 'additionalProperties': False}},
]
ATTACHMENT_TOOLS = frozenset({'ocr', 'document', 'send_file'})
LIBRARY_TOOLS = frozenset({'library_search', 'library_send'})


def features(scope):
    parts = set(scope.split('+')) if isinstance(scope, str) else set()
    return parts if parts <= {'attachments', 'library', 'research'} else set()


def scope_tools(scope):
    if scope == 'owner':
        return {item['name'] for item in TOOLS}
    enabled = features(scope)
    return ((ATTACHMENT_TOOLS if 'attachments' in enabled else frozenset()) |
            (LIBRARY_TOOLS if 'library' in enabled else frozenset()))


def handle(method, params, environment=None):
    if method == 'initialize':
        return {'protocolVersion': '2024-11-05', 'serverInfo': {'name': 'webrige-wechat', 'version': '1.2.0'},
                'capabilities': {'tools': {}}}
    if method == 'ping':
        return {}
    if method == 'tools/list':
        environment = os.environ if environment is None else environment
        allowed = scope_tools(environment.get('WEBRIGE_TOOL_SCOPE', 'owner'))
        return {'tools': [tool for tool in TOOLS if tool['name'] in allowed]}
    if method != 'tools/call':
        raise KeyError(method)
    environment = os.environ if environment is None else environment
    request = Request(environment['WEBRIGE_TOOL_URL'],
                      data=json.dumps(params, ensure_ascii=False).encode('utf-8'),
                      headers={'Content-Type': 'application/json', 'x-whale-bridge': '1',
                               'x-bot-token': environment['WEBRIGE_TOOL_TOKEN']})
    try:
        with urlopen(request, timeout=125) as stream:
            reply = json.load(stream)
    except (OSError, ValueError):
        reply = {'message': '桥接工具响应中断，请核对微信发送记录。', 'ok': False}
    return {'content': [{'type': 'text', 'text': reply['message']}], 'isError': not reply.get('ok')}


if __name__ == '__main__':
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    for line in sys.stdin:
        try:
            frame = json.loads(line)
            if not isinstance(frame, dict) or 'id' not in frame:
                continue
            response = {'jsonrpc': '2.0', 'id': frame['id']}
            try:
                response['result'] = handle(frame.get('method'), frame.get('params') or {})
            except KeyError:
                response['error'] = {'code': -32601, 'message': 'Method not found'}
            print(json.dumps(response, ensure_ascii=False), flush=True)
        except ValueError:
            continue

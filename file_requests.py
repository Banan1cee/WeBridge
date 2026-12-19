"""Resolve a short file request within a verified owner's current workspace."""
from dataclasses import dataclass
from pathlib import Path
import re
import os
import time
import unicodedata
from attachments import authorized_folder, library_entry, SHARED_TYPES

SEND = re.compile(r'发(?:送给我|送|回来|回|给我|来|我|一下|一份|一遍|个|过来|下|份|到这里)|回传|传(?:给我|我|过来|一下)|给我(?:一份|个|那份|这份)|发(?=附件|文件)|\b(?:send|return)\b', re.I)
STOP = re.compile(r'不要|别发|别给|不用|不发|不能发|没让|先别|别传|别再|不需要|取消|算了|停止|为什么|怎么发|如何发|发不了|没发|发不出|(?:do not|don.t|cancel)\b', re.I)
FORMAT = re.compile(r'(?:转换?[为成]?|改成|做成|导出(?:为|成)?|另存为|换成|试试|改用|换个)\s*(?:一个|一份)?\s*(pdf|word|docx)(?![a-z])', re.I)
EDIT = re.compile(r'精简|翻译|润色|总结|提取|修改|删|加上|重写|分析|整理|摘要|压缩|合并|编辑|写一|生成|替换|做一|帮我写|缩写|改一下|截取|打包|优化|改稿|改好|改完|处理后')
EXT = re.compile(r'(?<![a-z])(pdf|word|docx|pptx|xlsx|txt|md|csv|png|jpg|jpeg|webp)(?![a-z])', re.I)
REFER = re.compile(r'这(?:个|一?份|张)|刚才|上(?:一)?份|那个|这份|那份|原件|原文件|它|再发一遍')
SELECT = re.compile(r'^[那就要选发给我第\s]*([1-9一二三四五六七八九])(?:个|份|项|号)?[。！! ]*$')
SAFE_TYPES = SHARED_TYPES - {'.gif'}


def normal(text):
    return re.sub(r'[\W_]+', '', unicodedata.normalize('NFKC', text).casefold())


def file_terms(text):
    text = re.sub(r'^(?:那就|那你|就要|就|请|能不能|麻烦|帮我|你|把|将|我要|找一下|找找|搜一下|给我|这个|那个|那份|这份|一份|一下|[，,\s])+', '', text)
    text = re.sub(r'(吗|吧|啊|呢|谢谢|给我|一下|过来|一份|[，,。？?！!\s])+$', '', text)
    return normal(text.replace('文件', '').replace('文档', '').replace('的', ''))


def reference_only(text):
    rest = FORMAT.sub('', SEND.sub('', text))
    rest = REFER.sub('', rest)
    return not file_terms(re.sub(r'然后|再|给我|附件|文件|文档|一下|一遍|一份|一张|原样|重新', '', rest))


def matches(root, text):
    """Bounded name search. Never follow links or inspect internal task directories."""
    try:
        root = authorized_folder(root)
    except (ValueError, OSError):
        return []
    raw = SEND.sub('', text)
    types = {'.' + x.casefold().replace('word', 'docx') for x in EXT.findall(raw)}
    term = file_terms(EXT.sub('', raw))
    words = [key for word in re.split(r'[\s_，、]+', EXT.sub('', raw)) if (key := file_terms(word))]
    if len(term) < 2 or term in {'随便', '随便一个', '刚才', '之前', '原件', '所有', '全部', '任意'}:
        return []
    exact, partial = [], []
    seen = 0
    def fail(error):
        raise error

    for folder, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        base = Path(folder)
        dirs[:] = [name for name in dirs if not name.startswith('.')
                   and name.casefold() not in {'node_modules', 'vendor', 'state', 'outbox', 'appdata', 'windows'}
                   and not (base / name).is_symlink()
                   and not getattr((base / name).lstat(), 'st_file_attributes', 0) & 0x406] if base == root else []
        if len(dirs) > 250:
            return []
        for name in files:
            seen += 1
            if seen > 10000:
                return []
            item = base / name
            if item.suffix.lower() not in (types or SAFE_TYPES) or name.startswith(('~', '.')):
                continue
            stem = normal(item.stem)
            if (term not in stem and name.casefold() not in text.casefold()
                    and not (len(words) >= 2 and all(word in stem for word in words))):
                continue
            relative = item.relative_to(root).as_posix()
            try:
                library_entry(root, relative)
                if getattr(item.lstat(), 'st_file_attributes', 0) & 0x6:
                    continue
            except (OSError, ValueError):
                continue
            target = exact if stem == term or name.casefold() in text.casefold() else partial
            target.append(relative)
    return sorted(exact or partial, key=str.casefold)[:9]


@dataclass
class Request:
    send: bool = False
    source: Path = None
    root: Path = None
    export: str = ''
    question: str = ''
    choices: tuple = ()
    direct: bool = False


class FileMemory:
    """One conversation, a short-lived selection, and a copy of the last confirmed file."""
    def __init__(self):
        self.key = self.pending = self.last = None

    def plan(self, key, root, text, attached, now=None):
        now = time.monotonic() if now is None else now
        if self.key != key:
            self.pending = self.last = None
            self.key = key
        pending, self.pending = self.pending, None
        if attached or (self.last and now >= self.last[0]):
            self.last = None
        if STOP.search(text) or re.search('朋友圈|转发给|发送给(?!我)|发给(?!我)|群里|发到(?!这里)', text):
            self.last = None
            return Request()
        if len(text) > 160 or '\n' in text:
            return Request(send=bool(SEND.search(text)))
        fmt = FORMAT.search(text)
        intent = bool(SEND.search(text))
        choices = ()
        keyword_hits = []
        if pending and now < pending[0]:
            choices = pending[1]
            if not choices and not intent and 2 <= len(text) <= 48 and not EDIT.search(text):
                try:
                    keyword_hits = matches(root, FORMAT.sub('', text))
                except OSError:
                    return Request(question='工作区暂时不可用。')
            if not intent and (SELECT.fullmatch(text) or fmt or re.search(r'^那就|^就要|^我选|^就这个|\.[a-z0-9]{2,5}[」”"。 ]*$', text, re.I)
                               or keyword_hits
                               or any(normal(text) == normal(Path(n).stem) for n in choices)):
                intent = True
        if not intent and fmt and self.last and now < self.last[0] and re.match(r'^(那|你|再|就|要不|换|试)', text):
            intent = True
        if not intent:
            return Request()
        request = Request(send=True)
        if fmt:
            request.export = 'pdf' if fmt[1].lower() == 'pdf' else 'docx'
        if attached:
            return request
        if self.last and not pending and (REFER.search(text) or fmt) and reference_only(text):
            _, delivered, original = self.last
            request.source = original if fmt or re.search('原件|原文件', text) else delivered
            request.root = request.source.parent
            request.direct = not EDIT.search(text)
            return request
        selected = SELECT.fullmatch(FORMAT.sub('', text).strip())
        if selected and choices:
            index = '一二三四五六七八九'.find(selected[1]) if not selected[1].isdigit() else int(selected[1])-1
            hits = [choices[index]] if 0 <= index < len(choices) else []
        elif choices and not SEND.search(text):
            term = file_terms(FORMAT.sub('', text))
            hits = [n for n in choices if term and term in normal(n)]
        elif EDIT.search(text) and not fmt:
            hits = []
        else:
            try:
                hits = keyword_hits or matches(root, FORMAT.sub('', text))
            except OSError:
                hits = []
        if len(hits) > 1:
            self.last = None
            request.choices = tuple(hits)
            request.question = '找到多份，请回复编号或文件名。\n' + '\n'.join(f'{i}. {name}' for i, name in enumerate(hits, 1))
        elif hits:
            try:
                request.source, request.root = library_entry(root, hits[0]), root
            except (OSError, ValueError):
                return Request(question='这份文件已变更或不可用，请重新选择。')
            request.direct = not EDIT.search(text)
        elif not EDIT.search(text) and re.search(r'随便.*文件|任意.*文件|随便.*文档', text):
            self.last = None
            request.question = '要哪份文件？给我名字里的几个字就行。'
        elif choices:
            request.question = '没匹配到，请用刚才列表里的编号选择。'
            request.choices = choices
        return request

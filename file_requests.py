"""Resolve a short file request within a verified owner's current workspace."""
from dataclasses import dataclass
from pathlib import Path
import re
import os
import time
import unicodedata
from attachments import authorized_folder, library_entry, SHARED_TYPES

SEND = re.compile(r'发(?:送给我|送|回来|回|给我|来|我|一下|一份|一遍|个|过来|出来|下|份|到这里)|回传|传(?:给我|我|过来|一下)|给我(?:一份|个|那份|这份)|发(?=附件|文件)|\b(?:send|return)\b', re.I)
STOP = re.compile(r'不要|别发|别给|不用|不发|不能发|没让|先别|别传|别再|不需要|取消|算了|停止|为什么|怎么发|如何发|发不了|没发|发不出|(?:do not|don.t|cancel)\b', re.I)
FORMAT = re.compile(r'(?:转换?[为成]?|改成|做成|导出(?:为|成)?|另存为|换成|试试|改用|换个)\s*(?:一个|一份)?\s*(pdf|word|docx)(?![a-z])', re.I)
CONVERSION_PHRASE = re.compile(r'(?:然后|再)?\s*' + FORMAT.pattern + r'\s*(?:然后|后再|后|再)?', re.I)
PHOTO_EDIT = re.compile(r'改成|改为|变成|做成|换成|换脸|换背景|美化|修图|修一下|抠图|重绘|画成|转绘|[Pp]成|[Pp]图|[Pp]一下')
EDIT = re.compile(r'精简|翻译|润色|总结|提取|修改|删|加上|重写|分析|整理|摘要|压缩|合并|编辑|写一|生成|替换|做一|帮我写|缩写|改一下|截取|打包|优化|改稿|改好|改完|处理后')
EXT = re.compile(r'(?<![a-z])(pdf|word|docx|pptx|xlsx|txt|md|csv|png|jpg|jpeg|webp)(?![a-z])', re.I)
REFER = re.compile(r'这(?:个|一?份|张)|刚才|上(?:一)?份|那个|这份|那份|原件|原文件|它|再发一遍')
SELECT = re.compile(r'^(?:那就|就|我要|我选|选|编号|第|\s)*([1-9一二三四五六七八九])(?:个|份|项|号)?[吧。！!，,\s]*$')
METADATA_ONLY = re.compile(r'文件名|文件路径|所在目录|文件位置|只发.{0,4}(?:名字|名称|路径|链接)')
SAFE_TYPES = SHARED_TYPES - {'.gif'}


def normal(text):
    return re.sub(r'[\W_]+', '', unicodedata.normalize('NFKC', text).casefold())


def file_label(text):
    text = re.sub(r'^(?:那就|那你|就要|就|请|能不能|麻烦|帮我|你|把|将|我要|我选|找一下|找找|搜一下|给我|这个|那个|那份|这份|一份|一下|[，,\s])+', '', text)
    text = re.sub(r'(吗|吧|啊|呢|谢谢|给我|一下|过来|一份|[，,。？?！!\s])+$', '', text)
    return text.strip(' \t「」『』《》“”‘’"\'').replace('\\', '/').casefold()


def file_terms(text):
    text = file_label(text)
    return normal(text.replace('文件', '').replace('文档', '').replace('的', ''))


def named(label, path):
    # Never break a tie between identical basenames in different folders.
    if '/' in label:
        return label == path.as_posix().casefold()
    return label in (path.name.casefold(), path.stem.casefold())


def reference_only(text):
    rest = FORMAT.sub('', SEND.sub('', text))
    rest = REFER.sub('', rest)
    return not file_terms(re.sub(r'然后|再|给我|附件|文件|文档|一下|一遍|一份|一张|原样|重新', '', rest))


def file_version(path):
    info = path.stat()
    return info.st_ino, info.st_size, info.st_mtime_ns


def matches(root, text):
    """Bounded name search. Never follow links or inspect internal task directories."""
    try:
        root = authorized_folder(root)
    except (ValueError, OSError):
        return []
    raw = SEND.sub('', text)
    label = file_label(raw)
    source = Path(label)
    if source.suffix in SAFE_TYPES:
        # A filename like 合同-PDF版.md has one extension. Its other words are literal.
        types, term, words = {source.suffix}, normal(source.stem), []
    else:
        types = {'.' + x.casefold().replace('word', 'docx') for x in EXT.findall(raw)}
        query = EXT.sub('', raw)
        term = file_terms(query)
        words = [key for word in re.split(r'[\s_，、]+', query) if (key := file_terms(word))]
    if not term or (len(term) < 2 and not types) or term in {'随便', '随便一个', '刚才', '之前', '原件', '所有', '全部', '任意'}:
        return []
    literal, exact, partial = [], [], []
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
            if named(label, item.relative_to(root) if '/' in label else item):
                target = literal
            else:
                if '/' in label:
                    continue
                stem = normal(item.stem)
                if stem != term and len(term) < 2:
                    continue
                if term not in stem and not (len(words) >= 2 and all(word in stem for word in words)):
                    continue
                target = exact if stem == term else partial
            relative = item.relative_to(root).as_posix()
            try:
                library_entry(root, relative)
                if getattr(item.lstat(), 'st_file_attributes', 0) & 0x6:
                    continue
            except (OSError, ValueError):
                continue
            target.append(relative)
    return sorted(literal or exact or partial, key=str.casefold)[:9]


@dataclass
class Request:
    send: bool = False
    source: Path = None
    root: Path = None
    export: str = ''
    question: str = ''
    direct: bool = False
    input_copy: Path = None


@dataclass(frozen=True)
class Selection:
    expires: float
    choices: tuple
    export: str = ''
    versions: tuple = ()

    def select(self, query):
        number = SELECT.fullmatch(query)
        if number:
            digit = number[1]
            index = int(digit) - 1 if digit.isdigit() else '一二三四五六七八九'.index(digit)
            return self.choices[index:index + 1]
        label = file_label(query)
        literal = [n for n in self.choices if named(label, Path(n))]
        if literal or '/' in label:
            return literal
        term = normal(label) if Path(label).suffix in SAFE_TYPES else file_terms(query)
        if not term:
            return ()
        exact = [n for n in self.choices if term in (normal(n), normal(Path(n).name), normal(Path(n).stem))]
        return exact or [n for n in self.choices if len(term) >= 2 and term in normal(n)]


class FileMemory:
    """One conversation, a short-lived selection, and a copy of the last confirmed file."""
    def __init__(self):
        self.key = self.pending = self.last = None
        self.choice_turn = None

    def confirmed(self, request, stored):
        original = stored
        if request.export and request.input_copy and request.input_copy.suffix.lower() in ('.md', '.txt', '.docx'):
            original = request.input_copy
        elif self.last and request.source == self.last[1]:
            original = self.last[2]
        self.last = (time.monotonic() + 600, stored, original)
        self.pending = None

    def plan(self, key, root, text, attached, now=None):
        now = time.monotonic() if now is None else now
        if self.key != key:
            self.pending = self.last = None
            self.key = key
        pending, self.pending = self.pending, None
        if attached or (pending and now >= pending.expires):
            pending = None
        if attached or (self.last and now >= self.last[0]):
            self.last = None
        if STOP.search(text) or re.search('朋友圈|转发给|发送给(?!我)|发给(?!我)|群里|发到(?!这里)', text):
            self.last = None
            return Request()
        if METADATA_ONLY.search(text):
            return Request()
        if len(text) > 160 or '\n' in text:
            return Request(send=bool(SEND.search(text)))
        fmt = FORMAT.search(text)
        query = CONVERSION_PHRASE.sub(' ', text) if fmt else text
        explicit = bool(SEND.search(text))
        edit = EDIT.search(text)
        request = Request(send=True)
        if fmt:
            request.export = 'pdf' if fmt[1].lower() == 'pdf' else 'docx'
        if attached:
            return request if explicit else Request()
        if self.last and not pending and (REFER.search(text) or fmt) and reference_only(text):
            if not explicit and not fmt:
                return Request()
            _, delivered, original = self.last
            request.source = original if fmt or re.search('原件|原文件', text) else delivered
            request.root = request.source.parent
            request.direct = not edit
            return request
        if not explicit and not pending:
            return Request()
        if edit and not fmt:
            return request if explicit else Request()
        hits = ()
        if pending and pending.choices:
            choice = SEND.sub('', query).strip()
            hits = pending.select(choice)
            if not hits and (SELECT.fullmatch(choice) or not explicit and (fmt or choice.startswith(('我选', '那就')))):
                self.pending = pending
                return Request(question='没匹配到，请用刚才列表里的编号选择。')
            if not hits and not explicit:
                return Request()
        from_selection = bool(hits)
        if from_selection or (pending and not pending.choices):
            request.export = request.export or pending.export
        if not hits:
            try:
                hits = matches(root, query)
            except OSError:
                return Request(question='工作区暂时不可用。')
        if not hits and not explicit:
            return Request()
        if hits:
            self.last = None
            try:
                sources = [library_entry(root, name) for name in hits]
                versions = tuple(file_version(path) for path in sources)
            except (OSError, ValueError):
                return Request(question='这份文件已变更或不可用，请重新选择。')
            if from_selection and pending.versions:
                expected = tuple(pending.versions[pending.choices.index(name)] for name in hits)
                if expected != versions:
                    return Request(question='候选文件已在电脑上更新，请重新指定文件。')
            if len(hits) > 1:
                self.pending = Selection(now + 180, tuple(hits), request.export, versions)
                request.question = '找到多份，请回复编号或文件名。\n' + '\n'.join(
                    f'{i}. {name}' for i, name in enumerate(hits, 1))
                return request
            request.source, request.root = sources[0], root
            request.direct = not edit
        elif not edit and re.search(r'随便.*文件|任意.*文件|随便.*文档', text):
            self.last = None
            self.pending = Selection(now + 180, (), request.export)
            request.question = '要哪份文件？给我名字里的几个字就行。'
        return request

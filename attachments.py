"""Verified local copies of WeChat attachments and workspace results."""

import hashlib
import mimetypes
import os
from pathlib import Path
import secrets
import shutil
import stat
import re
from zipfile import BadZipFile, ZipFile

MAX_BYTES = 64 * 1024 * 1024
IMAGE_MIME = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
              '.webp': 'image/webp', '.gif': 'image/gif'}


def bounded_file(path, root):
    item = Path(path).absolute()
    base = Path(root).absolute()
    if not item.is_relative_to(base) or not item.resolve(strict=True).is_relative_to(base.resolve(strict=True)):
        raise ValueError('附件路径超出当前工作目录。')
    for parent in (item, *item.parents):
        info = parent.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('附件目录使用了链接。')
    info = item.stat()
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BYTES or ':' in item.name:
        raise ValueError('附件必须是 64 MiB 以内的普通文件。')
    return item, info


def validate_document(path):
    """Reject mislabeled text/HTML before it reaches the WeChat outbox."""
    suffix = path.suffix.casefold()
    if suffix == '.pdf':
        with path.open('rb') as stream:
            header = stream.read(8)
            stream.seek(max(0, path.stat().st_size - 4096))
            tail = stream.read(4096)
        if not header.startswith(b'%PDF-') or b'%%EOF' not in tail or b'startxref' not in tail:
            raise ValueError('PDF')
    if suffix == '.docx':
        try:
            with ZipFile(path) as archive:
                item = archive.getinfo('word/document.xml')
                if not 0 < item.file_size <= 16000000:
                    raise ValueError('DOCX')
                with archive.open(item) as body:
                    if b'document' not in body.read(4096):
                        raise ValueError('DOCX')
        except (BadZipFile, KeyError, RuntimeError) as exc:
            raise ValueError('DOCX') from exc


def fingerprint(path, root):
    item, before = bounded_file(path, root)
    with item.open('rb') as stream:
        digest = hashlib.sha256(stream.read(MAX_BYTES + 1)).hexdigest()
    after = item.stat()
    first = (before.st_size, before.st_mtime_ns, before.st_ino)
    if first != (after.st_size, after.st_mtime_ns, after.st_ino):
        raise ValueError('附件仍在写入。')
    return str(item), (*first, digest)


def make_directory(path):
    path = Path(path).absolute()
    for folder in reversed((path, *path.parents)):
        folder.mkdir(exist_ok=True)
        info = folder.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('目标目录使用了链接。')
    return path


def copy_attachment(source, root, destination, name=None):
    path, identity = fingerprint(source, root)
    filename = name or Path(path).name
    if filename in ('', '.', '..') or Path(filename).name != filename or ':' in filename:
        raise ValueError('附件名称无效。')
    target = make_directory(destination) / filename
    tmp = target.with_name(secrets.token_hex(12) + '.tmp')
    try:
        with open(path, 'rb') as stream, tmp.open('xb') as output:
            shutil.copyfileobj(stream, output)
        if fingerprint(tmp, target.parent)[1][-1] != identity[-1]:
            raise ValueError('附件内容已改变。')
        os.replace(tmp, target)
        return target
    finally:
        tmp.unlink(missing_ok=True)


def media_item(path):
    item = Path(path)
    mime = IMAGE_MIME.get(item.suffix.lower()) or mimetypes.guess_type(item.name)[0] or 'application/octet-stream'
    return {'path': str(item), 'name': item.name, 'mime': mime}


def safe_name(path, name):
    clean = str(name or '').strip()
    if (clean in ('', '.', '..') or len(clean) > 140 or clean.endswith(('.', ' '))
            or any(char in clean for char in '/\\:*?"<>|') or any(ord(char) < 32 for char in clean)):
        return Path(path).name
    return clean if Path(clean).suffix.lower() == Path(path).suffix.lower() else Path(path).name


SHARED_TYPES = {'.txt', '.md', '.csv', '.pdf', '.docx', '.xlsx', '.pptx', *IMAGE_MIME}


def _archive_path(value):
    """Use Win32 extended lengths internally, only for ordinary local drive paths."""
    path = Path(value)
    if os.name != 'nt':
        return path
    # Extended paths bypass Win32 normalization. Validate before adding the prefix.
    if (not path.is_absolute() or not re.fullmatch(r'[A-Za-z]:', path.drive)
            or any(part.endswith((' ', '.')) or ':' in part or Path(part).is_reserved()
                   for part in path.parts[1:])):
        raise ValueError('归档只支持有效的本地目录和文件名。')
    return Path('\\\\?\\' + str(path))


def authorized_folder(value, *, archive=False):
    root = Path(value or '')
    if (not root.is_absolute() or not root.name or str(root).startswith(('\\\\', '//'))
            or '..' in root.parts):
        raise ValueError('请为当前会话选择本地专用子目录。')
    if archive:
        root = _archive_path(root)
    if not root.is_dir():
        raise ValueError('请为当前会话选择本地专用子目录。')
    for folder in (root, *root.parents):
        if folder.is_symlink() or getattr(folder.lstat(), 'st_file_attributes', 0) & 0x400:
            raise ValueError('目录不能包含链接。')
    return root


def library_entry(root, relative):
    parts = relative.replace('\\', '/').split('/')
    if any(not p or p.startswith('.') or p.endswith(('.', ' ')) or ':' in p or '\0' in p
           or re.search(r'credential|secret|token|password|私钥|密码', p, re.I) for p in parts):
        raise ValueError('只接受资料库内的相对文件名。')
    candidate = root.joinpath(*parts)
    if candidate.suffix.lower() not in SHARED_TYPES:
        raise ValueError('文件类型不支持。')
    path, info = bounded_file(candidate, root)
    if info.st_nlink != 1:
        raise ValueError('不支持硬链接。')
    return path


def library_matches(root, keyword):
    hits = []
    count = 0
    for directory, folders, files in os.walk(root, followlinks=False):
        base = Path(directory)
        folders[:] = [name for name in folders if not name.startswith('.') and
                      not (base / name).is_symlink() and not getattr((base / name).lstat(), 'st_file_attributes', 0) & 0x400]
        for filename in files:
            count += 1
            if len(hits) >= 60 or count > 20000:
                return hits
            if keyword.casefold() not in filename.casefold():
                continue
            relative = (base / filename).relative_to(root).as_posix()
            try:
                library_entry(root, relative)
            except (OSError, ValueError):
                continue
            hits.append(relative)
    return hits


def archive_attachment(item, cache, rule, account, chat):
    """Only local rules. File contents are never submitted for classification."""
    root = authorized_folder(rule.get('archiveFolder'), archive=True)
    cache = _archive_path(cache)
    path, identity = fingerprint(_archive_path(item['path']), cache)
    source = Path(path)
    name = safe_name(source, item['name'])
    if source.suffix.lower() not in SHARED_TYPES or name.startswith('.') or Path(name).is_reserved():
        raise ValueError('仅可归档普通文档与图片。')
    group = hashlib.sha256((account + '\0' + chat).encode()).hexdigest()[:16]
    directory = make_directory(root / ('群-' + group))
    digest = identity[-1]
    for match in directory.glob('*/' + digest + '/*'):
        if fingerprint(match, directory)[1][-1] == digest:
            return 'duplicate'
    category = '其他'
    for line in (rule.get('archiveRules') or '').splitlines()[:40]:
        label, _, pattern = line.partition('=')
        if (re.fullmatch(r'[\w -]{1,32}', label) and label == label.strip()
                and not Path(label).is_reserved()
                and any(key.strip() and key.strip().casefold() in name.casefold() for key in pattern.split(','))):
            category = label
            break
    target = make_directory(directory / category / digest)
    if (target / name).exists():
        raise ValueError('归档目标已存在且校验不一致。')
    copy_attachment(source, cache, target, name)
    return 'archived'

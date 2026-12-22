"""Read documents and edit copies of DOCX, PDF and PowerPoint files."""

import asyncio
import json
import re
from xml.etree import ElementTree as ET
from pathlib import Path, PurePosixPath
import posixpath
import shutil
import sys
import tempfile
from xml.dom import minidom
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED

A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'


def pages(value, total, limit=100):
    if not isinstance(value, list) or not value or len(value) > limit or any(
            type(page) is not int or not 1 <= page <= total for page in value):
        raise ValueError('页码无效。')
    return [page - 1 for page in value]


def slide_order(archive):
    def xml(name):
        if archive.getinfo(name).file_size > 5 * 1024 * 1024:
            raise ValueError('幻灯片 XML 过大。')
        return minidom.parseString(archive.read(name))

    listing = xml('ppt/presentation.xml')
    relations = xml('ppt/_rels/presentation.xml.rels')
    lookup = {node.getAttribute('Id'): node.getAttribute('Target') for node in relations.documentElement.childNodes
              if node.nodeType == node.ELEMENT_NODE and node.getAttribute('TargetMode') != 'External'}
    result = []
    for entry in listing.getElementsByTagNameNS(P, 'sldId'):
        link = lookup[entry.getAttributeNS(R, 'id')]
        target = link.lstrip('/') if link.startswith('/') else posixpath.normpath('ppt/' + link)
        if not target.startswith('ppt/slides/') or PurePosixPath(target).suffix != '.xml':
            raise ValueError('幻灯片结构无法识别。')
        result.append(target)
    return result, xml


def read_text(node):
    return ''.join(child.data for child in node.childNodes if child.nodeType == child.TEXT_NODE)


def replace_text(nodes, old, new):
    values = [read_text(node) for node in nodes]
    text = ''.join(values)
    index = text.find(old)
    if index == -1 or text.count(old) != 1:
        return False
    end = index + len(old)
    offset = 0
    for node, value in zip(nodes, values):
        right = offset + len(value)
        if right > index and offset < end:
            prefix = value[:index - offset] + new if offset <= index else ''
            suffix = value[max(0, end - offset):] if end <= right else ''
            for child in list(node.childNodes):
                node.removeChild(child)
            node.appendChild(node.ownerDocument.createTextNode(prefix + suffix))
            if node.localName == 't' and (prefix + suffix).strip() != prefix + suffix:
                node.setAttributeNS('http://www.w3.org/XML/1998/namespace', 'xml:space', 'preserve')
        offset = right
    return True


def presentation(source, args, output):
    with ZipFile(source) as archive:
        entries = archive.infolist()
        if len(entries) > 8000 or len({entry.filename for entry in entries}) != len(entries) or sum(
                entry.file_size for entry in entries) > 512 * 1024 * 1024:
            raise ValueError('演示文稿结构或解包大小超出限制。')
        order, load = slide_order(archive)
        selected = pages(args.get('pages') or list(range(1, min(10, len(order)) + 1)), len(order), 30)
        operation = args.get('operation')
        if operation == 'read':
            blocks = []
            for index in selected:
                slide = load(order[index])
                lines = [''.join(read_text(t) for t in p.getElementsByTagNameNS(A, 't'))
                         for p in slide.getElementsByTagNameNS(A, 'p')]
                blocks.append(f'第 {index + 1} 页\n' + '\n'.join(line for line in lines if line))
            return f'共 {len(order)} 页\n' + '\n\n'.join(blocks)[:9000]
        if operation != 'replace_text' or len(selected) != 1:
            raise ValueError('修改 PPTX 时请指定一页及一段要替换的文字。')
        old, new = args.get('find'), args.get('replace')
        if not isinstance(old, str) or not isinstance(new, str) or not 0 < len(old) <= 400 or len(new) > 800:
            raise ValueError('替换文字无效。')
        part = order[selected[0]]
        slide = load(part)
        candidates = [p.getElementsByTagNameNS(A, 't') for p in slide.getElementsByTagNameNS(A, 'p')]
        exact = [group for group in candidates if old in ''.join(read_text(node) for node in group)]
        if len(exact) != 1 or not replace_text(exact[0], old, new):
            raise ValueError('该页没有唯一匹配的文字，请指定完整文本。')
        with ZipFile(output, 'w', ZIP_DEFLATED) as revised:
            for entry in entries:
                if entry.filename == part:
                    revised.writestr(entry, slide.toxml(encoding='utf-8'))
                else:
                    with archive.open(entry) as src, revised.open(entry, 'w') as dst:
                        shutil.copyfileobj(src, dst)
    return '已替换指定幻灯片的文字。'


def revise_word(archive, xml, namespace, args, output):
    entries = archive.infolist()
    if (len(entries) > 8000 or len({e.filename for e in entries}) != len(entries)
            or sum(e.file_size for e in entries) > 128 * 1024 * 1024):
        raise ValueError('Word 结构或解包大小超出限制。')
    edits = args.get('edits', [args])
    if not isinstance(edits, list) or not 1 <= len(edits) <= 24:
        raise ValueError('请一次提交 1 至 24 处 Word 正文修改。')
    # Preserve namespace prefixes, formatting runs, relationships and media.
    doc = minidom.parseString(xml)
    body = doc.getElementsByTagNameNS(namespace, 'body')[0]
    groups = []
    def collect(node):
        for child in node.childNodes:
            if child.namespaceURI == namespace:
                if child.localName in ('p', 'br', 'cr', 'tab', 'drawing', 'fldChar'):
                    groups.append([])
                if child.localName == 't' and groups:
                    groups[-1].append(child)
                    continue
            if child.hasChildNodes():
                collect(child)
    collect(body)
    for index, edit in enumerate(edits, 1):
        if not isinstance(edit, dict):
            raise ValueError('Word 修改项无效。')
        old, new = edit.get('find'), edit.get('replace')
        if (not isinstance(old, str) or not old.strip() or len(old) > 4000
                or not isinstance(new, str) or len(new) > 6000 or new == old
                or re.search(r'[\x00-\x1f\ud800-\udfff\ufffe\uffff]', new)):
            raise ValueError(f'第 {index} 处请提供同一段内的原文和有效替换文字。')
        matches = [group for group in groups if old in ''.join(map(read_text, group))]
        if len(matches) != 1 or not replace_text(matches[0], old, new):
            raise ValueError(f'第 {index} 处未唯一匹配，请补充同段上下文。未保存任何修改。')
    with ZipFile(output, 'w', ZIP_DEFLATED) as revised:
        for entry in entries:
            if entry.filename == 'word/document.xml':
                revised.writestr(entry, doc.toxml(encoding='utf-8'))
            else:
                with archive.open(entry) as src, revised.open(entry, 'w') as dst:
                    shutil.copyfileobj(src, dst)
    return f'已另存 Word 副本，共修改 {len(edits)} 处，保留原件。'


def word(source, args, output):
    if args.get('operation') not in ('read', 'replace_text'):
        raise ValueError('Word 支持 read 和 replace_text。')
    with ZipFile(source) as archive:
        parts = [item for item in archive.infolist() if item.filename == 'word/document.xml']
        if len(parts) != 1 or parts[0].file_size > 16 * 1024 * 1024:
            raise ValueError('Word 正文缺失、重复或过大。')
        xml = archive.read(parts[0]).decode('utf-8-sig')
    if re.search(r'<!\s*(DOCTYPE|ENTITY)', xml, re.I):
        raise ValueError('不支持含实体声明的 Word 文档。')
    root = ET.fromstring(xml)
    ns = root.tag.removesuffix('document')
    if ns not in ('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}',
                  '{http://purl.oclc.org/ooxml/wordprocessingml/main}'):
        raise ValueError('Word 正文格式无效。')
    if args['operation'] == 'replace_text':
        with ZipFile(source) as archive:
            return revise_word(archive, xml, ns[1:-1], args, output)
    breaks = {ns+'tab': '\t', ns+'br': '\n', ns+'cr': '\n', ns+'p': '\n'}
    text = ''.join((node.text or '') if node.tag == ns+'t' else breaks.get(node.tag, '')
                   for node in root.find(ns+'body').iter()).strip()
    if not text:
        return 'Word 正文没有可提取的文字。'
    chunks = [text[i:i+4000] for i in range(0, len(text), 4000)]
    chosen = pages(args.get('pages') or list(range(1, min(2, len(chunks))+1)), len(chunks), 2)
    return f'Word 正文共 {len(chunks)} 段，每段最多 4000 字\n' + '\n'.join(
        f'第 {index+1} 段\n{chunks[index]}' for index in chosen)


async def scan_pages(source, indexes, results):
    from winsdk.windows.data.pdf import PdfDocument, PdfPageRenderOptions
    from winsdk.windows.graphics.imaging import BitmapDecoder
    from winsdk.windows.media.ocr import OcrEngine
    from winsdk.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    engine = OcrEngine.try_create_from_user_profile_languages()
    if not engine:
        return
    stream = InMemoryRandomAccessStream()
    try:
        writer = DataWriter(stream)
        try:
            writer.write_bytes(source.read_bytes())
            await writer.store_async()
            writer.detach_stream()
        finally:
            writer.close()
        stream.seek(0)
        doc = await PdfDocument.load_from_stream_async(stream)
        for index in indexes:
            page = doc.get_page(index)
            rendered = InMemoryRandomAccessStream()
            try:
                size = page.size
                scale = 2200 / max(size.width, size.height)
                options = PdfPageRenderOptions()
                options.destination_width = max(1, int(size.width * scale))
                options.destination_height = max(1, int(size.height * scale))
                await page.render_to_stream_async(rendered, options)
                rendered.seek(0)
                decoder = await BitmapDecoder.create_async(rendered)
                bitmap = await decoder.get_software_bitmap_async()
                try:
                    recognized = await engine.recognize_async(bitmap)
                    lines = [re.sub(r'(?<=[一-龥]) +(?=[一-龥])', '', line.text) for line in recognized.lines]
                    if lines:
                        results[index] = '（本机 OCR）\n' + '\n'.join(lines)
                finally:
                    bitmap.close()
            finally:
                rendered.close()
                page.close()
    finally:
        stream.close()


def load_pdf_library():
    for folder in ('libraries', 'vendor'):
        wheel = Path(__file__).with_name(folder) / 'pypdf-7.2.0-py3-none-any.whl'
        if wheel.is_file():
            if str(wheel) not in sys.path:
                sys.path.insert(0, str(wheel))
            break


def pdf(source, args, output):
    load_pdf_library()
    from pypdf import PdfReader, PdfWriter

    with source.open('rb') as stream:
        reader = PdfReader(stream)
        operation = args.get('operation')
        if operation == 'read':
            chosen = pages(args.get('pages') or list(range(1, min(5, len(reader.pages)) + 1)), len(reader.pages), 20)
            results = {i: (reader.pages[i].extract_text() or '').strip() for i in chosen}
            scans = [i for i in results if not results[i]]
            if scans:
                try:
                    asyncio.run(asyncio.wait_for(scan_pages(source, scans[:5], results), timeout=14))
                except (ImportError, RuntimeError, OSError, ValueError, TimeoutError):
                    pass  # Preserve native text and already recognized pages.
            content = [f'第 {i + 1} 页\n' + (results[i] or ('请另行指定此页，每次最多识别 5 个扫描页。'
                       if i in scans[5:] else '本页无文本层，Windows OCR 未取得文字。')) for i in chosen]
            return f'共 {len(reader.pages)} 页\n' + '\n\n'.join(content)[:9000]
        writer = PdfWriter()
        if operation == 'keep_pages':
            for index in pages(args.get('pages'), len(reader.pages)):
                writer.add_page(reader.pages[index])
        elif operation == 'fill_fields':
            fields = args.get('fields')
            available = reader.get_fields() or {}
            if not fields or not isinstance(fields, dict) or not all(
                    key in available and isinstance(value, str) and len(value) <= 1000
                    for key, value in fields.items()):
                raise ValueError('填写的字段无法与 PDF 表单对应。')
            writer.append(reader)
            writer.update_page_form_field_values(None, fields, auto_regenerate=False)
        else:
            raise ValueError('PDF 工具支持读取文字、选页另存和填写表单。')
        writer.write(output)
    return '已修改 PDF，原附件已保留。'


def export_text(source, arguments):
    if 'text' in arguments:
        text = arguments['text']
    elif source.suffix.lower() in ('.txt', '.md'):
        if source.stat().st_size > 500000:
            raise ValueError('文本文件过大。')
        text = source.read_text('utf-8-sig')
    elif source.suffix.lower() == '.docx':
        with ZipFile(source) as archive:
            if archive.getinfo('word/document.xml').file_size > 4000000:
                raise ValueError('Word 正文过大。')
            xml = archive.read('word/document.xml').decode('utf-8-sig')
        if re.search(r'<!\s*(DOCTYPE|ENTITY)', xml, re.I):
            raise ValueError('不支持含实体声明的 Word 文档。')
        root = ET.fromstring(xml)
        text = '\n'.join(''.join(n.text or '' for n in p.findall('.//{*}t')) for p in root.findall('.//{*}p'))
    else:
        raise ValueError('正文导出支持 Markdown、TXT、DOCX。')
    if not isinstance(text, str) or not text.strip() or len(text) > 50000:
        raise ValueError('导出需要 1 至 50000 字的正文。')
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', text).expandtabs(4).splitlines()


def export_word(lines, output):
    from xml.sax.saxutils import escape
    paragraphs = []
    for line in lines:
        heading = re.match(r'^#{1,6}\s+', line)
        value = escape(line[heading.end():] if heading else line)
        style = '<w:b/><w:sz w:val="32"/>' if heading else '<w:sz w:val="23"/>'
        paragraphs.append('<w:p><w:pPr><w:spacing w:after="120" w:line="360"/></w:pPr>'
                          '<w:r><w:rPr><w:rFonts w:eastAsia="微软雅黑"/>' + style +
                          '</w:rPr><w:t xml:space="preserve">' + value + '</w:t></w:r></w:p>')
    with ZipFile(output, 'w', compression=ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr('_rels/.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="' + R + '/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   '<w:body>' + ''.join(paragraphs) + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr></w:body></w:document>')


def export_pdf(lines, output):
    """Rasterize with local Chinese fonts and retain searchable Unicode text."""
    from PIL import Image, ImageDraw, ImageFont
    import os
    load_pdf_library()
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject as Name, DecodedStreamObject, ArrayObject, NumberObject, TextStringObject
    fonts = Path(os.environ['WINDIR']) / 'Fonts'
    regular = ImageFont.truetype(str(fonts / 'msyh.ttc'), 23)
    bold = ImageFont.truetype(str(fonts / 'msyhbd.ttc'), 30)
    writer = PdfWriter()
    cid = DictionaryObject({Name('/Type'): Name('/Font'), Name('/Subtype'): Name('/CIDFontType0'),
                            Name('/BaseFont'): Name('/STSong-Light')})
    cid[Name('/CIDSystemInfo')] = DictionaryObject({Name('/Registry'): TextStringObject('Adobe'),
        Name('/Ordering'): TextStringObject('GB1'), Name('/Supplement'): NumberObject(4)})
    font = writer._add_object(DictionaryObject({Name('/Type'): Name('/Font'), Name('/Subtype'): Name('/Type0'),
        Name('/BaseFont'): Name('/STSong-Light'), Name('/Encoding'): Name('/UniGB-UCS2-H'),
        Name('/DescendantFonts'): ArrayObject([writer._add_object(cid)])}))

    def finish(page_lines):
        if len(writer.pages) >= 50:
            raise ValueError('排版超过 50 页，请分段导出。')
        bitmap = Image.new('L', (1190, 1684), 255)
        draw = ImageDraw.Draw(bitmap)
        content = ['q 595 0 0 842 0 0 cm /PageImage Do Q', 'BT 3 Tr']
        for y, line, face in page_lines:
            draw.text((92, y), line, font=face, fill=25)
            encoded = line.encode('utf-16-be').hex()
            content.append(f'/F1 {face.size / 2} Tf 1 0 0 1 46 {842-(y+face.size)/2} Tm <{encoded}> Tj')
        draw.text((560, 1605), str(len(writer.pages)+1), font=regular, fill=110)
        image = DecodedStreamObject()
        image.set_data(bitmap.tobytes())
        image.update({Name('/Type'): Name('/XObject'), Name('/Subtype'): Name('/Image'),
                      Name('/Width'): NumberObject(bitmap.width), Name('/Height'): NumberObject(bitmap.height),
                      Name('/ColorSpace'): Name('/DeviceGray'), Name('/BitsPerComponent'): NumberObject(8)})
        page = writer.add_blank_page(595, 842)
        page[Name('/Resources')] = DictionaryObject({
            Name('/XObject'): DictionaryObject({Name('/PageImage'): writer._add_object(image.flate_encode())}),
            Name('/Font'): DictionaryObject({Name('/F1'): font})})
        stream = DecodedStreamObject()
        stream.set_data(('\n'.join(content) + '\nET').encode('ascii'))
        page[Name('/Contents')] = writer._add_object(stream)

    page_lines, y = [], 86
    for line in lines:
        face = bold if re.match(r'^#{1,6}\s+', line) else regular
        line = re.sub(r'^#{1,6}\s+', '', line)
        if not line:
            y += 14
        while line:
            if y > 1530:
                if page_lines:
                    finish(page_lines)
                page_lines, y = [], 86
            n = min(len(line), 95)
            while n > 1 and face.getlength(line[:n]) > 1000:
                n = max(1, int(n * 990 / face.getlength(line[:n])))
            page_lines.append((y, line[:n], face))
            y += 50 if face == bold else 38
            line = line[n:]
        y += 7
    if page_lines:
        finish(page_lines)
    if not writer.pages:
        raise ValueError('未找到正文。')
    writer.write(str(output))


ARCHIVE_SUFFIXES = ('.zip', '.apk')
ARCHIVE_TEXT_SUFFIXES = ('.txt', '.md', '.json', '.json5', '.yml', '.yaml', '.xml', '.html', '.htm',
                         '.css', '.js', '.csv', '.ini', '.cfg', '.properties', '.log', '.version')


def archive(source, args, output):
    """Read-only view of a ZIP/APK: entry list plus a few small text resources."""
    if args.get('operation') != 'read' or output is not None:
        raise ValueError('ZIP/APK 目前只支持只读查看，不能编辑或导出。')
    try:
        bundle = ZipFile(source)
    except (BadZipFile, OSError, ValueError):
        raise ValueError('这个文件不是可读取的 ZIP/APK 压缩包。')
    with bundle:
        infos = [item for item in bundle.infolist() if not item.is_dir()]
        if not infos:
            return '这个压缩包是空的。'
        if len(infos) > 4000:
            raise ValueError('压缩包内文件超过 4000 个，无法在此查看。')
        total = sum(item.file_size for item in infos)
        ordered = sorted(infos, key=lambda item: item.filename)
        lines = [f'{item.filename[:120]}  {item.file_size}' for item in ordered[:120]]
        if len(ordered) > 120:
            lines.append(f'……还有 {len(ordered) - 120} 个文件未列出。')
        payload = [f'压缩包共 {len(infos)} 个文件，解压后约 {total / 1024:.0f} KB', *lines]
        # Text resources inside the package (skip binary AndroidManifest.xml etc.).
        budget = 12000
        added = 0
        for item in ordered:
            if budget <= 0 or added >= 6:
                break
            name = item.filename
            if not name.lower().endswith(ARCHIVE_TEXT_SUFFIXES) or item.file_size > 64 * 1024:
                continue
            if name.rsplit('/', 1)[-1].lower() == 'androidmanifest.xml':
                continue
            try:
                data = bundle.read(item)
            except (BadZipFile, OSError, ValueError):
                continue
            if b'\x00' in data[:4096]:
                continue
            try:
                text = data.decode('utf-8-sig')
            except UnicodeDecodeError:
                continue
            text = text[:4000] + ('……' if len(text) > 4000 else '')
            payload.append(f'--- {name} ---\n{text}')
            budget -= len(text)
            added += 1
        return '\n'.join(payload)


def archive_format(source):
    """Detect document/archive kind, tolerating WeChat duplicate names (foo.apk.1)."""
    suffix = source.suffix.lower()
    if suffix in ('.pdf', '.docx', '.pptx', '.zip', '.apk'):
        return suffix
    try:
        with source.open('rb') as stream:
            head = stream.read(8)
    except OSError:
        return suffix
    if head.startswith(b'%PDF-'):
        return '.pdf'
    if head.startswith((b'PK\x03\x04', b'PK\x05\x06')):
        try:
            with ZipFile(source) as bundle:
                names = set(bundle.namelist())
        except (BadZipFile, OSError, ValueError):
            return suffix
        if 'word/document.xml' in names:
            return '.docx'
        if 'ppt/presentation.xml' in names:
            return '.pptx'
        if any(key in names for key in ('AndroidManifest.xml', 'classes.dex', 'resources.arsc')):
            return '.apk'
        return '.zip'
    return suffix


def operate(source, arguments, directory):
    source = Path(source)
    if arguments.get('operation') in ('export_pdf', 'export_docx'):
        extension = arguments['operation'].split('_')[1]
        destination = Path(directory) / (source.stem[:96] + '-正文版.' + extension)
        if destination.exists():
            raise ValueError('本轮已有同名成果。')
        lines = export_text(source, arguments)
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
            pending = Path(handle.name)
        try:
            (export_word if extension == 'docx' else export_pdf)(lines, pending)
            pending.rename(destination)
        finally:
            pending.unlink(missing_ok=True)
        return {'message': '已按正文重新排版，未保留原图和复杂版式。', 'path': str(destination)}
    handler = {'.pdf': pdf, '.pptx': presentation, '.docx': word,
               '.zip': archive, '.apk': archive}.get(archive_format(source))
    if not handler:
        raise ValueError('文档工具目前支持 DOCX、PDF、PPTX，以及只读查看 ZIP/APK。')
    if arguments.get('operation') == 'read':
        return {'message': handler(source, arguments, None)}
    destination = Path(directory) / (source.stem[:100] + '-修改版' + source.suffix.lower())
    if destination.exists():
        raise ValueError('本轮已有同名成果，请先回传已生成的版本。')
    with tempfile.NamedTemporaryFile(dir=directory, suffix=source.suffix, delete=False) as handle:
        pending = Path(handle.name)
    try:
        message = handler(source, arguments, pending)
        pending.rename(destination)
    finally:
        pending.unlink(missing_ok=True)
    return {'message': message, 'path': str(destination)}


if __name__ == '__main__':
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    request = json.load(sys.stdin)
    try:
        result = operate(request['path'], request['arguments'], request['output'])
        print(json.dumps({'ok': True, **result}, ensure_ascii=False))
    except (TypeError, ValueError) as error:
        print(json.dumps({'ok': False, 'message': str(error)}, ensure_ascii=False))
    except Exception:
        print(json.dumps({'ok': False, 'message': '无法解析这个文件（支持 DOCX、PDF、PPTX，ZIP/APK 只读）。'}, ensure_ascii=False))

"""Bounded local TXT/DOCX/PDF intake; originals remain in the legal domain export.

No Office process, macros, external relationships, cloud calls or filesystem ZIP
extraction. OCR is a provisional local transcription, not legal review.
"""
import base64
import binascii
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from typing import Literal
from urllib.parse import quote
import xml.etree.ElementTree as ET
from zipfile import ZipFile, BadZipFile

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import Field

from core.contracts import Input
from core.store import Conflict
from core.pdf_extract import inspect_pdf
from core.local_pdf_ocr import ocr_pdf_pages
from core.legal_contract_links import intake_context, scoped_dedupe

MAX_BYTES = 300_000
MAX_PDF_BYTES = 4_000_000
MAX_PDF_PAGES = 64
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
MAIN_TYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'


class DocumentInput(Input):
    filename: str = Field(min_length=1, max_length=160)
    content_base64: str = Field(min_length=1, max_length=5_333_336)
    synthetic: Literal[True]


class DocumentIntake(DocumentInput):
    key: str = Field(min_length=8, max_length=128)
    previous_id: str | None = Field(default=None, max_length=80)
    base_contract_id: str | None = Field(default=None, min_length=1, max_length=80)
    reviewed_ocr_pages: list[int] = Field(default_factory=list, max_length=12)


class RealDocumentInput(DocumentInput):
    synthetic: Literal[False]


class RealDocumentIntake(DocumentIntake):
    synthetic: Literal[False]


def _xml(raw):
    if len(raw) > 2_000_000:
        raise ValueError('文档内容过多，请拆分后重新导入。')
    try:
        text = raw.decode('utf-8-sig')
        if '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():
            raise ValueError()
        root = ET.fromstring(text)
        count, stack = 0, [(root, 0)]
        while stack:
            element, depth = stack.pop()
            count += 1
            if count > 50_000 or depth > 64:
                raise ValueError()
            stack.extend((child, depth + 1) for child in element)
        return root
    except (UnicodeError, ET.ParseError, ValueError):
        raise ValueError('文档格式无法安全读取，请另存为普通 DOCX 或粘贴核对后的文本。') from None


def _paragraph_text(paragraph):
    pieces, stack = [], [paragraph]
    while stack:
        node = stack.pop()
        if node.tag in {W + 'pPr', W + 'rPr'}:
            continue
        if node.tag == W + 't':
            pieces.append(node.text or '')
        elif node.tag == W + 'tab':
            pieces.append('\t')
        elif node.tag in {W + 'br', W + 'cr'}:
            pieces.append('\n')
        else:
            stack.extend(reversed(list(node)))
    return ''.join(pieces)


def _docx(raw):
    try:
        with ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > 256 or sum(item.file_size for item in entries) > 8_000_000:
                raise ValueError('文档内容过多，请拆分后重新导入。')
            seen = set()
            for item in entries:
                path = PurePosixPath(item.filename)
                if (item.filename.casefold() in seen or path.is_absolute() or '..' in path.parts
                    or '\\' in item.filename or ':' in item.filename or item.flag_bits & 1
                    or (item.external_attr >> 16) & 0o170000 == 0o120000
                    or item.file_size > max(item.compress_size, 1) * 200):
                    raise ValueError('文档包格式不受支持，请另存为普通 DOCX。')
                seen.add(item.filename.casefold())
            if not {'[content_types].xml', 'word/document.xml'} <= seen:
                raise ValueError('文件不是有效 DOCX，请核对后重新选择。')
            # Complex/hidden content must never be silently omitted from a contract.
            unsupported = ('word/media/', 'word/embeddings/', 'word/header', 'word/footer',
                           'word/footnotes', 'word/endnotes', 'word/comments', 'word/vba')
            if any(name.startswith(unsupported) for name in seen):
                raise ValueError('这份文档含图片、页眉页脚、批注或嵌入内容，请先对照原件整理为纯文本。')
            types = _xml(archive.read('[Content_Types].xml'))
            if any(any(token in item.get('ContentType', '').lower() for token in ('macro', 'vba', 'oleobject')) for item in types):
                raise ValueError('请选择不含宏或嵌入程序的普通 DOCX 文件。')
            if not any(item.get('PartName') == '/word/document.xml' and item.get('ContentType') == MAIN_TYPE for item in types):
                raise ValueError('请选择不含宏的普通 DOCX 文件。')
            for item in entries:
                if item.filename.endswith('.rels'):
                    relationships = _xml(archive.read(item))
                    if any(rel.get('TargetMode', '').lower() == 'external' and not rel.get('Type', '').endswith('/hyperlink') for rel in relationships):
                        raise ValueError('文档依赖外部模板或内容，请另存为独立文档后再导入。')
            root = _xml(archive.read('word/document.xml'))
            unsupported_tags = {'del', 'ins', 'moveFrom', 'moveTo', 'drawing', 'pict', 'object',
                                'altChunk', 'instrText', 'fldSimple', 'vanish', 'webHidden', 'txbxContent',
                                'sym', 'footnoteReference', 'endnoteReference', 'commentReference'}
            if any(node.tag in {W + name for name in unsupported_tags} or node.tag.endswith(('}AlternateContent', '}oMath', '}oMathPara')) for node in root.iter()):
                raise ValueError('文档含修订、隐藏内容或动态字段，请人工核对后另存为纯文本再导入。')
            body = root.find(W + 'body')
            if root.tag != W + 'document' or body is None:
                raise ValueError('文档正文无法读取，请另存为普通 DOCX。')
            rows = []
            for index, paragraph in enumerate(body.iter(W + 'p'), 1):
                value = _paragraph_text(paragraph)
                if value:
                    rows.append((index, value))
            return rows
    except (BadZipFile, KeyError, RuntimeError, NotImplementedError, OSError):
        raise ValueError('DOCX 文件无法读取，请检查文件是否完整或改用文本导入。') from None


def parse_document(body: DocumentInput, *, mode="synthetic-only"):
    if mode not in {"synthetic-only", "production"} or body.synthetic != (mode == "synthetic-only"):
        raise ValueError('资料类型与当前工作区不一致，请刷新页面重试。')
    name = body.filename
    if any(ord(c) < 32 or c in '\\/:"' for c in name) or name in {'.', '..'}:
        raise ValueError('文件名无法使用，请重命名后再选择。')
    suffix = PurePosixPath(name).suffix.lower()
    if suffix not in {'.txt', '.docx', '.pdf'}:
        raise ValueError('请选择 TXT、普通 DOCX 或 PDF 文件。')
    try:
        raw = base64.b64decode(body.content_base64, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError('文件内容不完整，请重新选择文件。') from None
    if not raw or len(raw) > (MAX_PDF_BYTES if suffix == '.pdf' else MAX_BYTES):
        raise ValueError('请选择不超过 4 MB 的 PDF，或不超过 300 KB 的 TXT、普通 DOCX。')
    if suffix == '.txt':
        try:
            text = raw.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')
        except UnicodeError:
            raise ValueError('文本不是 UTF-8 编码，请另存为 UTF-8 后重试。') from None
        rows = [(i, line) for i, line in enumerate(text.split('\n'), 1)]
    elif suffix == '.docx':
        rows = _docx(raw)
        text = '\n'.join(value for _, value in rows)
    else:
        # The text layer is authoritative only on pages without images.
        # Flagged pages use offline OCR of the complete visible page, then
        # require explicit page-by-page human review before saving.
        inspection = inspect_pdf(raw, max_pages=MAX_PDF_PAGES)
        ocr_pages = {page.page: page for page in ocr_pdf_pages(raw, inspection)} if inspection.needs_ocr_pages else {}
        page_text = [(page.page, ocr_pages[page.page].text if page.page in ocr_pages else page.text)
                     for page in inspection.pages]
        rows = [(page, value) for page, content in page_text for value in content.split('\n') if value]
        pdf_positions = [(page, line) for page, content in page_text
                         for line, value in enumerate(content.split('\n'), 1) if value]
        text = '\n'.join(value for _, value in rows)
    if not 15 <= len(text) <= 100_000 or any(ord(c) < 32 and c not in '\n\t' for c in text):
        raise ValueError('未读到可用正文或内容过长，请检查原件后重新导入。')
    if mode == "synthetic-only" and not text.startswith('【测试资料】'):
        raise ValueError('当前版本仅接收以【测试资料】开头的示例文档，请勿导入真实合同。')
    locators, start = [], 0
    for row_number, (index, value) in enumerate(rows):
        if suffix == '.docx':
            locator = {'part': 'word/document.xml', 'paragraph': index}
        elif suffix == '.pdf':
            page_number, line_number = pdf_positions[row_number]
            locator = {'part': 'pdf', 'page': page_number, 'line': line_number}
        else:
            locator = {'part': 'text', 'line': index}
        locator.update({'start': start, 'end': start + len(value)})
        locators.append(locator)
        start += len(value) + 1
    result = {'filename': name, 'format': suffix[1:], 'size': len(raw),
                 'sha256': sha256(raw).hexdigest(), 'text_sha256': sha256(text.encode('utf-8')).hexdigest(),
                 'text': text, 'locators': locators, 'page_numbers_available': suffix == '.pdf',
                 'message': ('正文已提取，请对照原件核对。段落位置不代表 Word 页码。' if suffix == '.docx'
                             else ('PDF 扫描页已在本机 OCR 转录，必须逐页对照原件核对；分数不是正确率。'
                                   if ocr_pages else 'PDF 可复制文字已提取，请对照原件逐页核对。') if suffix == '.pdf'
                             else '文本已读取，请对照原件核对。')}
    if suffix == '.pdf':
        result.update({'pdf_extraction': 'ocr' if ocr_pages else 'text', 'pdf_page_count': inspection.page_count,
                       'pdf_needs_ocr_pages': list(inspection.needs_ocr_pages),
                       'pdf_page_review': [{'page': page.page, 'min_score': page.min_score,
                                            'mean_score': page.mean_score, 'lines': page.lines}
                                           for page in ocr_pages.values()]})
        if ocr_pages:
            result['pdf_ocr_engine'] = 'RapidOCR 3.9.2 / PP-OCRv6 small / ONNX Runtime 1.23.2'
    return raw, result


class LegalDocumentIntake:
    def __init__(self, legal, auth, extract, *, mode="synthetic-only"):
        self.router = APIRouter(prefix='/api/legal/documents')
        PreviewBody = RealDocumentInput if mode == "production" else DocumentInput
        IntakeBody = RealDocumentIntake if mode == "production" else DocumentIntake

        @self.router.post('/preview', dependencies=[Depends(auth.write)])
        def preview(body: PreviewBody):
            _, result = parse_document(body, mode=mode)
            return result

        @self.router.post('/intake', dependencies=[Depends(auth.write)])
        def intake(body: IntakeBody):
            raw, parsed = parse_document(body, mode=mode)
            expected = parsed.get('pdf_needs_ocr_pages', [])
            if sorted(set(body.reviewed_ocr_pages)) != expected or len(body.reviewed_ocr_pages) != len(expected):
                pages = '、'.join(str(page) for page in expected)
                raise ValueError(f'请先对照原件核对 PDF 第 {pages} 页 OCR 转录，并逐页勾选后再保存。')
            previous = legal.store.get(body.previous_id) if body.previous_id else None
            if previous and previous['kind'] != 'contract':
                raise Conflict('请选择合同记录作为上一版，不要选择原件或提醒。')
            if previous and previous['data']['status'] not in {'active', 'completed'}:
                raise Conflict('请选择尚未被替代或归档的合同作为上一版。')
            context = intake_context(legal.store, previous, body.base_contract_id)
            source = {key: value for key, value in parsed.items() if key not in {'text', 'message'}}
            source['content_base64'] = base64.b64encode(raw).decode('ascii')
            if expected:
                source['ocr_reviewed_pages'] = expected
            data = {'status': 'draft', 'source': parsed['text'], 'source_sha256': parsed['text_sha256'],
                    'source_document': source, 'candidates': extract(parsed['text']), 'fields': None,
                    'previous_id': body.previous_id, 'previous_version': previous['version'] if previous else None,
                    'result': None, 'review': None, **context}
            # Original bytes and extracted text participate in one SQLite transaction
            # and in the existing legal export/restore; no orphaned file side effect.
            return legal.store.create('contract', data, body.key, dedupe=scoped_dedupe('document:' + parsed['sha256'], context))

        @self.router.get('/{object_id}/original', dependencies=[Depends(auth.read)])
        def original(object_id: str):
            record = legal.store.get(object_id)['data']
            source = record.get('source_document')
            if not source:
                raise HTTPException(404, '这条记录由粘贴文本建立，没有单独原件。')
            if source.get('pdf_extraction') == 'ocr':
                # OCR models may change after an upgrade. Verify the immutable
                # stored bytes/text hashes without re-running model inference.
                try:
                    raw = base64.b64decode(source['content_base64'], validate=True)
                except (ValueError, binascii.Error):
                    raise Conflict('原件校验未通过，请停止使用这份记录并检查备份。') from None
                checked = {'filename': source['filename'], 'sha256': sha256(raw).hexdigest(),
                           'text_sha256': sha256(record['source'].encode('utf-8')).hexdigest()}
            else:
                raw, checked = parse_document(PreviewBody(filename=source['filename'], content_base64=source['content_base64'], synthetic=mode == "synthetic-only"), mode=mode)
            if (checked['sha256'] != source['sha256'] or checked['text_sha256'] != source['text_sha256']
                or record['source_sha256'] != checked['text_sha256']
                or sha256(record['source'].encode('utf-8')).hexdigest() != checked['text_sha256']):
                raise Conflict('原件校验未通过，请停止使用这份记录并检查备份。')
            return Response(raw, media_type='application/octet-stream', headers={
                'Content-Disposition': "attachment; filename*=UTF-8''" + quote(checked['filename'], safe=''),
                'X-Content-SHA256': checked['sha256']})

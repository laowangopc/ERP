"""Bounded local original-file retention. This is validation, not OCR or AV."""
import base64
from hashlib import sha256
from io import BytesIO
from pathlib import PureWindowsPath
import re
import warnings
from zipfile import ZipFile, BadZipFile
from xml.etree import ElementTree

from core.store import Conflict
from core.pdf_extract import inspect_pdf

MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_CASE_BYTES = 128 * 1024 * 1024
MIME = {'.txt': 'text/plain; charset=utf-8', '.pdf': 'application/pdf',
        '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
        '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'}


def validate_file(filename, raw):
    if (not filename or len(filename) > 160 or filename != filename.strip() or
            filename.startswith('.') or filename.endswith('.') or
            re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', filename) or
            PureWindowsPath(filename).is_reserved()):
        raise ValueError('文件名不受支持，请使用不含路径或特殊符号的名称。')
    extension = PureWindowsPath(filename).suffix.lower()
    if extension not in MIME:
        raise ValueError('请上传文本、普通文档、图片或 PDF 原件。')
    if not raw or len(raw) > MAX_FILE_BYTES:
        raise ValueError('文件为空或超过八兆，请检查或拆分后上传。')
    if extension == '.txt':
        try:
            value = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            raise ValueError('文本编码无法读取，请另存为通用编码的文本后上传。') from None
        if any(ord(c) < 32 and c not in '\n\r\t' for c in value):
            raise ValueError('文本含不可读取的内容，请核对文件后上传。')
    elif extension == '.pdf':
        if not raw.startswith(b'%PDF-'):
            raise ValueError('文件不是有效的 PDF，请检查原件。')
        inspect_pdf(raw)
    elif extension in {'.png', '.jpg', '.jpeg'}:
        from PIL import Image
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error', Image.DecompressionBombWarning)
                with Image.open(BytesIO(raw)) as image:
                    if image.format != ('PNG' if extension == '.png' else 'JPEG') or image.width * image.height > 25_000_000:
                        raise ValueError()
                    image.verify()
        except Exception:
            raise ValueError('图片无法读取或尺寸过大，请检查后重新上传。') from None
    else:
        _docx(raw)
    return {'filename': filename, 'mime': MIME[extension], 'size': len(raw),
            'sha256': sha256(raw).hexdigest()}


def _docx(raw):
    try:
        with ZipFile(BytesIO(raw)) as archive:
            files = archive.infolist()
            names = [f.filename for f in files]
            if (len(files) > 256 or len(names) != len(set(names)) or
                    sum(f.file_size for f in files) > 32 * 1024 * 1024 or
                    not {'word/document.xml', '[Content_Types].xml'} <= set(names)):
                raise ValueError()
            roots = {}
            for file in files:
                name = file.filename.lower()
                if (file.flag_bits & 1 or file.file_size > 16 * 1024 * 1024 or
                        file.file_size > max(file.compress_size, 1) * 200 or
                        name.startswith('/') or '\\' in name or '..' in name.split('/') or
                        'vbaproject' in name or '/embeddings/' in name or '/activex/' in name):
                    raise ValueError()
                if name.endswith(('.xml', '.rels')):
                    content = archive.read(file)
                    # Reject DTDs in UTF-8 and UTF-16; do not expand user entities.
                    if b'<!doctype' in content.replace(b'\x00', b'').lower() or b'<!entity' in content.replace(b'\x00', b'').lower():
                        raise ValueError()
                    root = ElementTree.fromstring(content)
                    roots[file.filename] = root
                    if any(e.attrib.get('TargetMode', '').lower() == 'external' for e in root.iter()):
                        raise ValueError()
            content_root = roots['[Content_Types].xml']
            if content_root.tag != '{http://schemas.openxmlformats.org/package/2006/content-types}Types' or roots['word/document.xml'].tag != '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document':
                raise ValueError()
            if not any(e.attrib.get('PartName') == '/word/document.xml' and e.attrib.get('ContentType') == 'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml' for e in content_root):
                raise ValueError()
            if any('macroenabled' in e.attrib.get('ContentType', '').lower() for e in content_root):
                raise ValueError()
    except (BadZipFile, ValueError, ElementTree.ParseError, RuntimeError, OSError):
        raise ValueError('文档无法安全读取，请移除宏、外部链接或嵌入对象后上传普通文档。') from None


def unpack_attachment(row, case_id):
    data = row['data']
    try:
        raw = base64.b64decode(data['content_base64'], validate=True)
        if not 0 < len(raw) <= MAX_FILE_BYTES or data['size'] != len(raw) or sha256(raw).hexdigest() != data['sha256']:
            raise ValueError()
        if data['case_id'] != case_id:
            raise ValueError()
        metadata = {k: v for k, v in data.items() if k != 'content_base64'}
        return {'id': row['id'], **metadata}, raw
    except (KeyError, TypeError, ValueError):
        raise Conflict('原件完整性检查未通过，请保留记录并重新上传正确原件。') from None

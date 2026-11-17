import base64
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from core.document_intake import DocumentInput, parse_document
from core.pdf_extract import inspect_pdf
from core.store import Store

TEXT = '【测试资料】\n合同名称：测试办公合同\n对方：测试公司甲\n金额：200.00\n履约日期：2026-09-30\n履约事项：交付测试材料'
W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


def docx(text=TEXT, extra=None, inner=None):
    stream = BytesIO()
    with ZipFile(stream, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        archive.writestr('_rels/.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        paragraphs = ''.join('<w:p><w:r><w:t>' + line + '</w:t></w:r></w:p>' for line in text.split('\n'))
        archive.writestr('word/document.xml', f'<w:document xmlns:w="{W}"><w:body>{inner or paragraphs}</w:body></w:document>')
        for key, value in (extra or {}).items():
            archive.writestr(key, value)
    return stream.getvalue()


def payload(raw=None, filename='contract.docx', **kwargs):
    return {'filename': filename, 'content_base64': base64.b64encode(raw or docx()).decode(), 'synthetic': True, **kwargs}


def pdf_fixture(*texts):
    """Create an in-memory PDF fixture; an empty text is an image-only page."""
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    document = fitz.open()
    for text in texts:
        page = document.new_page()
        if text:
            page.insert_text((72, 72), text, fontname='china-s', fontsize=10)
    raw = document.tobytes()
    document.close()
    return raw


def scanned_pdf_fixture(text=TEXT, *, digital_footer=''):
    """Render real glyphs into an image-only page, not a mocked OCR result."""
    import pymupdf as fitz
    source = fitz.open()
    page = source.new_page()
    for index, line in enumerate(text.split('\n')):
        page.insert_text((72, 90 + index * 34), line, fontname='china-s', fontsize=17)
    image = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False).tobytes('png')
    source.close()
    output = fitz.open()
    page = output.new_page()
    page.insert_image(page.rect, stream=image)
    if digital_footer:
        page.insert_text((72, 790), digital_footer, fontname='china-s', fontsize=10)
    raw = output.tobytes(deflate=True)
    output.close()
    return raw


def test_docx_preview_preserves_paragraphs_and_does_not_save(client):
    before = client.get('/api/legal/records').json()
    response = client.post('/api/legal/documents/preview', json=payload())
    assert response.status_code == 200
    parsed = response.json()
    assert parsed['text'] == TEXT
    assert parsed['page_numbers_available'] is False
    for item in parsed['locators']:
        assert parsed['text'][item['start']:item['end']] == TEXT.split('\n')[item['paragraph'] - 1]
    assert client.get('/api/legal/records').json() == before


def test_pdf_inspection_classifies_text_and_scanned_pages_without_ocr():
    text_pdf = pdf_fixture('【测试资料】\n合同名称：PDF 合同')
    inspected = inspect_pdf(text_pdf)
    assert inspected.status == 'text'
    assert inspected.page_count == 1
    assert inspected.needs_ocr_pages == ()
    assert 'PDF 合同' in inspected.text

    mixed = inspect_pdf(pdf_fixture('【测试资料】\n第一页', ''))
    assert mixed.status == 'mixed'
    assert mixed.needs_ocr_pages == (2,)


def test_pdf_with_scanned_page_is_rejected_instead_of_silently_partial_import(client):
    raw = pdf_fixture('【测试资料】\n第一页', '')
    response = client.post('/api/legal/documents/preview', json=payload(raw, filename='contract.pdf'))
    assert response.status_code == 422
    assert '第 2 页' in response.json()['detail']


def test_scanned_pdf_offline_ocr_requires_page_review_and_preserves_original(client, monkeypatch):
    from core import local_pdf_ocr
    from rapidocr.utils.download_file import DownloadFile
    local_pdf_ocr._engine.cache_clear()
    monkeypatch.setattr(DownloadFile, '_make_http_request',
                        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('network OCR model download')))
    raw = scanned_pdf_fixture('【测试资料】\n合同名称：测试办公合同\n对方：测试公司甲\n金额：200.00')
    assert inspect_pdf(raw).status == 'scanned'
    response = client.post('/api/legal/documents/preview', json=payload(raw, filename='scan.pdf'))
    assert response.status_code == 200, response.text
    parsed = response.json()
    assert parsed['pdf_extraction'] == 'ocr'
    assert parsed['pdf_needs_ocr_pages'] == [1]
    assert parsed['pdf_page_review'][0]['lines'] >= 3
    assert '测试办公合同' in parsed['text']
    assert '200.00' in parsed['text']
    assert all(item['page'] == 1 for item in parsed['locators'])
    unreviewed = client.post('/api/legal/documents/intake', json=payload(raw, filename='scan.pdf', key='scan-unreviewed-001'))
    assert unreviewed.status_code == 422
    assert client.get('/api/legal/records').json() == []
    saved = client.post('/api/legal/documents/intake', json=payload(raw, filename='scan.pdf',
        key='scan-reviewed-001', reviewed_ocr_pages=[1]))
    assert saved.status_code == 200, saved.text
    row = saved.json()
    assert row['data']['status'] == 'draft'
    assert row['data']['source_document']['ocr_reviewed_pages'] == [1]
    monkeypatch.setattr(local_pdf_ocr, '_engine', lambda: (_ for _ in ()).throw(AssertionError('re-OCR on download')))
    original = client.get(f"/api/legal/documents/{row['id']}/original")
    assert original.status_code == 200 and original.content == raw


def test_mixed_pdf_ocr_does_not_treat_text_footer_as_complete_page(client):
    raw = scanned_pdf_fixture('【测试资料】\n合同名称：混合页合同\n金额：300.00', digital_footer='页脚：测试')
    assert inspect_pdf(raw).status == 'mixed'
    response = client.post('/api/legal/documents/preview', json=payload(raw, filename='mixed.pdf'))
    assert response.status_code == 200, response.text
    parsed = response.json()
    assert parsed['pdf_extraction'] == 'ocr'
    assert '混合页合同' in parsed['text']
    assert '300.00' in parsed['text']


def test_local_original_intake_review_archive_export_restore(client, tmp_path):
    raw = docx()
    # Retain this synthetic fixture in pytest's D: temp tree for browser QA.
    (tmp_path / 'test-contract.docx').write_bytes(raw)
    saved = client.post('/api/legal/documents/intake', json=payload(raw, key='docx-upload-001'))
    assert saved.status_code == 200
    row = saved.json()
    assert row['data']['status'] == 'draft'
    assert row['data']['candidates']['title']['value'] == '测试办公合同'
    again = client.post('/api/legal/documents/intake', json=payload(raw, key='docx-upload-001')).json()
    assert again['id'] == row['id']
    result = client.post(f"/api/legal/records/{row['id']}/confirm", json={
        'key': 'docx-confirm-001', 'version': row['version'], 'confirmed': True,
        'title': '测试办公合同', 'party': '测试公司甲', 'amount': '200.00',
        'due': '2026-09-30', 'obligation': '交付测试材料'})
    assert result.status_code == 200
    row = result.json()
    for action in ('complete', 'archive'):
        result = client.post(f"/api/legal/records/{row['id']}/{action}", json={
            'key': f'docx-{action}-001', 'version': row['version'], 'confirmed': True, 'note': '测试办理完成'})
        assert result.status_code == 200
        row = result.json()
    assert row['data']['status'] == 'archived'
    original = client.get(f"/api/legal/documents/{row['id']}/original")
    assert original.status_code == 200 and original.content == raw
    assert original.headers['x-content-sha256'] == sha256(raw).hexdigest()
    assert original.headers['content-disposition'].startswith('attachment;')
    target = Store(tmp_path / 'restored-legal', 'legal')
    target.restore_empty(client.get('/api/legal/export').json())
    restored = target.get(row['id'])['data']['source_document']
    assert base64.b64decode(restored['content_base64']) == raw


def test_utf8_bom_keeps_original_bytes_but_normalizes_extracted_lines(client):
    raw = b'\xef\xbb\xbf' + TEXT.replace('\n', '\r\n').encode()
    row = client.post('/api/legal/documents/intake', json=payload(raw, filename='测试.txt', key='txt-upload-001')).json()
    assert row['data']['source'] == TEXT
    assert client.get(f"/api/legal/documents/{row['id']}/original").content == raw


@pytest.mark.parametrize('extra', [
    {'../escape.xml': 'bad'}, {'word/vbaProject.bin': 'bad'},
    {'word/header1.xml': 'header'}, {'word/media/image.png': 'not-a-real-image'},
    {'word/comments.xml': 'comment'}, {'word/footnotes.xml': 'footnote'},
    {'word/_rels/settings.xml.rels': '<Relationships><Relationship TargetMode="External" Type="template" Target="https://example.invalid/template"/></Relationships>'},
])
def test_unsafe_or_partial_docx_is_rejected_without_records(client, extra):
    response = client.post('/api/legal/documents/intake', json=payload(docx(extra=extra), key='reject-unsafe-doc'))
    assert response.status_code == 422
    assert client.get('/api/legal/records').json() == []


@pytest.mark.parametrize('inner', [
    '<w:p><w:ins><w:r><w:t>tracked</w:t></w:r></w:ins></w:p>',
    '<w:p><w:r><w:instrText>INCLUDETEXT https://example.invalid</w:instrText></w:r></w:p>',
    '<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>hidden</w:t></w:r></w:p>',
    '<w:p><w:r><w:sym w:font="Wingdings" w:char="F0FE"/></w:r></w:p>',
])
def test_tracked_hidden_or_dynamic_text_is_not_silently_dropped(client, inner):
    assert client.post('/api/legal/documents/preview', json=payload(docx(inner=inner))).status_code == 422


@pytest.mark.parametrize('kwargs', [
    {'filename': '../contract.docx'}, {'filename': 'contract.pdf'},
    {'content_base64': 'not-base64'}, {'synthetic': False},
])
def test_invalid_metadata_fails_closed(client, kwargs):
    body = payload()
    body.update(kwargs)
    assert client.post('/api/legal/documents/preview', json=body).status_code == 422


def test_original_requires_session_and_cannot_be_read_with_tool_token(setup, client):
    c, app, root = setup
    row = client.post('/api/legal/documents/intake', json=payload(key='auth-test-doc')).json()
    token = client.post('/api/tools/token/legal').json()['token']
    client.post('/api/logout')
    assert client.get(f"/api/legal/documents/{row['id']}/original", headers={'Authorization': 'Bearer ' + token}).status_code == 401


def test_unmarked_real_text_and_unapproved_request_are_rejected(client):
    assert client.post('/api/legal/documents/intake', json=payload(b'real contract source', filename='real.txt', key='real-text-001')).status_code == 422
    assert client.post('/api/legal/documents/preview', json=payload(), headers={'X-CSRF-Token': ''}).status_code == 403


def test_xml_entity_and_overlong_files_fail_closed():
    from core.document_intake import _xml
    with pytest.raises(ValueError):
        _xml(b'<!DOCTYPE x [<!ENTITY x "secret">]><x>&x;</x>')
    with pytest.raises(ValueError):
        parse_document(DocumentInput(**payload(b'x' * 300_000, filename='large.txt')))


def test_table_paragraphs_keep_order_and_local_positions():
    inner = '<w:p><w:r><w:t>【测试资料】</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>合同名称：测试表格合同</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>金额：200.00</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
    _, parsed = parse_document(DocumentInput(**payload(docx(inner=inner))))
    assert parsed['text'] == '【测试资料】\n合同名称：测试表格合同\n金额：200.00'
    assert [item['paragraph'] for item in parsed['locators']] == [1, 2, 3]


def test_selectable_pdf_keeps_page_evidence_and_is_stored(client, tmp_path):
    raw = pdf_fixture(TEXT, '第二页附录\n  保留前后空格  ')
    (tmp_path / 'test-contract.pdf').write_bytes(raw)
    preview = client.post('/api/legal/documents/preview', json=payload(raw, filename='contract.pdf'))
    assert preview.status_code == 200
    parsed = preview.json()
    assert parsed['page_numbers_available'] is True
    assert any(item['part'] == 'pdf' and item['page'] == 1 for item in parsed['locators'])
    assert [(item['page'], item['line']) for item in parsed['locators']] == [(1, i) for i in range(1, 7)] + [(2, 1), (2, 2)]
    for locator, value in zip(parsed['locators'], parsed['text'].split('\n')):
        assert parsed['text'][locator['start']:locator['end']] == value
    assert '测试办公合同' in parsed['text']
    row = client.post('/api/legal/documents/intake', json=payload(raw, filename='contract.pdf', key='pdf-upload-001')).json()
    assert row['data']['source_document']['format'] == 'pdf'
    assert client.get(f"/api/legal/documents/{row['id']}/original").content == raw


def test_scanned_or_empty_pdf_is_not_misreported_as_extracted_text(client):
    raw = pdf_fixture('')
    response = client.post('/api/legal/documents/preview', json=payload(raw, filename='scan.pdf'))
    assert response.status_code == 422
    assert client.get('/api/legal/records').json() == []


def test_image_pdf_with_selectable_footer_cannot_silently_drop_image_text(client):
    import pymupdf as fitz
    with fitz.open(stream=pdf_fixture(TEXT), filetype='pdf') as document:
        pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 2, 2), False)
        pixmap.clear_with(255)
        document[0].insert_image(fitz.Rect(72, 200, 100, 230), pixmap=pixmap)
        raw = document.tobytes()
    assert inspect_pdf(raw).status == 'mixed'
    response = client.post('/api/legal/documents/intake', json=payload(raw, filename='mixed.pdf', key='mixed-pdf-reject'))
    assert response.status_code == 422
    assert '第 1 页' in response.json()['detail']
    assert client.get('/api/legal/records').json() == []


@pytest.mark.parametrize('variant', ['attachment', 'annotation', 'encrypted', 'over-page-limit'])
def test_unsupported_pdf_is_rejected_before_record_creation(client, variant):
    import pymupdf as fitz
    with fitz.open(stream=pdf_fixture(TEXT), filetype='pdf') as document:
        if variant == 'attachment':
            document.embfile_add('example.txt', b'embedded content')
        elif variant == 'annotation':
            document[0].add_text_annot((100, 200), 'Review note')
        elif variant == 'over-page-limit':
            for _ in range(64):
                document.new_page()
        kwargs = {'encryption': fitz.PDF_ENCRYPT_AES_256, 'owner_pw': 'test-owner', 'user_pw': 'test-user'} if variant == 'encrypted' else {}
        raw = document.tobytes(**kwargs)
    response = client.post('/api/legal/documents/intake', json=payload(raw, filename='unsupported.pdf', key='unsupported-pdf-001'))
    assert response.status_code == 422
    assert client.get('/api/legal/records').json() == []


def test_original_hash_mismatch_refuses_download(client, setup):
    _, app, _ = setup
    row = client.post('/api/legal/documents/intake', json=payload(key='tampered-original-001')).json()
    store = app.state.domains['legal'].store
    def corrupt(current, db):
        current['data']['source_document']['sha256'] = '0' * 64
        return current['data']
    store.change(row['id'], row['version'], 'test-corruption', 'test-corrupt-001', {}, corrupt)
    response = client.get(f"/api/legal/documents/{row['id']}/original")
    assert response.status_code == 409
    assert response.headers['content-type'].startswith('application/json')

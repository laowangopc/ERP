"""Local provisional receipt transcription; no provider, model or network calls."""
from dataclasses import asdict
from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO
import re

from core.pdf_extract import inspect_pdf
from core.local_pdf_ocr import ocr_pdf_pages, _engine, _INFERENCE_LOCK, MAX_RENDER_PIXELS

MAX_BYTES = 4_000_000
MAX_PAGES = 12


def preview_pdf_page(raw, page_number):
    """Bounded read-only raster preview; never embeds an active PDF document."""
    from core.pdf_extract import _fitz
    from math import ceil,isfinite
    if not 0<len(raw)<=MAX_BYTES or type(page_number) is not int:
        raise ValueError('原件预览未完成，请重新打开票据或下载原件。')
    inspection=inspect_pdf(raw,max_pages=MAX_PAGES)
    if not 1<=page_number<=inspection.page_count:
        raise ValueError('没有这一页，请重新打开票据。')
    fitz=_fitz()
    with fitz.open(stream=raw,filetype='pdf') as document:
        page=document.load_page(page_number-1);width,height=page.rect.width,page.rect.height
        if not all(isfinite(value) and value>0 for value in (width,height)):
            raise ValueError('原件页面尺寸无法预览，请下载原件核对。')
        scale=min(2.0,2000/max(width,height))
        if ceil(width*scale)*ceil(height*scale)>MAX_RENDER_PIXELS:
            raise ValueError('原件页面过大，请下载原件核对。')
        image=page.get_pixmap(matrix=fitz.Matrix(scale,scale),colorspace=fitz.csRGB,alpha=False)
        result=image.tobytes('png')
    if len(result)>8_000_000:raise ValueError('原件页面过大，请下载原件核对。')
    return result


def inspect_original(raw, filename):
    if (not filename or len(filename)>160 or filename.strip()!=filename or
            any(ord(c)<32 or c in '/\\:"' for c in filename)):
        raise ValueError('请使用不含路径的普通文件名。')
    if not 0<len(raw)<=MAX_BYTES:
        raise ValueError('请选择不超过 4 MB 的票据文件。')
    suffix=filename.rsplit('.',1)[-1].lower()
    if suffix=='pdf' and raw.startswith(b'%PDF-'):
        inspection=inspect_pdf(raw,max_pages=MAX_PAGES)
        return 'application/pdf',inspection.page_count
    if (suffix in {'jpg','jpeg'} and raw.startswith(b'\xff\xd8\xff')) or (suffix=='png' and raw.startswith(b'\x89PNG\r\n\x1a\n')):
        from PIL import Image
        try:
            with Image.open(BytesIO(raw)) as image:
                if image.format not in {'JPEG','PNG'} or getattr(image,'n_frames',1)!=1:
                    raise ValueError()
                if not 0<image.width*image.height<=MAX_RENDER_PIXELS:
                    raise ValueError()
                image.verify()
        except Exception:
            raise ValueError('图片无法读取、包含多帧或尺寸过大，请缩小后重试。') from None
        return 'image/png' if suffix=='png' else 'image/jpeg',1
    raise ValueError('请选择有效 PDF、JPG 或 PNG 票据原件。')


def suggest_fields(text):
    """Only unique explicitly labelled values; ambiguity remains empty."""
    fields={'schema_version':'receipt-fields/v1','document_kind':None,'expense_category_candidate':None,
        'issuer_name':None,'invoice_number':None,'issue_date':None,'currency':'CNY',
        'subtotal_fen':None,'tax_fen':None,'total_fen':None}
    patterns={
        'invoice_number':r'(?:发票号码|发票号|票据号码|票据编号|收据号码|收据编号)\s*[:：]?\s*([A-Za-z0-9-]{6,40})(?![A-Za-z0-9-])',
        'issuer_name':r'(?:销售方名称|销售方|开票单位|商户名称)\s*[:：]\s*([^\n\r]{2,160})',
        'issue_date':r'(?:开票日期|票据日期|日期)\s*[:：]?\s*(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)',
        'total_fen':r'(?:价税合计[（(]小写[）)]|价税合计|合计金额)\s*[:：]?\s*[¥￥]?\s*(\d{1,12}(?:,\d{3})*(?:\.\d{1,2})?)(?![\d.])',
        'subtotal_fen':r'(?:不含税金额|税前金额)\s*[:：]?\s*[¥￥]?\s*(\d{1,12}(?:\.\d{1,2})?)(?![\d.])',
        'tax_fen':r'(?:合计税额|税额)\s*[:：]?\s*[¥￥]?\s*(\d{1,12}(?:\.\d{1,2})?)(?![\d.])'}
    ambiguous=[]
    for field,pattern in patterns.items():
        values=set(re.findall(pattern,text))
        if len(values)>1:ambiguous.append(field)
        if len(values)!=1:continue
        value=next(iter(values)).strip()
        try:
            if field.endswith('_fen'):
                number=Decimal(value.replace(',',''))
                if not number.is_finite() or number<0 or number>Decimal('999999999999.99'):continue
                value=int(number*100)
            elif field=='issue_date':
                parts=re.split(r'[-/年月日]',value)
                value=date(*[int(x) for x in parts if x]).isoformat()
            fields[field]=value
        except (ValueError,InvalidOperation):continue
    # Type labels are also suggestions; no missing tax/subtotal is inferred.
    if '增值税专用发票' in text:fields['document_kind']='special_invoice_candidate'
    elif '发票' in text:fields['document_kind']='ordinary_invoice'
    return fields,ambiguous


def extract(raw,mime):
    pages=[]
    if mime=='application/pdf':
        inspection=inspect_pdf(raw,max_pages=MAX_PAGES)
        recognized={p.page:p for p in ocr_pdf_pages(raw,inspection)} if inspection.needs_ocr_pages else {}
        for page in inspection.pages:
            if page.page in recognized:
                pages.append({**asdict(recognized[page.page]),'method':'local-ocr'})
            else:pages.append({'page':page.page,'text':page.text,'method':'pdf-text'})
    else:
        # Validate dimensions before the OCR library decodes pixels.
        inspect_original(raw,'receipt.png' if mime=='image/png' else 'receipt.jpg')
        try:
            with _INFERENCE_LOCK:
                result=_engine()(raw)
        except ValueError:raise
        except Exception:raise ValueError('本机未能识别这张图片，请对照原图手动填写。') from None
        lines=[str(value).strip() for value in (result.txts or ())]
        if not lines or not all(lines):raise ValueError('图片未识别到文字，请对照原图手动填写。')
        pages=[{'page':1,'text':'\n'.join(lines),'method':'local-ocr'}]
    text='\n'.join(page['text'] for page in pages)
    if not 1<=len(text)<=100_000 or any(ord(c)<32 and c not in '\n\t' for c in text):
        raise ValueError('识别文字为空或过长，请对照原件手动填写。')
    fields,ambiguous=suggest_fields(text)
    return {'pages':pages,'fields':fields,'ambiguous':ambiguous,'requires_human_confirmation':True}

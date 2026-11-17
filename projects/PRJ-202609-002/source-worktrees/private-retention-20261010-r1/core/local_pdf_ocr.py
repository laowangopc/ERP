"""Offline, bounded OCR for PDF pages that lack a complete text layer.

RapidOCR's default configuration can download absent models. This adapter
instead verifies the three bundled models and passes explicit local paths.
OCR output is provisional text for human review, never a legal conclusion.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path
from threading import Lock

from core.pdf_extract import PdfInspection, _fitz


MAX_OCR_PAGES = 12
MAX_RENDER_PIXELS = 8_000_000
MODEL_HASHES = {
    'PP-OCRv6_det_small.onnx': '090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f',
    'ch_ppocr_mobile_v2.0_cls_mobile.onnx': 'e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c',
    'PP-OCRv6_rec_small.onnx': '6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884',
}
_INFERENCE_LOCK = Lock()


@dataclass(frozen=True)
class OcrPage:
    page: int
    text: str
    min_score: float
    mean_score: float
    lines: int


@lru_cache(maxsize=1)
def _engine():
    try:
        if version('rapidocr') != '3.9.2' or version('onnxruntime') != '1.23.2':
            raise ValueError('本地 OCR 组件版本不匹配，请按已验证版本部署。')
    except PackageNotFoundError:
        raise ValueError('缺少本地 OCR 组件，扫描 PDF 暂不能导入；请完成离线依赖部署。') from None
    spec = find_spec('rapidocr')
    if not spec or not spec.origin:
        raise ValueError('缺少本地 OCR 组件，扫描 PDF 暂不能导入。')
    root = Path(spec.origin).resolve().parent / 'models'
    paths = {name: root / name for name in MODEL_HASHES}
    for name, expected in MODEL_HASHES.items():
        model = paths[name]
        if not model.is_file() or sha256(model.read_bytes()).hexdigest() != expected:
            raise ValueError('本地 OCR 模型缺失或校验失败；已停止识别，未连接外部服务。')
    from rapidocr import RapidOCR
    try:
        return RapidOCR(params={
            'Det.model_path': str(paths['PP-OCRv6_det_small.onnx']),
            'Cls.model_path': str(paths['ch_ppocr_mobile_v2.0_cls_mobile.onnx']),
            'Rec.model_path': str(paths['PP-OCRv6_rec_small.onnx']),
            'Global.log_level': 'error',
            'EngineConfig.onnxruntime.intra_op_num_threads': 2,
            'EngineConfig.onnxruntime.inter_op_num_threads': 2,
        })
    except Exception:
        raise ValueError('本地 OCR 模型无法启动；请检查中心主机依赖。') from None


def ocr_pdf_pages(raw: bytes, inspection: PdfInspection) -> tuple[OcrPage, ...]:
    """OCR all visible content on each flagged page; fail closed if unreadable."""
    if len(inspection.needs_ocr_pages) > MAX_OCR_PAGES:
        raise ValueError(f'最多一次识别 {MAX_OCR_PAGES} 个扫描页，请拆分 PDF 后导入。')
    engine = _engine()
    fitz = _fitz()
    document = None
    try:
        document = fitz.open(stream=raw, filetype='pdf')
        result = []
        for number in inspection.needs_ocr_pages:
            page = document[number - 1]
            scale = 2.5  # 180 DPI; low-quality pages still require human review.
            width, height = int(page.rect.width * scale), int(page.rect.height * scale)
            if width <= 0 or height <= 0 or width * height > MAX_RENDER_PIXELS:
                raise ValueError(f'PDF 第 {number} 页尺寸过大，无法安全识别；请拆分或缩小页面。')
            image = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).tobytes('png')
            # RapidOCR mutates call parameters on a cached engine instance.
            with _INFERENCE_LOCK:
                recognized = engine(image)
            lines = [str(value).strip() for value in (recognized.txts or ())]
            scores = [float(score) for score in (recognized.scores or ())]
            if not lines or len(lines) != len(scores) or not all(lines):
                raise ValueError(f'PDF 第 {number} 页未识别到可用正文；请对照原件人工整理后导入。')
            text = '\n'.join(lines)
            if any(ord(char) < 32 and char not in '\n\t' for char in text):
                raise ValueError(f'PDF 第 {number} 页识别内容异常，请人工整理后导入。')
            result.append(OcrPage(number, text, round(min(scores), 4),
                                  round(sum(scores) / len(scores), 4), len(lines)))
        return tuple(result)
    except ValueError:
        raise
    except Exception:
        raise ValueError('本地 OCR 未能读取 PDF，未保存不完整正文；请人工整理后导入。') from None
    finally:
        if document is not None:
            document.close()

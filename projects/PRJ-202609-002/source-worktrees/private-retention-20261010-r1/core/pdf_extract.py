"""受控的本地 PDF 文字层检查。

该模块只读取 PDF 已存在的可复制文字层，不渲染页面、不执行嵌入内容、也不
调用 OCR 或云端模型。扫描页和混合页会带出明确的 ``needs_ocr_pages``，由上
层决定转入人工/OCR 队列；绝不把缺失的文字猜出来。
"""
from __future__ import annotations

from dataclasses import dataclass


MAX_PAGES = 64
MAX_TEXT_CHARS = 100_000


@dataclass(frozen=True)
class PdfPage:
    page: int
    text: str
    has_text: bool
    has_images: bool


@dataclass(frozen=True)
class PdfInspection:
    status: str
    page_count: int
    pages: tuple[PdfPage, ...]
    needs_ocr_pages: tuple[int, ...]

    @property
    def rows(self) -> list[tuple[int, str]]:
        return [(page.page, line) for page in self.pages for line in page.text.split("\n") if line]

    @property
    def text(self) -> str:
        return "\n".join(line for _, line in self.rows)


def _fitz():
    """Use the bundled PyMuPDF API, with the older compatibility fallback."""
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        try:
            import fitz  # type: ignore
        except ImportError:
            raise ValueError("当前运行环境缺少 PDF 文本组件，请先完成部署依赖检查。") from None
    return fitz


def inspect_pdf(raw: bytes, *, max_pages: int = MAX_PAGES) -> PdfInspection:
    """Inspect a PDF's text layer and classify pages as text/scanned/mixed.

    No page bytes are written to disk. Any page without selectable text is
    reported as requiring OCR. Callers must not treat ``rows`` as complete
    unless ``status == 'text'``.
    """
    if not raw:
        raise ValueError("PDF 文件内容为空，请重新选择文件。")
    fitz = _fitz()
    document = None
    try:
        document = fitz.open(stream=raw, filetype="pdf")
        if document.is_encrypted or document.page_count < 1 or document.page_count > max_pages:
            raise ValueError("PDF 页数或加密状态不受支持，请拆分或先解密后人工核对。")
        if document.embfile_names():
            raise ValueError("PDF 含嵌入文件，请先移除附件后再导入。")
        if document.get_ocgs():
            raise ValueError("PDF 含可选图层，请人工核对并另存为普通文字 PDF 后导入。")
        pages: list[PdfPage] = []
        ocr_pages: list[int] = []
        total = 0
        for page_number, page in enumerate(document, 1):
            if page.first_widget is not None or page.first_annot is not None:
                raise ValueError("PDF 含表单或批注，请先人工核对并合并到正文后导入。")
            value = page.get_text("text").replace("\r\n", "\n").replace("\r", "\n")
            if any(ord(c) < 32 and c not in "\n\t\f" for c in value):
                raise ValueError("PDF 含无法安全读取的控制字符，请改用文本导入。")
            value = value.strip("\n")
            has_text = bool(value.strip())
            # A scanned contract can have a selectable footer. Any displayed
            # image therefore requires review/OCR, even on a page with text.
            has_images = bool(page.get_image_info())
            if not has_text or has_images:
                ocr_pages.append(page_number)
            total += len(value)
            if total > MAX_TEXT_CHARS:
                raise ValueError("PDF 文字内容过多，请拆分后重新导入。")
            pages.append(PdfPage(page_number, value, has_text, has_images))
        status = "text" if not ocr_pages else "scanned" if not any(page.has_text for page in pages) else "mixed"
        return PdfInspection(status, len(pages), tuple(pages), tuple(ocr_pages))
    except ValueError:
        raise
    except Exception:
        raise ValueError("PDF 文件无法读取，请检查文件完整性或改用文本导入。") from None
    finally:
        if document is not None:
            document.close()

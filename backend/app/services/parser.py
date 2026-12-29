"""文档解析：PDF / DOCX / TXT → 纯文本 + 分段。

PDF 逐页判断：有文本层直接用，没有（或极少）就渲染成图片走 OCR，
因此「电子版 + 扫描附件」混合的招标文件也能完整解析。
抽取时保留页码，便于后续在标书中做「要求出处」溯源。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

SUPPORTED_SUFFIXES = {".pdf", ".docx", ".txt", ".md"}


@dataclass
class ParsedDoc:
    text: str
    page_count: int = 0
    pages: list[str] = field(default_factory=list)
    # 走过 OCR 的页码（从 1 开始）
    ocr_pages: list[int] = field(default_factory=list)
    # 既无文本层、OCR 又失败的页码 —— 这些页的内容等于丢失，必须告警
    blank_pages: list[int] = field(default_factory=list)

    @property
    def warning(self) -> str:
        """给业务人员看的识别缺口提示，空字符串表示无缺口。"""
        parts: list[str] = []
        if self.ocr_pages:
            parts.append(f"第 {_join_pages(self.ocr_pages[:20])} 页为扫描页，已通过 OCR 识别")
        if self.blank_pages:
            parts.append(
                f"第 {_join_pages(self.blank_pages[:20])} 页未能识别出文字，"
                "可能包含星号项或评分要求，请务必人工核对原文件"
            )
        return "；".join(parts)


def _join_pages(pages: list[int]) -> str:
    return "、".join(str(p) for p in pages)


class ParseError(RuntimeError):
    pass


def parse_document(path: str | Path) -> ParsedDoc:
    file_path = Path(path)
    if not file_path.exists():
        raise ParseError(f"文件不存在: {file_path}")

    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        return _parse_pdf(file_path)
    if suffix == ".docx":
        return _parse_docx(file_path)
    if suffix in {".txt", ".md"}:
        return _parse_text(file_path)

    raise ParseError(f"不支持的文件类型 {suffix}，仅支持 {sorted(SUPPORTED_SUFFIXES)}")


def _parse_pdf(path: Path) -> ParsedDoc:
    """逐页处理：有文本层直接用，没有就转图片走 OCR。

    真实的招标文件经常是「前几页电子版 + 中间夹扫描附件」的混合形态，
    所以必须逐页判断，不能整份文档一刀切。
    """
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 PyMuPDF，请安装 pymupdf") from exc

    from ..config import settings
    from .ocr import OCRError, get_provider

    provider = get_provider()
    pages: list[str] = []
    ocr_pages: list[int] = []
    blank_pages: list[int] = []

    with fitz.open(path) as doc:
        total = len(doc)
        scanned: list[int] = [
            idx for idx, page in enumerate(doc, start=1)
            if len(page.get_text("text").strip()) < settings.ocr_min_chars_per_page
        ]

        if scanned and provider is None:
            raise ParseError(
                f"检测到 {len(scanned)} 页扫描件（第 {_join_pages(scanned[:20])} 页），"
                "但 OCR 未启用。请安装 PaddleOCR（pip install -r backend/requirements-ocr.txt）"
                "或部署视觉模型后设置 OCR_PROVIDER=paddle|vlm。"
            )

        if len(scanned) > settings.ocr_max_pages:
            raise ParseError(
                f"需要 OCR 的页面有 {len(scanned)} 页，超过上限 OCR_MAX_PAGES={settings.ocr_max_pages}。"
                "请分批上传，或调高该配置后重试。"
            )

        for page_no, page in enumerate(doc, start=1):
            text = page.get_text("text")

            if len(text.strip()) >= settings.ocr_min_chars_per_page:
                pages.append(text)
                continue

            # 文本层为空或极少，判定为扫描页
            try:
                png = page.get_pixmap(dpi=settings.ocr_dpi).tobytes("png")
                ocr_text = provider.recognize(png, page_no)
            except OCRError as exc:
                logger.warning("第 %s/%s 页 OCR 失败: %s", page_no, total, exc)
                ocr_text = ""

            if ocr_text.strip():
                ocr_pages.append(page_no)
                pages.append(ocr_text)
            else:
                blank_pages.append(page_no)
                pages.append("")

    text = "\n\n".join(p for p in pages if p.strip())
    if not text.strip():
        raise ParseError(
            "PDF 未提取到任何文本。若为扫描件，请确认 OCR 提供方可用后重试。"
        )

    if ocr_pages:
        logger.info("招标文件 OCR 完成，识别页数 %s", len(ocr_pages))
    if blank_pages:
        logger.warning("以下页面未能识别出文字，可能丢失内容: %s", blank_pages)

    return ParsedDoc(
        text=text,
        page_count=len(pages),
        pages=pages,
        ocr_pages=ocr_pages,
        blank_pages=blank_pages,
    )


def _parse_docx(path: Path) -> ParsedDoc:
    try:
        from docx import Document
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 python-docx") from exc

    doc = Document(str(path))
    blocks: list[str] = []

    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style = (para.style.name or "").lower()
        if "heading" in style or style.startswith("标题"):
            blocks.append(f"\n## {text}")
        else:
            blocks.append(text)

    # 表格转成 Markdown，评分表、资格要求表大量存在于表格中
    for table in doc.tables:
        rows: list[str] = []
        for row in table.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            if any(cells):
                rows.append("| " + " | ".join(cells) + " |")
        if rows:
            blocks.append("\n" + "\n".join(rows))

    text = "\n".join(blocks).strip()
    if not text:
        raise ParseError(
            "DOCX 未提取到文字。若正文全部是扫描图片，请先转成 PDF 再上传以启用 OCR。"
        )
    return ParsedDoc(text=text, page_count=1, pages=[text])


def _parse_text(path: Path) -> ParsedDoc:
    text = path.read_text(encoding="utf-8", errors="ignore").strip()
    if not text:
        raise ParseError("文本文件为空")
    return ParsedDoc(text=text, page_count=1, pages=[text])


# --------------------------------------------------------------------------
# 切片
# --------------------------------------------------------------------------
def split_text(text: str, chunk_size: int, overlap: int) -> list[str]:
    """按段落边界切片，尽量不在句子中间断开。"""
    text = text.strip()
    if not text:
        return []
    if len(text) <= chunk_size:
        return [text]

    paragraphs = [p.strip() for p in text.split("\n") if p.strip()]
    chunks: list[str] = []
    buffer = ""

    for para in paragraphs:
        # 超长段落先硬切
        while len(para) > chunk_size:
            if buffer:
                chunks.append(buffer)
                buffer = ""
            chunks.append(para[:chunk_size])
            para = para[chunk_size - overlap :]

        if len(buffer) + len(para) + 1 <= chunk_size:
            buffer = f"{buffer}\n{para}" if buffer else para
        else:
            if buffer:
                chunks.append(buffer)
            # 带上一点上文作为重叠，保住语义连贯
            tail = buffer[-overlap:] if buffer else ""
            buffer = f"{tail}\n{para}".strip() if tail else para

    if buffer:
        chunks.append(buffer)

    return [c for c in chunks if c.strip()]


def window_text(text: str, window: int) -> list[str]:
    """把超长招标文件按窗口切分，用于分窗抽取后合并。"""
    if len(text) <= window:
        return [text]

    windows: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + window, len(text))
        if end < len(text):
            # 尽量在换行处断开
            brk = text.rfind("\n", start + window // 2, end)
            if brk > start:
                end = brk
        windows.append(text[start:end])
        start = end
    return windows

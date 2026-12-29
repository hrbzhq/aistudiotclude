"""文档解析：PDF / DOCX / TXT → 纯文本 + 分段。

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
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 PyMuPDF，请安装 pymupdf") from exc

    pages: list[str] = []
    with fitz.open(path) as doc:
        for page in doc:
            pages.append(page.get_text("text"))

    text = "\n\n".join(p for p in pages if p)
    if not text.strip():
        raise ParseError(
            "PDF 未提取到文本，可能是扫描件。请先做 OCR（如 PaddleOCR / MinerU）后再上传。"
        )
    return ParsedDoc(text=text, page_count=len(pages), pages=pages)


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
        raise ParseError("DOCX 未提取到内容")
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

"""文档解析：PDF / DOCX / TXT → 纯文本 + 分段。

PDF 逐页判断：有文本层直接用，没有（或极少）就渲染成图片走 OCR，
因此「电子版 + 扫描附件」混合的招标文件也能完整解析。

两处针对性处理，都是为了不让「废标条款」在解析阶段就丢掉：
- **表格还原**：PDF 表格默认会被抽成单列，行列表头与★标记分离，
  导致「技术参数表里标注★的条款」整类要求消失。这里用版面检测把表格
  还原成 Markdown，行列关系与★标记都保留。
- **跨页合并**：一句话被分页切断时（上一页以「，」结尾、下一页接着写），
  直接拼回同一句，避免出现「条件在上一页、否决结论在下一页」的残句。
"""

from __future__ import annotations

import logging
import re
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


# --------------------------------------------------------------------------
# 表格与跨页：两个都会让「星号项」在解析阶段凭空消失的问题
# --------------------------------------------------------------------------
def _clean_cell(value: object) -> str:
    text = "" if value is None else str(value)
    return re.sub(r"\s+", " ", text).strip()


def _table_to_markdown(rows: list[list]) -> str:
    """二维单元格 → Markdown 表格；无有效行列时返回空串。"""
    cleaned: list[list[str]] = []
    for row in rows:
        cells = [_clean_cell(cell) for cell in row]
        if any(cells):
            cleaned.append(cells)

    if len(cleaned) < 2:
        return ""
    width = max(len(row) for row in cleaned)
    if width < 2:
        return ""

    lines = []
    for idx, row in enumerate(cleaned):
        padded = row + [""] * (width - len(row))
        lines.append("| " + " | ".join(padded) + " |")
        if idx == 0:
            lines.append("|" + " --- |" * width)
    return "\n".join(lines)


# 下一页若以这些开头，说明是新章节/新表格，即便上一页没写句号也不拼接
_NEW_BLOCK = re.compile(r"^(第[一二三四五六七八九十]+[章节]|附件|附表|表\s*\d|##)")
# 章节标题行（不带 # 前缀也能认出来）
_HEADING_TEXT = re.compile(r"^第[一二三四五六七八九十]+[章节][^\n]{0,40}$")

# 表头常见词，用于判断「被切开的第二段是不是重复了表头」
_TABLE_HEADER_WORDS = (
    "序号", "名称", "数量", "单价", "金额", "单位", "编号", "规格", "型号",
    "参数", "要求", "条款", "标准", "分值", "项目", "备注", "内容", "说明", "类别", "等级",
)


def _is_heading_line(text: str) -> bool:
    return bool(_HEADING_TEXT.match(text.strip().lstrip("# ").strip()))


def _is_table_line(line: str) -> bool:
    stripped = line.strip()
    return len(stripped) > 2 and stripped.startswith("|") and stripped.endswith("|")


def _cells_of(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(set(cell) <= set("-: ") for cell in cells)


def _looks_like_header(cells: list[str]) -> bool:
    hits = sum(1 for cell in cells if any(word in cell for word in _TABLE_HEADER_WORDS))
    return hits >= max(2, len(cells) // 2)


def _merge_split_tables(text: str) -> str:
    """把跨页被切断的表格接回一张。

    一页装不下的大表会被版面检测切成两张：前一张带表头，后一张直接是数据行。
    不接回去，后半段的「★实质性」就失去了列语义，抽取时会整段丢掉。

    只在三件事同时成立时才合并，避免把两张独立的表误并成一张：
    1. 中间只隔空行（跨页产生），没有任何正文
    2. 两段列数相同
    3. 后一段要么是纯数据行，要么重复了表头（重复的表头与分隔行丢弃）
    """
    lines = text.split("\n")
    blocks: list[tuple[int, int]] = []
    index = 0
    while index < len(lines):
        if _is_table_line(lines[index]):
            start = index
            while index < len(lines) and _is_table_line(lines[index]):
                index += 1
            blocks.append((start, index - 1))
        else:
            index += 1

    if len(blocks) < 2:
        return text

    drop: set[int] = set()

    for idx in range(len(blocks) - 1):
        start1, end1 = blocks[idx]
        start2, end2 = blocks[idx + 1]
        if any(lines[i].strip() for i in range(end1 + 1, start2)):
            continue  # 表和表之间有正文，是两张表
        if len(_cells_of(lines[start1])) != len(_cells_of(lines[start2])):
            continue  # 列数不同，不是同一张表
        if drop & set(range(start2, end2 + 1)):
            continue  # 已被并进前一张

        header_end = start2 - 1
        if start2 + 1 <= end2 and _is_separator_row(_cells_of(lines[start2 + 1])):
            if _looks_like_header(_cells_of(lines[start2])):
                header_end = start2 + 1  # 重复表头 + 分隔行，丢弃
        drop.update(range(start2, header_end + 1))
        drop.update(range(end1 + 1, start2))  # 中间的空行也去掉，让表格连成一张

    if not drop:
        return text
    return "\n".join(line for i, line in enumerate(lines) if i not in drop)


def _fuse_pages(pages: list[str]) -> str:
    """把被分页/分节切断的句子拼回去。

    只处理明确的断句：上一段末尾是「，、；」等未完结标点，
    且下一段既不是新章节标题，也不是表格。PDF 跨页与 DOCX 段内分页
    都会造成这种残句，两条链路共用同一套规则。
    """
    out = ""
    for raw in pages:
        chunk = raw.strip()
        if not chunk:
            continue
        if not out:
            out = chunk
            continue

        tail = out.rstrip()
        head = chunk.lstrip("# ").strip()
        last_line = tail.splitlines()[-1].strip() if tail else ""
        if (
            tail
            and tail[-1] not in "。！？：|"
            and not chunk.startswith(("|", "#"))
            and not last_line.startswith("#")
            and not _is_heading_line(last_line)
            and not _is_heading_line(chunk)
            and not _NEW_BLOCK.match(head)
        ):
            out = tail + chunk
        else:
            out = tail + "\n\n" + chunk
    return out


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


def _pdf_page_text(page) -> str:
    """单页文本：表格还原成 Markdown，其余文本按纵向位置合并。

    `page.get_text()` 会把表格拍平成单列（表头、单元格、★标记各自成行），
    行与列的对应关系一旦丢失，「技术参数表里标注★的条款」这类要求就无法被抽取。
    这里用版面检测把表格区域替换成 Markdown，其余文本仍按原来的阅读顺序。
    """
    try:
        import fitz
    except ImportError:  # pragma: no cover
        return page.get_text("text")

    try:
        tables = list(page.find_tables().tables or [])
    except Exception as exc:  # 版面检测失败不影响正文
        logger.debug("表格检测失败，退回纯文本: %s", exc)
        tables = []

    usable: list[tuple[object, str]] = []
    for table in tables:
        try:
            markdown = _table_to_markdown(table.extract())
        except Exception as exc:  # pragma: no cover
            logger.debug("表格还原失败，按普通文本处理: %s", exc)
            markdown = ""
        if markdown:
            usable.append((table, markdown))

    if not usable:
        return page.get_text("text")

    boxes = [fitz.Rect(table.bbox) for table, _ in usable]
    items: list[tuple[float, float, str]] = []

    for block in page.get_text("blocks"):
        x0, y0, x1, y1, body = block[0], block[1], block[2], block[3], block[4]
        if len(block) > 6 and block[6] != 0:  # 图片块
            continue
        if not str(body).strip():
            continue
        center = fitz.Point((x0 + x1) / 2, (y0 + y1) / 2)
        if any(box.contains(center) for box in boxes):
            continue  # 表格内部的单元格，已由 Markdown 版本接管
        items.append((y0, x0, str(body).strip()))

    for table, markdown in usable:
        items.append((table.bbox[1], table.bbox[0], markdown))

    items.sort(key=lambda item: (round(item[0], 1), item[1]))
    return "\n".join(item[2] for item in items)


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
            ratio = len(scanned) / max(total, 1)
            if ratio > settings.ocr_max_scanned_ratio:
                raise ParseError(
                    f"检测到 {len(scanned)}/{total} 页为扫描件（占 {ratio:.0%}），"
                    f"超过无 OCR 时允许降级解析的比例 OCR_MAX_SCANNED_RATIO="
                    f"{settings.ocr_max_scanned_ratio:.0%}。请安装 PaddleOCR"
                    "（pip install -r backend/requirements-ocr.txt）或部署视觉模型后"
                    "设置 OCR_PROVIDER=paddle|vlm。"
                )
            # 少量扫描页（盖章页、签字页、图纸）不该拖垮整份文件：跳过并明确记录缺页
            logger.warning(
                "第 %s 页为扫描页且 OCR 未启用，已跳过；请人工核对这些页面的内容",
                _join_pages(scanned),
            )

        if provider is not None and len(scanned) > settings.ocr_max_pages:
            raise ParseError(
                f"需要 OCR 的页面有 {len(scanned)} 页，超过上限 OCR_MAX_PAGES={settings.ocr_max_pages}。"
                "请分批上传，或调高该配置后重试。"
            )

        for page_no, page in enumerate(doc, start=1):
            text = page.get_text("text")

            if len(text.strip()) >= settings.ocr_min_chars_per_page:
                pages.append(_pdf_page_text(page))
                continue

            if provider is None:
                blank_pages.append(page_no)
                pages.append("")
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

    text = _merge_split_tables(_fuse_pages(pages))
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
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 python-docx") from exc

    doc = Document(str(path))
    blocks: list[str] = []

    # 按文档流顺序遍历：段落与表格交替出现，表格不能统一挪到文末，
    # 否则「表 5-1 后面的那句报价要求」会被排到表格之前，语义顺序全乱。
    for item in doc.iter_inner_content():
        if isinstance(item, Paragraph):
            text = item.text.strip()
            if not text:
                continue
            style = (item.style.name or "").lower()
            if "heading" in style or style.startswith("标题"):
                blocks.append(f"\n## {text}")
            else:
                blocks.append(text)
        elif isinstance(item, Table):
            rows = [[cell.text for cell in row.cells] for row in item.rows]
            markdown = _table_to_markdown(rows)
            if markdown:
                blocks.append("\n" + markdown)

    text = _merge_split_tables(_fuse_pages(blocks))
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

"""标书 Word 导出。

职责拆成两半：
- 本模块负责把章节渲染成「正文文档」（标题层级 + 公文版式）
- 外壳（封面、页眉页脚、目录、固定格式页）交给 template.py 用企业模板渲染

这样企业换模板不用改代码，导出件的外观完全由模板决定。
"""

from __future__ import annotations

import logging
import re
import unicodedata
import uuid
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Emu, Pt

from ..config import settings
from ..models import BidProject
from ..schemas import TenderExtraction
from . import export_plan
from . import template as template_service

logger = logging.getLogger(__name__)

BODY_FONT_CN = "宋体"
HEADING_FONT_CN = "黑体"
LATIN_FONT = "Times New Roman"

PLACEHOLDER_PATTERN = re.compile(r"【待补充[^】]*】")


def export_bid_document(
    project: BidProject,
    extraction: TenderExtraction,
    *,
    bidder_name: str = "",
    template_path: str | Path | None = None,
    tender_text: str = "",
    auto_filter: bool = True,
) -> Path:
    """按模板生成 .docx 并返回文件路径。template_path 为空时用内置默认模板。

    auto_filter 打开时按招标特征裁剪章节（见 services/export_plan.py），
    被省掉的章节仍留在项目里，只是不进本次导出件。
    """
    if not project.sections:
        raise ValueError("标书还没有章节，无法导出")

    chosen = Path(template_path) if template_path else template_service.ensure_default_template()
    if not chosen.exists():
        raise FileNotFoundError(f"模板文件不存在: {chosen}")

    plan = export_plan.build_plan(project, tender_text, enabled=auto_filter)
    included = set(plan["included_ids"])
    if plan["hidden"]:
        logger.info(
            "按招标特征省略 %s 个章节: %s",
            len(plan["hidden"]),
            "、".join(row["title"] for row in plan["hidden"]),
        )

    body_doc = build_body_document(project, included)
    context = template_service.build_context(project, extraction, bidder_name, included)

    settings.export_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^\w\u4e00-\u9fa5-]+", "_", project.name)[:60] or "bid"
    target = settings.export_dir / f"{safe_name}_{uuid.uuid4().hex[:6]}.docx"

    template_service.render(chosen, target, context, body_doc)
    logger.info(
        "标书已导出: %s（模板 %s，%s/%s 章）",
        target,
        chosen.name,
        len(included),
        len(project.sections),
    )
    return target


def build_body_document(project: BidProject, included_ids: set[int] | None = None) -> Document:
    """把章节渲染成独立正文文档，导出时整体注入模板的正文位置。"""
    doc = Document()
    for section in project.sections:
        if included_ids is not None and section.id not in included_ids:
            continue
        if not (section.title or "").strip() and not (section.content or "").strip():
            continue
        level = 1 if section.level <= 1 else 2
        _add_heading(doc, section.title, level)
        _add_body(doc, section.content, section.title)
    return doc


def _set_font(run, size: Pt, *, bold: bool = False, cn_font: str = BODY_FONT_CN) -> None:
    run.font.size = size
    run.font.bold = bold
    run.font.name = LATIN_FONT
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), cn_font)
    rfonts.set(qn("w:ascii"), LATIN_FONT)
    rfonts.set(qn("w:hAnsi"), LATIN_FONT)


def _add_heading(doc: Document, title: str, level: int) -> None:
    heading = doc.add_heading(level=level)
    run = heading.add_run(title or "")
    _set_font(run, Pt(16) if level == 1 else Pt(14), bold=True, cn_font=HEADING_FONT_CN)
    heading.paragraph_format.space_before = Pt(12)
    heading.paragraph_format.space_after = Pt(6)


def _add_body(doc: Document, content: str, section_title: str) -> None:
    """把章节正文写进文档：普通行按公文段落排，Markdown 表格转成真表格。

    模型写「投标报价明细」「业绩一览表」这类章节时给的是 Markdown 表格，
    逐行输出会变成一排竖线文本，表格信息（列与列的对应关系）就丢了。
    这里认标准三件套（表头行 + 分隔行 + 数据行），其余含竖线的行照旧当正文。
    """
    text = (content or "").strip()
    if not text:
        para = doc.add_paragraph()
        _set_font(para.add_run("【本章内容待生成】"), Pt(12))
        return

    lines = text.split("\n")
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line:
            index += 1
            continue

        if _is_table_start(lines, index):
            block, index = _collect_table(lines, index)
            _add_md_table(doc, block)
            continue

        # 模型偶尔会重复章节标题，去掉避免重复
        if line.strip("# 　") == (section_title or "").strip():
            index += 1
            continue

        para = doc.add_paragraph()
        para.paragraph_format.first_line_indent = Pt(24)
        para.paragraph_format.line_spacing = 1.5
        para.paragraph_format.space_after = Pt(6)
        # 待补充占位加粗标出，便于交付前统一扫查
        _add_runs(para, line, Pt(12))
        index += 1


def _add_runs(paragraph, text: str, size: Pt, *, bold: bool = False) -> None:
    """写一段文字，其中的【待补充】片段自动加粗。"""
    cursor = 0
    for match in PLACEHOLDER_PATTERN.finditer(text):
        if match.start() > cursor:
            _set_font(paragraph.add_run(text[cursor : match.start()]), size, bold=bold)
        _set_font(paragraph.add_run(match.group(0)), size, bold=True)
        cursor = match.end()
    if cursor < len(text):
        _set_font(paragraph.add_run(text[cursor:]), size, bold=bold)


# --------------------------------------------------------------------------
# Markdown 表格 → Word 表格
# --------------------------------------------------------------------------
def _split_cells(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_table_row(line: str) -> bool:
    return line.startswith("|") and line.count("|") >= 2


def _is_table_sep(line: str) -> bool:
    """分隔行：「| --- | :---: |」；没有它就不认表格，避免把竖线当表格线。"""
    if "|" not in line or "-" not in line:
        return False
    cells = [cell.replace(" ", "") for cell in _split_cells(line)]
    return bool(cells) and all(re.fullmatch(r":?-{1,}:?", cell) for cell in cells)


def _is_table_start(lines: list[str], index: int) -> bool:
    if index + 1 >= len(lines):
        return False
    return _is_table_row(lines[index].strip()) and _is_table_sep(lines[index + 1].strip())


def _collect_table(lines: list[str], start: int) -> tuple[list[str], int]:
    block: list[str] = []
    index = start
    while index < len(lines) and _is_table_row(lines[index].strip()):
        block.append(lines[index].strip())
        index += 1
    return block, index


def _cell_align(spec: str):
    spec = spec.strip()
    left, right = spec.startswith(":"), spec.endswith(":")
    if left and right:
        return WD_ALIGN_PARAGRAPH.CENTER
    if right:
        return WD_ALIGN_PARAGRAPH.RIGHT
    return WD_ALIGN_PARAGRAPH.LEFT


def _set_table_borders(table) -> None:
    """自己画框线，不依赖模板里有没有 Table Grid 样式。

    正文元素是直接搬进企业模板的，body 文档里的表格样式名到了主文档不一定存在，
    样式引用会静默失效、表格变成无框线的裸格子。
    """
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        element = OxmlElement(f"w:{edge}")
        element.set(qn("w:val"), "single")
        element.set(qn("w:sz"), "4")
        element.set(qn("w:space"), "0")
        element.set(qn("w:color"), "000000")
        borders.append(element)
    table._tbl.tblPr.insert_element_before(
        borders,
        "w:shd",
        "w:tblLayout",
        "w:tblCellMar",
        "w:tblLook",
        "w:tblCaption",
        "w:tblDescription",
    )


def _fill_cell(cell, text: str, *, bold: bool, align) -> None:
    para = cell.paragraphs[0]
    para.alignment = align
    fmt = para.paragraph_format
    fmt.first_line_indent = Pt(0)
    fmt.space_before = Pt(0)
    fmt.space_after = Pt(0)
    fmt.line_spacing = 1.0
    _add_runs(para, text, Pt(10.5), bold=bold)


def _add_md_table(doc: Document, block: list[str]) -> None:
    header = _split_cells(block[0])
    aligns = [_cell_align(spec) for spec in _split_cells(block[1])]
    rows = [_split_cells(line) for line in block[2:]]
    cols = max([len(header), *(len(row) for row in rows)])

    table = doc.add_table(rows=1 + len(rows), cols=cols)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(table)

    # 长表格跨页时表头要重复，否则第二页的列对不上
    header_row = table.rows[0]
    header_row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))

    for col in range(cols):
        _fill_cell(
            table.cell(0, col),
            header[col] if col < len(header) else "",
            bold=True,
            align=WD_ALIGN_PARAGRAPH.CENTER,
        )
    for row_index, row in enumerate(rows, start=1):
        for col in range(cols):
            _fill_cell(
                table.cell(row_index, col),
                row[col] if col < len(row) else "",
                bold=False,
                align=aligns[col] if col < len(aligns) else WD_ALIGN_PARAGRAPH.LEFT,
            )

    _apply_column_widths(table, [header, *rows], cols, _usable_width(doc))

    # 表格紧贴下一段会很挤，留一个空段落收口
    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_after = Pt(6)


def _display_width(text: str) -> int:
    """按排版宽度估算字数：汉字/全角算 2，半角算 1。"""
    return sum(
        2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in (text or "")
    )


def _usable_width(doc: Document) -> int:
    section = doc.sections[0]
    return int(section.page_width - section.left_margin - section.right_margin)


def _column_widths(rows: list[list[str]], cols: int, total: int) -> list[int]:
    """按内容长度分配列宽，返回每列宽度（EMU）。

    均分列宽时，「序号」这种两字列和「评分标准」那种整段文字的列一样宽，
    前者浪费半页、后者被挤成一条竖缝。这里按内容长度定权重，再给每列留最小宽度，
    避免某一列被压成看不见的窄条。
    """
    weights: list[float] = []
    for col in range(cols):
        lengths = sorted(_display_width(row[col]) for row in rows if col < len(row))
        if not lengths:
            lengths = [4]
        # 取 75 分位而不是最大值：偶有一行超长的说明文字不该把整列撑掉半页
        p75 = lengths[min(len(lengths) - 1, int(len(lengths) * 0.75))]
        weights.append(max(4.0, p75 + 2.0))

    min_width = int(Cm(1.2))
    if total <= min_width * cols:
        return [total // cols] * cols

    spare = total - min_width * cols
    weight_sum = sum(weights)
    widths = [min_width + int(spare * weight / weight_sum) for weight in weights]
    widths[-1] += total - sum(widths)  # 取整误差补给最后一列，保证总宽齐平
    return widths


def _apply_column_widths(
    table, rows: list[list[str]], cols: int, total: int
) -> None:
    """写死列宽：autofit 必须关掉，否则 Word 会按自己的算法重算回去。"""
    widths = _column_widths(rows, cols, total)
    table.autofit = False
    for col, width in enumerate(widths):
        table.columns[col].width = Emu(width)
        for row in table.rows:
            row.cells[col].width = Emu(width)


def count_pending_placeholders(project: BidProject) -> int:
    """统计未填的占位数量，交付前必须先清零。"""
    return sum(len(PLACEHOLDER_PATTERN.findall(s.content or "")) for s in project.sections)


__all__ = [
    "PLACEHOLDER_PATTERN",
    "build_body_document",
    "count_pending_placeholders",
    "export_bid_document",
]

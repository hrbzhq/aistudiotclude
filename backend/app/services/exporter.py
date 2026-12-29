"""Word 导出：把标书章节渲染成符合公文规范的 .docx。

实现要点：
- 中文正文用宋体、小四、1.5 倍行距；标题用黑体
- 一级/二级标题映射到 Word 的 Heading 1 / Heading 2，便于自动生成目录
- 插入 TOC 域代码，用户打开后按 F9 即可生成带页码的目录
- 页脚居中页码
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import date
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from ..config import settings
from ..models import BidProject
from ..schemas import TenderExtraction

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
) -> Path:
    """生成 .docx 并返回文件路径。"""
    doc = Document()
    _setup_page(doc)
    _setup_styles(doc)

    _add_cover(doc, project, extraction, bidder_name)
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    _add_toc(doc)
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    for section in project.sections:
        if section.level <= 1:
            _add_heading(doc, section.title, 1)
        else:
            _add_heading(doc, section.title, 2)
        _add_body(doc, section.content, section.title)

    _add_page_number_footer(doc)

    settings.export_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^\w\u4e00-\u9fa5-]+", "_", project.name)[:60] or "bid"
    target = settings.export_dir / f"{safe_name}_{uuid.uuid4().hex[:6]}.docx"
    doc.save(str(target))
    logger.info("标书已导出: %s", target)
    return target


# --------------------------------------------------------------------------
# 版式
# --------------------------------------------------------------------------
def _setup_page(doc: Document) -> None:
    for section in doc.sections:
        section.top_margin = Cm(2.54)
        section.bottom_margin = Cm(2.54)
        section.left_margin = Cm(3.17)
        section.right_margin = Cm(3.17)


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


def _setup_styles(doc: Document) -> None:
    normal = doc.styles["Normal"]
    normal.font.name = LATIN_FONT
    normal.font.size = Pt(12)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), BODY_FONT_CN)
    normal.paragraph_format.line_spacing = 1.5

    for level, size in ((1, Pt(16)), (2, Pt(14))):
        style = doc.styles[f"Heading {level}"]
        style.font.name = LATIN_FONT
        style.font.size = size
        style.font.bold = True
        style.element.rPr.rFonts.set(qn("w:eastAsia"), HEADING_FONT_CN)


def _add_cover(
    doc: Document,
    project: BidProject,
    extraction: TenderExtraction,
    bidder_name: str,
) -> None:
    for _ in range(4):
        doc.add_paragraph()

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = title.add_run(extraction.project_name or project.name)
    _set_font(run, Pt(26), bold=True, cn_font=HEADING_FONT_CN)

    subtitle = doc.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sub_run = subtitle.add_run("投 标 文 件")
    _set_font(sub_run, Pt(22), bold=True, cn_font=HEADING_FONT_CN)

    for _ in range(6):
        doc.add_paragraph()

    rows = [
        ("项目编号", extraction.project_code or "—"),
        ("招 标 人", extraction.tenderer or "—"),
        ("投 标 人", bidder_name or "【待补充：投标单位全称】"),
        ("日    期", date.today().strftime("%Y 年 %m 月 %d 日")),
    ]
    for label, value in rows:
        para = doc.add_paragraph()
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        left = para.add_run(f"{label}：")
        _set_font(left, Pt(14), bold=True, cn_font=HEADING_FONT_CN)
        right = para.add_run(value)
        _set_font(right, Pt(14))


def _add_toc(doc: Document) -> None:
    heading = doc.add_paragraph()
    heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = heading.add_run("目  录")
    _set_font(run, Pt(18), bold=True, cn_font=HEADING_FONT_CN)

    para = doc.add_paragraph()
    run = para.add_run()
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = r'TOC \o "1-2" \h \z \u'
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    hint = OxmlElement("w:t")
    hint.text = "右键此处 → 更新域，即可生成带页码的目录"
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")

    run._element.append(fld_begin)
    run._element.append(instr)
    run._element.append(fld_sep)
    run._element.append(hint)
    run._element.append(fld_end)


def _add_heading(doc: Document, title: str, level: int) -> None:
    heading = doc.add_heading(level=level)
    run = heading.add_run(title)
    _set_font(run, Pt(16) if level == 1 else Pt(14), bold=True, cn_font=HEADING_FONT_CN)
    heading.paragraph_format.space_before = Pt(12)
    heading.paragraph_format.space_after = Pt(6)


def _add_body(doc: Document, content: str, section_title: str) -> None:
    text = (content or "").strip()
    if not text:
        para = doc.add_paragraph()
        run = para.add_run("【本章内容待生成】")
        _set_font(run, Pt(12))
        return

    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        # 模型偶尔会重复章节标题，去掉避免重复
        if line.strip("# 　") == section_title.strip():
            continue

        para = doc.add_paragraph()
        para.paragraph_format.first_line_indent = Pt(24)
        para.paragraph_format.line_spacing = 1.5
        para.paragraph_format.space_after = Pt(6)

        # 待补充占位用红色标出，便于交付前统一定位
        cursor = 0
        for match in PLACEHOLDER_PATTERN.finditer(line):
            if match.start() > cursor:
                _set_font(para.add_run(line[cursor : match.start()]), Pt(12))
            placeholder_run = para.add_run(match.group(0))
            _set_font(placeholder_run, Pt(12), bold=True)
            placeholder_run.font.color.rgb = None
            cursor = match.end()
        if cursor < len(line):
            _set_font(para.add_run(line[cursor:]), Pt(12))


def _add_page_number_footer(doc: Document) -> None:
    for section in doc.sections:
        footer = section.footer
        para = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER

        run = para.add_run()
        fld_begin = OxmlElement("w:fldChar")
        fld_begin.set(qn("w:fldCharType"), "begin")
        instr = OxmlElement("w:instrText")
        instr.set(qn("xml:space"), "preserve")
        instr.text = "PAGE"
        fld_end = OxmlElement("w:fldChar")
        fld_end.set(qn("w:fldCharType"), "end")
        run._element.append(fld_begin)
        run._element.append(instr)
        run._element.append(fld_end)
        _set_font(run, Pt(10))


def count_pending_placeholders(project: BidProject) -> int:
    """统计未填的占位数量，交付前必须先清零。"""
    return sum(len(PLACEHOLDER_PATTERN.findall(s.content or "")) for s in project.sections)

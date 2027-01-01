"""标书 Word 导出。

职责拆成两半：
- 本模块负责把章节渲染成「正文文档」（标题层级 + 公文版式）
- 外壳（封面、页眉页脚、目录、固定格式页）交给 template.py 用企业模板渲染

这样企业换模板不用改代码，导出件的外观完全由模板决定。
"""

from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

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
    text = (content or "").strip()
    if not text:
        para = doc.add_paragraph()
        _set_font(para.add_run("【本章内容待生成】"), Pt(12))
        return

    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        # 模型偶尔会重复章节标题，去掉避免重复
        if line.strip("# 　") == (section_title or "").strip():
            continue

        para = doc.add_paragraph()
        para.paragraph_format.first_line_indent = Pt(24)
        para.paragraph_format.line_spacing = 1.5
        para.paragraph_format.space_after = Pt(6)

        # 待补充占位加粗标出，便于交付前统一扫查
        cursor = 0
        for match in PLACEHOLDER_PATTERN.finditer(line):
            if match.start() > cursor:
                _set_font(para.add_run(line[cursor : match.start()]), Pt(12))
            _set_font(para.add_run(match.group(0)), Pt(12), bold=True)
            cursor = match.end()
        if cursor < len(line):
            _set_font(para.add_run(line[cursor:]), Pt(12))


def count_pending_placeholders(project: BidProject) -> int:
    """统计未填的占位数量，交付前必须先清零。"""
    return sum(len(PLACEHOLDER_PATTERN.findall(s.content or "")) for s in project.sections)


__all__ = [
    "PLACEHOLDER_PATTERN",
    "build_body_document",
    "count_pending_placeholders",
    "export_bid_document",
]

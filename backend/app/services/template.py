"""标书导出模板：企业自有 Word 模板的存储、校验与渲染。

渲染分两阶段，不使用 docxtpl 的 Subdoc 接口（该接口依赖 docxcompose 的组合逻辑，
API 在新版本上不兼容，会直接抛异常）：

  阶段一  docxtpl 渲染标量变量（项目名称、招标人、日期…）
          正文占位符 {{ content }} 被替换成一个唯一锚点字符串
  阶段二  python-docx 在锚点位置注入生成好的正文文档

注意：docxcompose 仍是 docxtpl 的间接依赖（import docxtpl 时会被加载），
但我们不再调用它，渲染链路不经过它。

好处：正文的 Heading 1/2 样式由我们完全掌控，Word 目录域能正常抓到页码，
模板作者只需要在需要放正文的地方写一个 {{ content }}。
"""

from __future__ import annotations

import logging
import re
import uuid
from copy import deepcopy
from datetime import date
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from docxtpl import DocxTemplate

from ..config import settings
from ..models import BidProject
from ..schemas import TenderExtraction

logger = logging.getLogger(__name__)

# 正文注入锚点。必须是正常文本，且几乎不可能出现在真实文档里
BODY_MARKER = "__BID_BODY_ANCHOR__"

# 列数达到这个值就把表格单独放进横向页：纵向 A4 正文区放 7 列以上，
# 字号必然要缩到看不清，或者每格换行换成一堆碎字
WIDE_TABLE_COLS = 7

BODY_FONT_CN = "宋体"
HEADING_FONT_CN = "黑体"
LATIN_FONT = "Times New Roman"

# 模板里可直接使用的变量，供前端提示与上传校验
TEMPLATE_VARIABLES: dict[str, str] = {
    "project_name": "项目名称",
    "project_code": "项目编号",
    "tenderer": "招标人",
    "agency": "代理机构",
    "budget": "项目预算",
    "bid_deadline": "投标截止时间",
    "bid_bond": "投标保证金",
    "bidder_name": "投标单位全称",
    "date": "生成日期",
    "section_count": "章节数",
    "word_count": "正文字数",
    "content": "正文（必填，单独一段 {{ content }}）",
    "by_title": "按章节标题取正文，如 {{ by_title[\"1.1 投标函\"] }}",
    "sections": "章节列表（高级，可用于自定义循环）",
}

_JINJA_VAR = re.compile(r"\{\{\s*([a-zA-Z_][\w]*)")
_JINJA_LOOP = re.compile(r"\{%\s*(?:for|if)\s+([a-zA-Z_][\w]*)")


# --------------------------------------------------------------------------
# 默认模板
# --------------------------------------------------------------------------
def ensure_default_template() -> Path:
    """首次启动时生成内置默认模板（含封面、目录域、正文锚点、页脚页码）。"""
    settings.template_dir.mkdir(parents=True, exist_ok=True)
    target = settings.template_dir / "default_bid.docx"
    if target.exists():
        return target

    doc = Document()
    for section in doc.sections:
        section.top_margin = Cm(2.54)
        section.bottom_margin = Cm(2.54)
        section.left_margin = Cm(3.17)
        section.right_margin = Cm(3.17)

    _setup_styles(doc)

    # ---- 封面 ----
    _blank(doc, 4)
    _centered(doc, "{{ project_name }}", Pt(26), bold=True, cn_font=HEADING_FONT_CN)
    _centered(doc, "投 标 文 件", Pt(22), bold=True, cn_font=HEADING_FONT_CN)
    _blank(doc, 6)

    for label, value in (
        ("项目编号", "{{ project_code }}"),
        ("招 标 人", "{{ tenderer }}"),
        ("投 标 人", "{{ bidder_name }}"),
        ("日    期", "{{ date }}"),
    ):
        para = doc.add_paragraph()
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_font(para.add_run(f"{label}："), Pt(14), bold=True, cn_font=HEADING_FONT_CN)
        _set_font(para.add_run(value), Pt(14))

    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    # ---- 目录（域代码，打开后 Ctrl+A → F9 生成页码）----
    _centered(doc, "目  录", Pt(18), bold=True, cn_font=HEADING_FONT_CN)
    _add_toc_field(doc)

    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    # ---- 正文锚点 ----
    doc.add_paragraph("{{ content }}")

    _add_page_number_footer(doc)
    doc.save(str(target))
    logger.info("已生成内置标书模板: %s", target)
    return target


def _setup_styles(doc: Document) -> None:
    normal = doc.styles["Normal"]
    normal.font.name = LATIN_FONT
    normal.font.size = Pt(12)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), BODY_FONT_CN)
    normal.paragraph_format.line_spacing = 1.5

    for level, size in ((1, Pt(16)), (2, Pt(14))):
        name = f"Heading {level}"
        if name not in [s.name for s in doc.styles]:
            continue
        style = doc.styles[name]
        style.font.name = LATIN_FONT
        style.font.size = size
        style.font.bold = True
        style.element.rPr.rFonts.set(qn("w:eastAsia"), HEADING_FONT_CN)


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


def _blank(doc: Document, count: int) -> None:
    for _ in range(count):
        doc.add_paragraph()


def _centered(doc: Document, text: str, size: Pt, *, bold: bool = False, cn_font: str = BODY_FONT_CN):
    para = doc.add_paragraph()
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _set_font(para.add_run(text), size, bold=bold, cn_font=cn_font)
    return para


def _add_toc_field(doc: Document) -> None:
    para = doc.add_paragraph()
    run = para.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = r'TOC \o "1-2" \h \z \u'
    sep = OxmlElement("w:fldChar")
    sep.set(qn("w:fldCharType"), "separate")
    hint = OxmlElement("w:t")
    hint.text = "右键此处 → 更新域，即可生成带页码的目录"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    for node in (begin, instr, sep, hint, end):
        run._element.append(node)


def _add_page_number_footer(doc: Document) -> None:
    for section in doc.sections:
        para = section.footer.paragraphs[0] if section.footer.paragraphs else section.footer.add_paragraph()
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = para.add_run()
        begin = OxmlElement("w:fldChar")
        begin.set(qn("w:fldCharType"), "begin")
        instr = OxmlElement("w:instrText")
        instr.set(qn("xml:space"), "preserve")
        instr.text = "PAGE"
        end = OxmlElement("w:fldChar")
        end.set(qn("w:fldCharType"), "end")
        for node in (begin, instr, end):
            run._element.append(node)
        _set_font(run, Pt(10))


# --------------------------------------------------------------------------
# 模板存储与校验
# --------------------------------------------------------------------------
def save_template_bytes(filename: str, content: bytes) -> Path:
    settings.template_dir.mkdir(parents=True, exist_ok=True)
    target = settings.template_dir / f"{uuid.uuid4().hex}.docx"
    target.write_bytes(content)
    return target


def inspect_template(path: str | Path) -> dict:
    """扫描模板里用到的变量，返回已知变量、未知变量与是否含正文锚点。

    上传时立刻跑一遍，把「模板写错了」的问题挡在导出之前。
    """
    doc = DocxTemplate(str(path))
    doc.init_docx()  # docxtpl 需要显式加载后才能取到合并 run 后的 XML
    xml = doc.get_xml()
    used_vars = {m.group(1) for m in _JINJA_VAR.finditer(xml)}
    loop_vars = {m.group(1) for m in _JINJA_LOOP.finditer(xml)}

    known = set(TEMPLATE_VARIABLES)
    # 循环里的局部变量（如 for s in sections 的 s）不是模板变量
    unknown = sorted(used_vars - known - loop_vars)
    has_body = "content" in used_vars

    return {
        "variables": sorted(used_vars & known),
        "unknown": unknown,
        "has_body": has_body,
        "available": TEMPLATE_VARIABLES,
    }


# --------------------------------------------------------------------------
# 渲染
# --------------------------------------------------------------------------
def _apply_linebreaks(doc: Document) -> int:
    """把 w:t 里的换行符转成真正的 Word 换行 <w:br/>。

    模板变量渲染出来的是纯文本，其中的 \\n 在 Word 里不会换行（会连成一行）。
    直接在占位符里塞 <w:br/> 也不行——docxtpl 会把 XML 嵌进已有的 w:t 内部，
    产生非法嵌套。所以在渲染完成后统一做一次 XML 修补，最稳。
    """
    fixed = 0
    for node in list(doc.element.body.iter(qn("w:t"))):
        text = node.text or ""
        if "\n" not in text:
            continue

        parts = text.split("\n")
        parent = node.getparent()
        index = list(parent).index(node)
        node.text = parts[0]
        node.set(qn("xml:space"), "preserve")

        for offset, part in enumerate(parts[1:], start=1):
            br = OxmlElement("w:br")
            new_t = OxmlElement("w:t")
            new_t.set(qn("xml:space"), "preserve")
            new_t.text = part
            parent.insert(index + offset * 2 - 1, br)
            parent.insert(index + offset * 2, new_t)
        fixed += 1
    return fixed


def build_context(
    project: BidProject,
    extraction: TenderExtraction,
    bidder_name: str = "",
    included_ids: set[int] | None = None,
) -> dict:
    """构造模板渲染上下文。

    included_ids 非空时只暴露本次要输出的章节，保证自定义模板里
    {% for s in sections %} 的循环结果与正文锚点注入的内容一致。
    """
    sections = [
        s for s in project.sections if included_ids is None or s.id in included_ids
    ]
    word_count = sum(len(s.content or "") for s in sections)

    by_title: dict[str, str] = {}
    section_rows: list[dict] = []
    for section in sections:
        content = (section.content or "").strip()
        if section.title:
            by_title[section.title] = content
        section_rows.append(
            {
                "seq": section.seq,
                "level": section.level,
                "title": section.title,
                "intent": section.intent,
                "requirement_refs": section.requirement_refs,
                "content": content,
                "lines": [line.strip() for line in content.split("\n") if line.strip()],
            }
        )

    return {
        "project_name": extraction.project_name or project.name,
        "project_code": extraction.project_code,
        "tenderer": extraction.tenderer,
        "agency": extraction.agency,
        "budget": extraction.budget,
        "bid_deadline": extraction.bid_deadline,
        "bid_bond": extraction.bid_bond,
        "bidder_name": bidder_name or "【待补充：投标单位全称】",
        "date": date.today().strftime("%Y 年 %m 月 %d 日"),
        "section_count": len(sections),
        "word_count": word_count,
        # 阶段一先把正文位置占成锚点，阶段二再注入真实内容
        "content": BODY_MARKER,
        "by_title": by_title,
        "sections": section_rows,
    }


def render(
    template_path: str | Path,
    out_path: str | Path,
    context: dict,
    body_doc: Document | None = None,
) -> Path:
    """两阶段渲染：docxtpl 填变量 → python-docx 注入正文。"""
    out = Path(out_path)

    # 阶段一
    tpl = DocxTemplate(str(template_path))
    tpl.render(context)
    staged = out.with_suffix(".stage.docx")
    tpl.save(str(staged))

    # 阶段二
    doc = Document(str(staged))
    ensure_heading_styles(doc)
    _apply_linebreaks(doc)
    if body_doc is not None:
        injected = _inject_body(doc, body_doc)
        if not injected:
            logger.warning(
                "模板中未找到正文锚点，正文将不会出现在导出件中。请确认模板里有单独的 {{ content }} 段落。"
            )
    doc.save(str(out))
    staged.unlink(missing_ok=True)
    return out


def _inject_body(doc: Document, body_doc: Document) -> bool:
    """把 body_doc 的正文元素插到锚点段落处，替换掉锚点。"""
    anchor = _find_anchor(doc)
    if anchor is None:
        return False

    body_elements = [
        element
        for element in body_doc.element.body
        if element.tag != qn("w:sectPr")
    ]
    for element in body_elements:
        anchor._element.addprevious(element)

    anchor._element.getparent().remove(anchor._element)

    # 正文表格的列宽是按 body 文档的页宽算的，而实际页面设置由企业模板决定。
    # 模板页边距更宽时表格会顶出正文区，这里统一按主文档可用宽度重算一次。
    _fit_injected_tables(doc, body_elements)
    return True


def _fit_injected_tables(doc: Document, injected: list) -> int:
    """注入正文后统一收拾表格版面：列数多的转横向节，宽度对齐所在节的正文区。"""
    tables = [
        tbl
        for element in injected
        if element.tag == qn("w:tbl")
        for tbl in element.iter(qn("w:tbl"))
    ]
    if not tables:
        return 0

    base = doc.sections[-1]._sectPr
    portrait_width = _section_width(base)
    landscape_width = _landscape_width(base)

    changed = 0
    for tbl in tables:
        usable = portrait_width
        if _table_cols(tbl) >= WIDE_TABLE_COLS:
            _wrap_landscape(base, tbl)
            usable = landscape_width
        if _fit_table_width(tbl, usable):
            changed += 1
    return changed


def _table_cols(tbl) -> int:
    grid = tbl.find(qn("w:tblGrid"))
    return len(grid.findall(qn("w:gridCol"))) if grid is not None else 0


def _section_width(sect_pr) -> int:
    """当前节正文区宽度（twips）。"""
    pg_sz = sect_pr.find(qn("w:pgSz"))
    if pg_sz is None:
        return 0
    width = int(pg_sz.get(qn("w:w")) or 0)
    pg_mar = sect_pr.find(qn("w:pgMar"))
    if pg_mar is not None:
        width -= int(pg_mar.get(qn("w:left")) or 0)
        width -= int(pg_mar.get(qn("w:right")) or 0)
    return width


def _landscape_width(sect_pr) -> int:
    """页面横过来以后的正文区宽度：页高减去上下边距。"""
    pg_sz = sect_pr.find(qn("w:pgSz"))
    if pg_sz is None:
        return 0
    height = int(pg_sz.get(qn("w:h")) or 0)
    pg_mar = sect_pr.find(qn("w:pgMar"))
    if pg_mar is not None:
        height -= int(pg_mar.get(qn("w:top")) or 0)
        height -= int(pg_mar.get(qn("w:bottom")) or 0)
    return height


def _wrap_landscape(base_sect_pr, tbl) -> None:
    """在表格前后各插一个分节段落，让这张表独占横向版面。

    Word 的规则是「带 sectPr 的段落是该节的最后一个段落」：
    前一个段落挂纵向设置，收掉前面的纵向节；后一个段落挂横向设置，收掉表格所在的节。
    再往后的正文由模板自己的节设置接管（纵向），所以不必补第三个分节符。
    """
    head = OxmlElement("w:p")
    head_pPr = OxmlElement("w:pPr")
    _shrink_break_paragraph(head_pPr)
    head_pPr.append(deepcopy(base_sect_pr))
    head.append(head_pPr)
    tbl.addprevious(head)

    tail = OxmlElement("w:p")
    tail_pPr = OxmlElement("w:pPr")
    _shrink_break_paragraph(tail_pPr)
    landscape = deepcopy(base_sect_pr)
    _rotate_section(landscape)
    tail_pPr.append(landscape)
    tail.append(tail_pPr)
    tbl.addnext(tail)


def _shrink_break_paragraph(pPr) -> None:
    """分节符段落在纸面上是一条空行，压到最小，别多出半页留白。"""
    spacing = OxmlElement("w:spacing")
    spacing.set(qn("w:before"), "0")
    spacing.set(qn("w:after"), "0")
    spacing.set(qn("w:line"), "20")
    spacing.set(qn("w:lineRule"), "exact")
    pPr.append(spacing)

    rPr = OxmlElement("w:rPr")
    size = OxmlElement("w:sz")
    size.set(qn("w:val"), "2")
    rPr.append(size)
    pPr.append(rPr)


def _rotate_section(sect_pr) -> None:
    """页宽页高互换、左右与上下边距互换，得到横向节。"""
    pg_sz = sect_pr.find(qn("w:pgSz"))
    if pg_sz is None:
        return
    width = int(pg_sz.get(qn("w:w")) or 0)
    height = int(pg_sz.get(qn("w:h")) or 0)
    pg_sz.set(qn("w:w"), str(height))
    pg_sz.set(qn("w:h"), str(width))
    pg_sz.set(qn("w:orient"), "landscape")

    pg_mar = sect_pr.find(qn("w:pgMar"))
    if pg_mar is None:
        return
    top = pg_mar.get(qn("w:top"))
    bottom = pg_mar.get(qn("w:bottom"))
    left = pg_mar.get(qn("w:left"))
    right = pg_mar.get(qn("w:right"))
    pg_mar.set(qn("w:top"), left)
    pg_mar.set(qn("w:bottom"), right)
    pg_mar.set(qn("w:left"), top)
    pg_mar.set(qn("w:right"), bottom)


def _fit_table_width(tbl, usable: int) -> bool:
    """按目标宽度等比缩放列宽，返回是否改动。"""
    grid = tbl.find(qn("w:tblGrid"))
    if grid is None or usable <= 0:
        return False
    cols = grid.findall(qn("w:gridCol"))
    widths = [int(col.get(qn("w:w")) or 0) for col in cols]
    total = sum(widths)
    if not cols or total <= 0:
        return False
    if abs(total - usable) <= 20:  # 单位 twips，约 0.035cm，不值得动
        return False

    scale = usable / total
    new_widths = [max(1, int(width * scale)) for width in widths]
    new_widths[-1] += usable - sum(new_widths)
    for col, width in zip(cols, new_widths):
        col.set(qn("w:w"), str(width))
    for tr in tbl.findall(qn("w:tr")):
        for tc, width in zip(tr.findall(qn("w:tc")), new_widths):
            tc_pr = tc.find(qn("w:tcPr"))
            if tc_pr is None:
                tc_pr = OxmlElement("w:tcPr")
                tc.insert(0, tc_pr)
            tc_w = tc_pr.find(qn("w:tcW"))
            if tc_w is None:
                tc_w = OxmlElement("w:tcW")
                tc_pr.insert(0, tc_w)
            tc_w.set(qn("w:type"), "dxa")
            tc_w.set(qn("w:w"), str(width))

    tbl_pr = tbl.find(qn("w:tblPr"))
    tbl_w = tbl_pr.find(qn("w:tblW")) if tbl_pr is not None else None
    if tbl_w is not None:
        tbl_w.set(qn("w:type"), "dxa")
        tbl_w.set(qn("w:w"), str(usable))
    return True


def _find_anchor(doc: Document):
    """在正文段落与表格单元格里查找位于锚点段落。"""
    for para in doc.paragraphs:
        if BODY_MARKER in para.text:
            return para

    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for para in cell.paragraphs:
                    if BODY_MARKER in para.text:
                        return para
    return None


def ensure_heading_styles(doc: Document) -> None:
    """用户模板若缺少 Heading 1/2，补上样式，否则目录域抓不到标题。"""
    from docx.enum.style import WD_STYLE_TYPE

    existing = {s.name for s in doc.styles}
    for level, size in ((1, Pt(16)), (2, Pt(14))):
        name = f"Heading {level}"
        if name in existing:
            continue
        style = doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = doc.styles["Normal"]
        style.font.bold = True
        style.font.size = size
        style.element.rPr.rFonts.set(qn("w:eastAsia"), HEADING_FONT_CN)
        logger.info("模板缺少样式 %s，已自动补充", name)

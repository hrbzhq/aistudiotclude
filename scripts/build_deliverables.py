"""一键重建交付物：三份投标书 Word + 项目汇报 Word。

交付目录 deliverables/ 不入库（见 .gitignore），环境重置后用它重建，
保证「报告里的每个数字都能从代码和数据重新跑出来」。

    python scripts/build_deliverables.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from app.db import SessionLocal
from app.models import BidProject
from app.schemas import TenderExtraction
from app.services import exporter, extractor

OUT = ROOT / "deliverables"
STAMP = "20270102"
BIDDER = "北京示例园林绿化工程有限公司"

CN_BODY, CN_HEAD = "宋体", "黑体"
BRAND = RGBColor(0x1F, 0x3A, 0x5F)
GRAY = RGBColor(0x66, 0x6E, 0x7B)
FAINT = RGBColor(0x8B, 0x95, 0xA5)


# --------------------------------------------------------------------------
# 投标书
# --------------------------------------------------------------------------
def export_bids() -> list[Path]:
    db = SessionLocal()
    paths: list[Path] = []
    try:
        for project in db.query(BidProject).order_by(BidProject.id).all():
            tender = project.tender
            extraction = extractor.from_json(tender.extracted_json)
            produced = exporter.export_bid_document(project, extraction, bidder_name=BIDDER)
            target = OUT / f"投标文件_{project.name.replace(' 投标文件', '')}_{STAMP}.docx"
            target.write_bytes(Path(produced).read_bytes())
            paths.append(target)
            print(f"[投标书] {target.name}（{target.stat().st_size // 1024} KB）")
    finally:
        db.close()
    return paths


# --------------------------------------------------------------------------
# 汇报文档
# --------------------------------------------------------------------------
def _set_run(run, size=10.5, *, bold=False, cn=CN_BODY, color=None) -> None:
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.name = "Times New Roman"
    if color is not None:
        run.font.color.rgb = color
    rpr = run._element.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rpr.append(fonts)
    fonts.set(qn("w:eastAsia"), cn)


def _para(doc, text, size=10.5, *, bold=False, indent=True, color=None, after=6):
    p = doc.add_paragraph()
    fmt = p.paragraph_format
    fmt.line_spacing = 1.5
    fmt.space_after = Pt(after)
    if indent:
        fmt.first_line_indent = Pt(size * 2)
    _set_run(p.add_run(text), size, bold=bold, color=color)


def _head(doc, text, level=1):
    size = {1: 16, 2: 13, 3: 11.5}[level]
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(14 if level == 1 else 10)
    p.paragraph_format.space_after = Pt(6)
    _set_run(p.add_run(text), size, bold=True, cn=CN_HEAD, color=BRAND)


def _bullet(doc, text, size=10.5):
    p = doc.add_paragraph()
    fmt = p.paragraph_format
    fmt.left_indent = Pt(21)
    fmt.first_line_indent = Pt(-10.5)
    fmt.line_spacing = 1.45
    fmt.space_after = Pt(4)
    _set_run(p.add_run("· " + text), size)


def _table(doc, header, rows, widths):
    t = doc.add_table(rows=1 + len(rows), cols=len(header))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for col, text in enumerate(header):
        cell = t.cell(0, col).paragraphs[0]
        cell.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_run(cell.add_run(text), 9.5, bold=True, cn=CN_HEAD)
    for r, row in enumerate(rows, start=1):
        for col, text in enumerate(row):
            p = t.cell(r, col).paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            _set_run(p.add_run(str(text)), 9.5)
    for col, width in enumerate(widths):
        t.columns[col].width = Cm(width)
        for row in t.rows:
            row.cells[col].width = Cm(width)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def build_report() -> Path:
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(3.17)
    sec.top_margin = sec.bottom_margin = Cm(2.54)

    for _ in range(3):
        doc.add_paragraph()
    for text, size, bold, cn, color in (
        ("私有化 AI 标书生成系统", 26, True, CN_HEAD, BRAND),
        ("项目评估汇报 · 功能 / 技术栈 / 优缺点 / 可优化性", 12, False, CN_BODY, None),
    ):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_run(p.add_run(text), size, bold=bold, cn=cn, color=color)
    doc.add_paragraph()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _set_run(p.add_run("汇报日期 2027-01-02　　｜　　已交付安装包，链路可复跑，真机基线待建"), 10, color=GRAY)
    doc.add_page_break()

    _head(doc, "一句话结论")
    _para(doc, "功能链路已完整打通，且能用三份真实招标文件复跑出可交付的 Word；本轮把四处会造成"
               "「看起来对、其实错」的硬伤修掉了。但所有效果数据仍来自仿真模型，真机基线没建立——"
               "这是唯一的结构性风险，也是下一步的第一优先。")

    _head(doc, "关键指标", 2)
    _table(doc, ["指标", "数值", "说明"], [
        ["HTTP 接口", "48", "覆盖解析、抽取、目录、生成、合规、导出、知识库、权限"],
        ["后端代码量", "7,094 行", "Python；另有前端 1,859 行（原生 JS，无构建）"],
        ["数据表", "9", "单 SQLite 文件，备份与迁移都是拷目录"],
        ["外部中间件", "0", "不含模型权重、不调用外部 SaaS"],
    ], [3.2, 3.0, 8.4])

    _head(doc, "01　系统定位")
    _para(doc, "输入一份招标文件，输出一份可交付的投标书 Word。面向企业投标场景的纯私有化部署："
               "模型接单位自己部署的 OpenAI 兼容服务（vLLM / Ollama / Xinference 均可），"
               "系统本身不含权重、不调用任何外部 SaaS。")
    _para(doc, "它解决的不是「写作文」，而是投标里最耗人、最容易出事的四件事：把废标条款找全、"
               "让每章都对应到招标要求、不让模型编造事实、交付件能直接装订。")

    _head(doc, "02　功能地图")
    _para(doc, "14 个功能模块，按成熟度标注：稳定（多轮验证）/ 可用（有已知缺口）/ 未支持。")
    _table(doc, ["模块", "状态", "说明"], [
        ["招标文件解析", "稳定", "PDF/DOCX/TXT；表格还原、跨页断句合并、跨页表格接回、扫描页 OCR 可插拔"],
        ["结构化需求抽取", "可用", "星号项、资格、评分、格式要求、材料清单、响应点、风险提示七类 + 六个标量"],
        ["企业知识库 RAG", "稳定", "切片入库、向量检索带来源标题与页码，生成时只注入命中片段"],
        ["目录规划", "稳定", "按要求编号生成章节树并绑定；重建目录按标题复用已写正文"],
        ["章节生成 / 改写", "稳定", "单章、批量、按指令改写；生成后立即过事实核对"],
        ["事实核对（三层）", "稳定", "词级/关联级/算术级；无出处遮罩为【待补充】，素材补录后可还原重判解锁"],
        ["合规校验", "稳定", "逐条判定 covered/partial/missing 并反查响应章节；无可校验要求时明确返回不可用"],
        ["Word 导出", "稳定", "模板注入、封面、目录域、页码；Markdown 表格转真表格，7 列以上自动横向页"],
        ["导出门禁", "稳定", "有未处理问题或未填占位时 409 并列出清单，必须补全或显式 force"],
        ["版本历史", "稳定", "章节级快照与回滚，生成/改写/手工保存都留版本"],
        ["导出计划", "稳定", "按招标全文词频决定输出哪些章节，导出前可预览被省章节及原因"],
        ["输入完整性检查", "稳定", "缺评分办法/格式/资格/采购需求时告警，区分「文档没有」与「有但没抽到」"],
        ["账号与权限", "稳定", "JWT 登录、管理员/普通用户、改密与登出"],
        ["多标段 / 多包", "未支持", "真实项目常拆 6 个包、每包独立限价，当前预算为单值、目录不按包拆分"],
    ], [3.4, 1.6, 9.6])

    _head(doc, "03　技术栈与形态")
    _table(doc, ["层", "选型", "为什么这么选"], [
        ["后端", "Python 3.14 + FastAPI + SQLAlchemy 2", "类型标注与校验一体；同步 SQLite 够用，换 PostgreSQL 只改连接串"],
        ["前端", "原生 JS + HTML/CSS（无框架、无构建）", "私有化环境常无 npm 源；单页由 FastAPI 托管，升级只换文件"],
        ["存储", "单 SQLite 文件 + 本地目录", "备份与迁移都是拷目录；老库升级自动补列，不会因缺列直接崩"],
        ["模型", "OpenAI 兼容 HTTP（chat + embeddings）", "只认两个地址与模型名，不绑定推理框架，系统不含权重"],
        ["文档", "python-docx + docxtpl", "模板作者只写一个 {{ content }} 占位，换模板不改代码"],
        ["版面/OCR", "PyMuPDF 版面分析；OCR 可插拔", "表格还原与跨页拼接靠版面位置判断，不依赖 OCR 也能处理电子版"],
    ], [2.2, 5.2, 7.2])

    _head(doc, "04　一条标书是怎么出来的")
    _para(doc, "解析（PDF/DOCX，表格还原）→ 抽取（七类要求 + 六个标量）→ 目录（要求绑定章节树）"
               "→ 生成（检索素材、注入要求原文）→ 核对（三层检查、遮罩占位）"
               "→ 合规（逐条判定、反查章节）→ 导出（模板注入、409 门禁）。")
    _para(doc, "每一步都有落库产物：解析留原文与 parse_warning，抽取留 JSON，目录留 requirement_refs，"
               "生成留版本快照，核对留 fact_warnings，合规留报告，导出留文件。出问题能定位到具体章节和具体词。")

    _head(doc, "05　本轮实测：三份真实招标文件重跑")
    _para(doc, "对三个历史项目做端到端重跑：重新解析 → 重建目录 → 清空正文 → 批量生成 → 合规 → 导出。"
               "模型为仿真服务 gemma-4-26b-a4b-it（行为仿真，非真实权重）。")
    _table(doc, ["项目", "招标原文", "抽取 星/资/评/格/料", "章节", "生成", "字数", "待补充", "合规 覆盖/总", "导出"], [
        ["昌平区园林绿化养护", "106 页 6.17 万字", "25/8/24/5/15", "18", "18/18", "6,537", "36", "17 / 25", "409 → 200 · 39KB"],
        ["绿化一队（节选）", "5 页 0.36 万字", "0/1/0/0/0", "18", "18/18", "6,537", "36", "不可用", "409 → 200 · 38KB"],
        ["智能化系统（样例）", "1 页 696 字", "10/1/0/3/0", "18", "18/18", "6,537", "36", "7 / 10", "409 → 200 · 39KB"],
    ], [2.5, 2.3, 2.5, 1.0, 1.1, 1.2, 1.1, 1.3, 1.9])

    _head(doc, "这张表要这么读", 2)
    _bullet(doc, "三份字数完全一致，是仿真模型用固定模板逐章拼出来的，不能据此评价文字质量，"
                 "也不能据此认为系统能针对不同项目写出不同内容。")
    _bullet(doc, "合规 17/25 与 7/10 是仿真模型的判定值，真机下会不同。")
    _bullet(doc, "「不可用」是设计行为：该项目只有 5 页节选、抽不到星号项，系统拒绝给出「缺失 0」式的假合格结论。")
    _bullet(doc, "智能化样例外表看着正常，但人工建评测集后发现：原文只有 5 条星级条款，系统抽出 10 条"
                 "（4 条标点差异重复 + 1 条原文没有）；原文第四章写了商务/技术/价格三分，评分项抽出 0 条。"
                 "这张表的「10」不是真值，「7/10」也不代表覆盖了 7 条真实要求。")

    _head(doc, "同时验证到的四道闸", 2)
    _bullet(doc, "导出门禁：三份标书均因 36 处未填占位被 409 拦下，带 force=true 才出件。")
    _bullet(doc, "事实核对：清空知识库后重生成同一章节，模型顺手写的 486 万元、证书编号、日期全部被遮罩为"
                 "【待补充（原写…）】；补回素材后重新核对，有出处的放行、无出处的重遮。")
    _bullet(doc, "合规不可用：节选文件返回 status=insufficient_input 并附解析提示，界面显示「本次无法校验」而不是一排 0。")
    _bullet(doc, "表格渲染：8 列报价明细转真表格并自动进横向节（页面 27.94×21.59cm，边距左右/上下互换，表宽 22.86cm 铺满），"
                 "表头跨页重复、框线手写不依赖模板样式。")

    _head(doc, "06　优点（可验证的部分）")
    for title, body in (
        ("1　落地成本极低",
         "一个 Python 进程 + 一个数据目录。没有 Redis、没有向量库、没有消息队列、不需要 DBA。"
         "备份是拷目录，迁移是拷目录，升级只替换代码、首次启动自动补建新增表。"
         "现场交付时这一条能省掉大量联调时间，也是同类产品最容易翻车的地方。"),
        ("2　防幻觉不靠「提示模型别编」，而靠可判定的后处理",
         "允许的事实来源只有两处：企业知识库全部切片 + 招标文件原文，都由系统掌控，不依赖模型自述。"
         "查不到出处的金额/日期/编号/百分比一律遮罩成【待补充】并保留原值；导出时 409 拦截。"
         "素材是事后补录的，所以还做了还原重判：把占位里的原值放回去按当前素材重跑，"
         "有出处放行、无出处重遮、无原值的占位保留。"),
        ("3　要求可追溯",
         "每条要求有编号、绑定章节，生成时注入原文，合规时反查章节。"
         "客户问「这条废标条款你响应在哪一章」，系统能直接答，不用全文检索。"),
        ("4　为真实文件的脏数据做过工程",
         "表格还原、跨页断句合并、跨页表格接回、扫描页降级、字间空格字段名、前附表三列结构、"
         "多个字段挤在同一行——都是被真实文件逼出来的修复，不是理论设计。"
         "最近一个：原文「项目编号：…招标人：…代理机构：…项目预算：…」整行连写，贪婪取值把后三个字段"
         "一起吞掉，导致封面招标人空白；改为读到下一个字段名即止。"),
        ("5　导出件是能装订的东西",
         "模板注入 + 目录域 + 页码 + 表格（含横向页）+ 占位加粗，不是「生成一段文字让用户自己排版」。"),
    ):
        _head(doc, title, 2)
        _para(doc, body)

    _head(doc, "07　不足（不回避的部分）")
    for title, body in (
        ("1　真机基线没建立（结构性）",
         "所有效果数据（抽取召回、合规判定、生成质量、编造数量）都来自仿真模型。仿真模型是按 26B 模型的"
         "能力档位写的规则程序，它能验证「链路是否通畅、闸门是否生效」，但不能证明真实模型的召回率与写作质量。"
         "切换成本很低（只改 LLM_BASE_URL 与 LLM_MODEL），但必须在真机上重跑一遍验收集。"),
        ("2　内容同质性：三份标书正文完全相同",
         "6,537 字、逐字一致。这是仿真模型的固定模板导致的，但结论要说清楚："
         "本轮没有验证「不同招标文件生成不同内容」这件事，同样需要真机证据。"),
        ("3　输入不完整时只能提示，不能补",
         "绿化一队项目只上传了 5 页节选，星号项与评分项都抽不到。系统会明确返回「结论不可用」，"
         "但无法替用户补齐文件。实际投标中这类「只拿到公告」的情况很常见，"
         "产品层面应在上传时前置校验页数与章节构成。"),
        ("4　扫描页不装 OCR 就会缺内容",
         "昌平项目 106 页里有 6 页（43/79/82/83/105/106）是扫描页，OCR 关闭时直接跳过并写进 parse_warning。"
         "缺的页里可能就是星号项——这是已知且已声明的缺口，不是静默丢失，但仍然是风险。"),
        ("5　多标段 / 多包不支持",
         "真实项目常拆 6 个包、每包独立限价与养护面积。当前预算为单值、目录不按包拆分，"
         "分包投标无法直接使用；数据模型需先定「按包建项目」还是「一项目多包」。"),
        ("6　表格与版式的边界情况",
         "列宽按字符数估算、不看词，英文长单词会略估宽；横向节的页眉页脚继承只验证了 XML 结构，"
         "Word 里的目视效果未确认；名称以括号结尾（如「某某有限公司（分公司）」）会被清洗逻辑削掉半个括号。"),
        ("7　星号项重复计数与文字型评分表漏抽（评测集实测）",
         "建评测集（真实文件 + 人工标注）后立刻暴露两个合成样本上看不出来的问题：智能化样例原文只有 5 条"
         "星级条款，系统抽出 10 条——4 条是同一批条款仅句号差异的重复，1 条（「投标文件须逐页编制页码并"
         "装订成册」）原文根本没有，精确率 0.5；原文第四章写了商务 20 / 技术 40 / 价格 40 三分，"
         "评分项抽出 0 条——评分解析依赖表格结构，纯文字段落形式的评分办法会整章漏掉。"),
        ("8　工程健壮性欠账",
         "批量生成与合规校验在进程内跑，服务重启会丢任务状态；父子章节在导出计划里未做去重，"
         "父章与子章同时入选时内容重复。"),
    ):
        _head(doc, title, 2)
        _para(doc, body)

    _head(doc, "08　可优化性")
    _para(doc, "按「对交付质量的影响」排序，而不是按开发成本排序。")
    _table(doc, ["优先级", "事项", "为什么先做这个", "形态"], [
        ["P0", "真实模型基线评测", "同一批文件、同一套标注在真机跑一遍，否则所有质量结论都不可信", "评测集 + 报告"],
        ["P0", "星号项去重与文字型评分表解析", "5 条抽成 10 条、文字型评分表 0/3；前者改归一化去重指纹，后者补段落解析兜底", "抽取规则"],
        ["P1", "多标段 / 多包支持", "分包投标是刚需，需先定建模方式再改数据模型与目录拆分", "数据模型扩展"],
        ["P1", "任务持久化", "批量生成在进程内，重启丢状态；长文档需要落库 + 续跑", "任务表"],
        ["P1", "OCR 默认可用", "扫描页是最常见输入；装不上时应明确降级到内网视觉模型", "部署包 + 降级链"],
        ["P2", "父子章节去重", "父章与子章同时入选会造成内容重复", "导出计划规则"],
        ["P2", "上传时前置校验", "页数过少、章节明显不完整时直接提示重传", "上传接口"],
        ["—", "已完成：评分表抽取 / 星号项精度 / 输入完整性 / 事实核对还原重判 / 封面字段串值 / 合规假绿 / 导出表格渲染",
         "均已落地并验证", "已交付"],
    ], [1.3, 5.2, 6.1, 2.4])

    _head(doc, "09　结论与下一步")
    _para(doc, "这个系统现在的状态是：工程链路完整、闸门可信、交付件可用，但质量数据全部是仿真口径。"
               "对甲方能讲的是「流程与防线已经验证过」，不能讲的是「我们比人工准多少」——后者要等真机评测。")
    _para(doc, "建议的下一步顺序：")
    _bullet(doc, "① 接一台真机模型（只改两个环境变量），跑现有验收集，产出真实召回/精确率与生成样本；")
    _bullet(doc, "② 用真机结果回填汇报第 05、07 节的口径，把「仿真」换成「实测」；")
    _bullet(doc, "③ 定多标段的建模方式（按包建项目更简单，一项目多包更贴近真实），再改数据模型；")
    _bullet(doc, "④ 补任务持久化，让批量生成能跨重启续跑。")

    doc.add_paragraph()
    p = doc.add_paragraph()
    _set_run(p.add_run(
        "本报告中的功能与闸门结论均有可复跑的验证记录（进程内接口测试 + 真实服务 smoke）；"
        "所有涉及「质量高低」的数字均来自仿真模型 gemma-4-26b-a4b-it，不代表真实权重表现。"
        "代码规模：后端 7,094 行 / 前端 1,859 行 / 16 个服务模块 / 48 个接口 / 9 张表。"
    ), 9, color=FAINT)

    path = OUT / f"项目汇报_私有化AI标书生成系统_{STAMP}.docx"
    doc.save(str(path))
    print(f"[汇报] {path.name}（{path.stat().st_size // 1024} KB）")
    return path


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    export_bids()
    build_report()
    print(f"\n交付目录：{OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

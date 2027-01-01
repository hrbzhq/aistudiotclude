"""招标文件结构化抽取。

两步走：
1. 规则预扫描 —— 用正则先把「星号项 / 评分表 / 关键时间」候选捞出来。
   目的不是精准，而是给模型一份「高召回清单」，避免长文档里漏项。
2. LLM 结构化抽取 —— 分窗送模型，再合并去重。

星号项（★/▲/否决项）是废标直接原因，单独在 prompt 中强调逐字保留原文。
"""

from __future__ import annotations

import json
import logging
import re

from ..config import settings
from ..schemas import TenderExtraction
from . import llm
from .parser import window_text

logger = logging.getLogger(__name__)

# 废标条款的真实写法远比「★/否决投标」多样。政府采购与竞争性磋商文件里，
# 最常见的是后缀否定句：「审核不通过的投标无效」「其响应文件无效」
# 「否则，将导致响应文件无效」「…将拒绝接收」。只认「视为无效」会整类漏掉，
# 而漏掉一条废标条款的代价远高于多报几条让人工看一眼。
STAR_PATTERN = re.compile(
    r"[^\n]{0,300}?(?:"
    r"[★▲]"
    r"|\*{1,2}\s*(?=\d)"
    r"|否决(?:其)?(?:投标|响应)"
    r"|投标无效|无效投标"
    r"|响应文件无效|无效响应|响应无效"
    r"|视为无效|按无效标处理|作无效(?:标|响应)处理"
    r"|废标"
    r"|拒绝接收|不予受理"
    r"|资格审查不合格|符合性审查不合格"
    r"|实质性要求"
    r")[^\n]{0,300}",
)

# 截止时间的真实写法：「提交首次响应文件的截止时间」「响应文件递交截止时间」
DEADLINE_PATTERN = re.compile(
    r"[^\n]{0,60}?(?:"
    r"投标截止时间|报价截止时间"
    r"|(?:递交|提交)(?:首次)?(?:投标|响应)?文件(?:的)?(?:递交)?截止时间"
    r"|响应文件截止时间"
    r"|开标时间|开启时间|磋商时间"
    r")[^\n]{0,100}"
)

BOND_PATTERN = re.compile(
    r"[^\n]{0,60}?(?:投标保证金|磋商保证金|保证金金额|保证金数额)[^\n]{0,100}"
)

BUDGET_PATTERN = re.compile(
    r"[^\n]{0,60}?(?:采购预算|项目预算|预算金额|最高限价|招标控制价|采购控制价)[^\n]{0,80}"
)

# 前附表字段名 → 目标字段。表格按「款号 | 字段名 | 值」排列，也有「字段名 | 值」两列形式
IDENT_LABELS: dict[str, str] = {
    "项目名称": "name",
    "采购项目": "name",
    "项目编号/包号": "code",
    "项目编号（包号）": "code",
    "项目编号": "code",
    "采购编号": "code",
    "招标编号": "code",
    "采购人": "tenderer",
    "招标人": "tenderer",
    "采购单位": "tenderer",
    "采购代理机构": "agency",
    "招标代理机构": "agency",
    "代理机构": "agency",
}
# 长标签优先匹配，避免「项目编号/包号」被「项目编号」抢走
_IDENT_LABELS_ORDERED = sorted(IDENT_LABELS.items(), key=lambda kv: -len(kv[0]))

# 取值到下一个字段名为止。真实文件常把多个字段挤在一行、中间没有标点：
#   「项目编号：ZB-2026-0815招标人：某某管委会招标代理机构：某某公司项目预算：人民币 860 万元…」
# 贪婪取值会把后面几个字段一起吞掉，洗出「某某公司项目预算：人民币86」这种错值；
# 更糟的是吞进来的「招标人/代理机构」会命中 _IDENT_REJECT，整条候选被丢，封面字段反而变空。
_FIELD_BOUNDARY = "|".join(
    re.escape(key)
    for key in list(IDENT_LABELS)
    + [
        "项目预算", "采购预算", "预算金额", "最高限价", "招标控制价", "采购控制价",
        "投标截止时间", "提交截止时间", "开标时间", "投标保证金", "保证金金额",
        "采购方式", "标段划分", "项目概况", "采购需求", "服务期限",
    ]
)
# 值的终止条件：下一个「字段名：」、句读、或行尾
_VALUE_STOP = r"[:：]\s*(.+?)(?=(?:" + _FIELD_BOUNDARY + r")\s*[:：]|[，。；]|$)"
_IDENT_LINE = {
    label: re.compile(re.escape(label) + _VALUE_STOP) for label in IDENT_LABELS
}

# 正文写法：「…就333（项目名称）（项目编号：444）项目进行竞争性磋商招标」
_PROSE_NAME = re.compile(r"([\u4e00-\u9fa5A-Za-z0-9]{2,60})\s*（项目名称）")
_PROSE_CODE = re.compile(r"项目编号\s*[:：]\s*([A-Za-z0-9\-_/（）()]{2,40})")

# 前导虚词：「就333（项目名称）」里的「就」不属于名称
_LEAD_WORDS = re.compile(r"^[就为受本系是即及与和对将把]")

# 封面式标题行：「某某产业园区智能化系统建设项目 招标文件」
# 有些文件通篇没有「（项目名称）」标记，也没有前附表，项目名只出现在这一行
_TITLE_LINE = re.compile(r"^(?:#+\s*)?(.{2,80}?)\s*(?:招标文件|采购文件|磋商文件|谈判文件|询价文件|响应文件)\s*$")


def _scan_identifiers(text: str) -> dict[str, list[str]]:
    """项目名称 / 编号 / 招标人 / 代理机构的候选，按可信度排序。

    这四个字段直接印在标书封面上，模型分窗阅读时经常把前附表整格内容
    （含「于…之前不得启封」这类句子）当成项目名称，所以单独走一遍结构化扫描。

    表格按「切单元格 → 找字段名列 → 取右边第一个非空格」处理，不用整行正则：
    前附表的款号列形如「第二章第 2.1 款」，中间带空格，整行正则很容易错位。
    """
    buckets: dict[str, list[str]] = {"name": [], "code": [], "tenderer": [], "agency": []}

    def add(target: str, value: str) -> None:
        value = value.strip()
        if value and value not in buckets[target]:
            buckets[target].append(value)

    lines = text.split("\n")
    for line_no, line in enumerate(lines):
        if "|" in line:
            # 表格行：去掉单元格内的字间空格后按字段名精确匹配
            cells = [re.sub(r"\s+", "", cell) for cell in line.split("|")]
            for index, cell in enumerate(cells[:-1]):
                target = IDENT_LABELS.get(cell)
                if target is None:
                    continue
                add(target, next((c for c in cells[index + 1 :] if c), ""))
            continue

        # 正文行：政府采购文件常写成「采  购  人：XXX」，先删字间空格再匹配「标签：值」
        flat = re.sub(r"[ \t　]", "", line)
        for label, target in _IDENT_LABELS_ORDERED:
            match = _IDENT_LINE[label].search(flat)
            if match:
                add(target, match.group(1))

        # 标签与值分两行：「1.采购人信息」下一行才是「名  称：北京市东城区绿化一队」
        if "采购人信息" in flat or "代理机构信息" in flat:
            target = "agency" if "代理" in flat else "tenderer"
            for follow in lines[line_no + 1 : line_no + 4]:
                follow_flat = re.sub(r"[ \t　]", "", follow)
                named = re.match(r"^(?:名称|单位名称)[:：](.{2,60})$", follow_flat)
                if named:
                    add(target, named.group(1))
                    break

    for match in _PROSE_NAME.finditer(text):
        value = _LEAD_WORDS.sub("", match.group(1))
        if value and value not in buckets["name"]:
            buckets["name"].append(value)

    for match in _PROSE_CODE.finditer(text):
        value = match.group(1)
        if value and value not in buckets["code"]:
            buckets["code"].append(value)

    # 兜底：连「（项目名称）」和前附表都没有时，项目名只在封面标题行上
    if not buckets["name"]:
        for row in [line.strip() for line in lines[:20] if line.strip()][:10]:
            match = _TITLE_LINE.match(row)
            if match is None:
                continue
            value = _LEAD_WORDS.sub("", re.sub(r"[#*　\s]+", "", match.group(1)))
            # 「第一章 招标文件」这类章节标题也长得像封面行，用实体词再筛一道
            if not 2 <= len(value) <= 80:
                continue
            if value.startswith(("第", "附件", "目录")):
                continue
            if not re.search(r"项目|工程|采购|系统|服务|建设|改造|养护", value):
                continue
            buckets["name"].append(value)
            break

    return {f"{key}_candidates": values[:10] for key, values in buckets.items()}


# 评分表表头识别：评分办法一章通常是「评分因素 | 分值 | 评分标准」三列表格
_SCORE_ITEM_COLS = ("评分因素", "评分项", "评审因素", "评审项目", "评标因素", "评分内容")
_SCORE_SCORE_COLS = ("分值", "标准分", "满分", "分数", "权重")
_SCORE_CRIT_COLS = ("评分标准", "评审标准", "评分细则", "评审细则", "评分办法")

# 投标文件格式章节：「一、资格证明文件格式」是分组，其下「1 xxx」「1-1 xxx」才是具体材料条目
_DOC_SECTION = re.compile(r"投标文件格式|响应文件格式|投标文件的组成|投标文件组成|响应文件组成")
_DOC_GROUP = re.compile(r"^[一二三四五六七八九十]{1,3}[、.．]\s*(\S.{1,40})$")
_DOC_SUB = re.compile(r"^(\d{1,2}(?:-\d{1,2})?)[、.．]?\s+(\S.{1,40})$")
# 一行里粘了两个条目：「1-1 营业执照等证明文件1-2 投标人资格声明书」
_DOC_GLUED = re.compile(r"(\d{1,2}-\d{1,2})\s*([^\d]{2,40}?)(?=\d{1,2}-\d{1,2}\s|$)")
# 条目名里不该出现的叙述性词：出现说明抓到的是正文段落，不是材料名
_DOC_PROSE = ("按照", "应当", "不得", "投标人应", "采购人应", "本部分", "本规定",
              "以下", "以上", "万元", "请仔细阅读", "应按", "（如", "，")
# 评分表没有独立「分值」列时，分值写在评分标准里：「满分 10 分」「得 5 分」
_SCORE_NUM = re.compile(r"(\d+(?:\.\d+)?)\s*分")
# 材料清单条目应以这些词结尾（投标函 / 开标一览表 / 资格证明 / 承诺书…）
_DOC_TAILS = (
    "函", "表", "书", "证明", "文件", "方案", "清单", "报告",
    "声明", "承诺", "格式", "说明", "授权", "复印件", "材料",
)


def _split_table(block: list[str]) -> list[list[str]]:
    return [[cell.strip() for cell in row.strip().strip("|").split("|")] for row in block]


def _is_separator_row(cells: list[str]) -> bool:
    filled = [c for c in cells if c]
    return bool(filled) and all(re.fullmatch(r":?[-—]{3,}:?", c) for c in filled)


def _parse_score_block(block: list[str]) -> list[dict[str, object]]:
    """从一张表格里解析评分项：找到带「分值」列的表头，再逐行取项名与分值。"""
    rows = _split_table(block)
    header_index = -1
    cols: dict[str, int] = {}
    for index, cells in enumerate(rows):
        if _is_separator_row(cells):
            continue
        found: dict[str, int] = {}
        for col, text in enumerate(cells):
            if any(key in text for key in _SCORE_ITEM_COLS) and "item" not in found:
                found["item"] = col
            if any(key in text for key in _SCORE_SCORE_COLS) and "score" not in found:
                found["score"] = col
            if any(key in text for key in _SCORE_CRIT_COLS) and "criteria" not in found:
                found["criteria"] = col
        # 有的评分表只有「评分因素 | 评分项 | 评分标准」，分值写在标准文字里，也要认
        has_keyword = any(
            any(key in text for key in _SCORE_ITEM_COLS + _SCORE_SCORE_COLS + _SCORE_CRIT_COLS)
            for text in cells
        )
        if has_keyword and ("item" in found or "criteria" in found):
            header_index, cols = index, found
            break
    if header_index < 0:
        return []

    def cell(cells: list[str], key: str) -> str:
        index = cols.get(key)
        return cells[index].strip() if index is not None and index < len(cells) else ""

    items: list[dict[str, object]] = []
    for cells in rows[header_index + 1 :]:
        if _is_separator_row(cells):
            continue
        criteria = cell(cells, "criteria")
        item = cell(cells, "item")
        if len(item) < 2:
            # 评分因素列常被合并留空，项名取评分标准开头那段短语
            item = re.split(r"[（(，,。；;]", criteria)[0].strip()
        if len(item) < 2:
            continue
        score = _as_float(re.sub(r"[^0-9.]", "", cell(cells, "score")))
        if not score:
            found_num = _SCORE_NUM.search(criteria)
            score = float(found_num.group(1)) if found_num else 0.0
        items.append(
            {
                "item": item[:80],
                "max_score": score,
                "criteria": criteria[:400],
                "category": "",
            }
        )
    return items


def _scan_scoring_tables(text: str) -> list[dict[str, object]]:
    """整份文件里所有「带分值列的表格」逐张解析成评分项。"""
    lines = text.split("\n")
    out: list[dict[str, object]] = []
    index = 0
    while index < len(lines):
        if not lines[index].strip().startswith("|"):
            index += 1
            continue
        block: list[str] = []
        while index < len(lines) and lines[index].strip().startswith("|"):
            block.append(lines[index].strip())
            index += 1
        out.extend(_parse_score_block(block))
    return out[:80]


def _scan_document_list(text: str) -> list[str]:
    """「投标文件格式」章节下的材料清单，精确到条目级。

    章节名在目录和正文里各出现一次，目录那条带点线（「第七章 投标文件格式.....61」），
    所以从后往前找第一条不带点线的。章节内部结构是：
        一、资格证明文件格式      ← 分组
        1 满足《政府采购法》第二十二条规定   ← 二级条目
        1-1 营业执照等证明文件     ← 三级条目（有时两个粘在一行）
    输出时给三级条目前缀上分组名，投标专员按这个清单逐项准备即可。
    """
    lines = [line.strip() for line in text.split("\n")]
    headings = [
        index
        for index, line in enumerate(lines)
        if len(line) < 40
        and _DOC_SECTION.search(line)
        and "...." not in line
        and "……" not in line
    ]

    for start in reversed(headings):
        items: list[str] = []
        group = ""
        for line in lines[start + 1 : start + 900]:
            if re.match(r"^第[一二三四五六七八九十]+章", line):
                break
            if not line or len(line) > 80:
                continue

            group_match = _DOC_GROUP.match(line)
            if group_match:
                raw = group_match.group(1).strip(" ：:、.")
                # 只有「…格式」才是分组标题；「一、本规定自发布之日起执行」这类是正文
                if raw.endswith("格式") and len(raw) <= 20:
                    group = raw[:-2].strip(" ：:、.")
                continue

            candidates = _DOC_GLUED.findall(line) or []
            if candidates:
                pairs = [(num, title.strip(" ：:。.")) for num, title in candidates]
            else:
                sub = _DOC_SUB.match(line)
                if not sub:
                    continue
                pairs = [(sub.group(1), sub.group(2).strip(" ：:。."))]

            for number, title in pairs:
                if not (2 <= len(title) <= 40):
                    continue
                if any(word in title for word in _DOC_PROSE):
                    continue
                label = f"{group}：{title}" if group else title
                if label not in items:
                    items.append(label)
            if len(items) >= 40:
                break
        if items:
            return items
    return []


def prescan(text: str, limit: int = 80) -> dict[str, list]:
    """规则预扫描，返回候选清单供 prompt 参考与字段兜底。"""
    stars = _dedup([m.group(0).strip() for m in STAR_PATTERN.finditer(text)])[:limit]
    deadlines = _dedup([m.group(0).strip() for m in DEADLINE_PATTERN.finditer(text)])[:10]
    bonds = _dedup([m.group(0).strip() for m in BOND_PATTERN.finditer(text)])[:10]
    budgets = _dedup([m.group(0).strip() for m in BUDGET_PATTERN.finditer(text)])[:10]
    return {
        "star_candidates": stars,
        "deadline_candidates": deadlines,
        "bond_candidates": bonds,
        "budget_candidates": budgets,
        "scoring_candidates": _scan_scoring_tables(text),
        "document_candidates": _scan_document_list(text),
        **_scan_identifiers(text),
    }


def _dedup(items: list[str], min_len: int = 8) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        key = re.sub(r"\s+", "", item)
        if len(key) < min_len or key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


_SYSTEM = """你是一名从业 15 年的招投标专家，擅长逐条拆解招标文件。
你的任务是从招标文件片段中抽取结构化要素，输出严格的 JSON。

铁律：
1. 只抽取原文中明确出现的内容，禁止推测、禁止补全、禁止编造。
2. 星号项（★/▲）、否决项、实质性要求必须逐字保留原文表述，不得改写、不得概括。
3. 原文没有的信息，字符串填空字符串 ""，数组填空数组 []，不要写 "未提及" 之类的占位词。
4. 项目名称、项目编号、招标人、代理机构只取封面或磋商须知前附表中该字段对应的值。
   不得把表格其它单元格、相邻字段或正文句子拼进来——常见错误是把「封套上应载明的信息」
   整格当成项目名称，结果带出「…于某时之前不得启封」这类句子。
5. star_requirements 只收两类：带 ★/▲ 标记的条款，或明确写出「投标无效 / 否决投标 / 废标 /
   不满足即淘汰」的条款。普通技术参数、评分标准、资格门槛不要放进这里
   （资格放 qualifications，评分放 scoring_items），否则废标清单会长到没人看。
6. scoring_items 必须来自评分办法章节的评分表：一行一个评分项，
   item 填评分因素名称，max_score 填该行分值（纯数字），criteria 填评分标准原文。
   评分表通常是「评分因素 | 分值 | 评分标准」三列表格，逐行读完，不要只取前几行。
7. required_documents 收「投标文件格式」章节里列出的材料条目（如 投标函、开标一览表、
   法定代表人身份证明），一条一项，保留原文名称。
8. 只输出 JSON，不要任何解释文字，不要 Markdown 代码块。"""


_WINDOW_PROMPT = """下面是招标文件的一个片段（第 {idx}/{total} 段）。
{star_hint}
请抽取以下 JSON 结构（字段没有就留空）：

{{
  "project_name": "", "project_code": "", "tenderer": "", "agency": "",
  "budget": "", "bid_deadline": "", "bid_bond": "", "project_scope": "",
  "star_requirements": [{{"content": "原文逐字", "category": "资格|技术|商务|格式|其他"}}],
  "qualifications": [{{"name": "资质名称", "requirement": "原文具体要求", "mandatory": true}}],
  "scoring_items": [{{"category": "商务部分|技术部分|价格部分", "item": "评分项", "max_score": 0, "criteria": "评分标准原文"}}],
  "format_requirements": ["装订/字体/份数/密封等格式要求原文"],
  "required_documents": ["需提交的材料清单项"],
  "response_points": ["必须逐条响应的实质性要求"],
  "notes": ["风险提示，如 缺项将废标"]
}}

=== 招标文件片段 ===
{text}
"""


def _build_hint(prescan_result: dict[str, list]) -> str:
    """把预扫描结果拼成提示块。

    星号项之外，时间节点 / 保证金 / 预算的候选也一并给出：
    这三项是前附表里的固定字段，模型分窗阅读时经常只读到引用句
    （「见磋商须知前附表」）而拿不到真实数值，导致导出标书封面与报价页留空。

    评分项与材料清单同理：它们藏在第四章评分表、第七章格式目录这两张长表格里，
    分窗阅读时最容易被整块跳过，所以解析好之后直接喂给模型。
    """
    blocks: list[str] = []

    if prescan_result.get("star_candidates"):
        sample = "\n".join(f"- {s}" for s in prescan_result["star_candidates"][:40])
        blocks.append(
            "以下是规则预扫描出的疑似星号项/否决项，请优先核对并纳入 star_requirements"
            f"（仍需以片段原文为准）：\n{sample}"
        )
    for key, fields, label in (
        ("deadline_candidates", "bid_deadline", "投标截止时间/开标时间"),
        ("bond_candidates", "bid_bond", "投标保证金金额"),
        ("budget_candidates", "budget", "采购预算/最高限价"),
    ):
        items = prescan_result.get(key) or []
        if not items:
            continue
        sample = "\n".join(f"- {s}" for s in items[:8])
        blocks.append(
            f"以下是规则预扫描出的{label}候选，请据此填写 {fields}"
            f"（仍需以片段原文为准，片段中若无数值请留空）：\n{sample}"
        )

    scoring = prescan_result.get("scoring_candidates") or []
    if scoring:
        sample = "\n".join(
            f"- {item['item']}｜{item['max_score']:g} 分｜{str(item['criteria'])[:50]}"
            for item in scoring[:30]
        )
        blocks.append(
            "以下是规则从评分表格中解析出的候选评分项，请核对后写入 scoring_items"
            f"（item / max_score / criteria 三个字段都要填）：\n{sample}"
        )

    documents = prescan_result.get("document_candidates") or []
    if documents:
        sample = "\n".join(f"- {d}" for d in documents[:30])
        blocks.append(
            "以下是「投标文件格式」章节下的条目，即采购方要求提交的材料清单，"
            f"请写入 required_documents：\n{sample}"
        )
    return ("\n".join(blocks) + "\n") if blocks else ""


def extract(text: str) -> TenderExtraction:
    """完整抽取：分窗 → 逐窗抽取 → 合并。"""
    prescan_result = prescan(text)
    windows = window_text(text, settings.llm_context_chars)
    logger.info("招标文件长度 %s 字符，切分为 %s 个窗口", len(text), len(windows))

    star_hint = _build_hint(prescan_result)
    partials: list[dict] = []
    for idx, window in enumerate(windows, start=1):
        try:
            data = llm.chat_json(
                _SYSTEM,
                _WINDOW_PROMPT.format(idx=idx, total=len(windows), star_hint=star_hint, text=window),
                retries=1,
                max_tokens=min(settings.llm_max_tokens, 8192),
            )
            if isinstance(data, dict):
                partials.append(data)
        except llm.LLMError as exc:
            logger.warning("第 %s/%s 窗口抽取失败: %s", idx, len(windows), exc)

    if not partials:
        raise llm.LLMError("所有片段抽取均失败，请检查模型服务与上下文长度配置")

    return _merge(partials, prescan_result)


def _merge(partials: list[dict], prescan_result: dict[str, list[str]]) -> TenderExtraction:
    merged = TenderExtraction()

    # 标量字段：取第一个非空值
    for field in (
        "project_name",
        "project_code",
        "tenderer",
        "agency",
        "budget",
        "bid_deadline",
        "bid_bond",
        "project_scope",
    ):
        for part in partials:
            value = (part.get(field) or "").strip() if isinstance(part.get(field), str) else ""
            if value:
                setattr(merged, field, value)
                break

    # 模型漏答时用预扫描候选兜底：这三个字段一旦为空，标书封面与报价页就会留空
    _fill_scalars_from_prescan(merged, prescan_result)

    # ---- 星号项 ----
    # 宁可多提示人工复核，不可漏；但"多"要有上限，否则清单长到没人看
    seen_star: set[str] = set()
    for part in partials:
        for raw in _as_list(part.get("star_requirements")):
            content = _text_of(raw, "content")
            if not _keep_star(content):
                continue
            key = re.sub(r"\s+", "", content)[:40]
            if key in seen_star:
                continue
            seen_star.add(key)
            merged.star_requirements.append(
                {
                    "id": f"S{len(merged.star_requirements) + 1}",
                    "content": content,
                    "category": _text_of(raw, "category") or "其他",
                    "is_star": True,
                }
            )

    # 规则预扫描的候选只在模型明显漏抽时兜底：模型已经抽出几十条时再补，
    # 只会把普通技术条款一并塞进来，清单长到没人看，反而削弱废标清单的价值
    if len(merged.star_requirements) < 20:
        for candidate in prescan_result.get("star_candidates", []):
            if len(merged.star_requirements) >= STAR_LIMIT:
                break
            if not _keep_star(candidate):
                continue
            key = re.sub(r"\s+", "", candidate)[:40]
            if key in seen_star:
                continue
            seen_star.add(key)
            merged.star_requirements.append(
                {
                    "id": f"S{len(merged.star_requirements) + 1}",
                    "content": candidate,
                    "category": "其他",
                    "is_star": True,
                }
            )
    merged.star_requirements = merged.star_requirements[:STAR_LIMIT]

    # ---- 资质 ----
    seen_q: set[str] = set()
    for part in partials:
        for raw in _as_list(part.get("qualifications")):
            name = _text_of(raw, "name")
            if not name or name in seen_q:
                continue
            seen_q.add(name)
            merged.qualifications.append(
                {
                    "id": f"Q{len(merged.qualifications) + 1}",
                    "name": name,
                    "requirement": _text_of(raw, "requirement"),
                    "mandatory": bool(raw.get("mandatory", True)) if isinstance(raw, dict) else True,
                }
            )

    # ---- 评分项 ----
    seen_p: set[str] = set()
    for part in partials:
        for raw in _as_list(part.get("scoring_items")):
            item = _text_of(raw, "item")
            if not item or item in seen_p:
                continue
            seen_p.add(item)
            score = raw.get("max_score", 0) if isinstance(raw, dict) else 0
            merged.scoring_items.append(
                {
                    "id": f"P{len(merged.scoring_items) + 1}",
                    "category": _text_of(raw, "category"),
                    "item": item,
                    "max_score": _as_float(score),
                    "criteria": _text_of(raw, "criteria"),
                }
            )

    # 评分表是长表格，分窗时最容易被整块跳过：模型没抽到就用表格解析结果兜底
    if not merged.scoring_items:
        for candidate in prescan_result.get("scoring_candidates") or []:
            item = str(candidate.get("item") or "").strip()
            if not item or item in seen_p:
                continue
            seen_p.add(item)
            merged.scoring_items.append(
                {
                    "id": f"P{len(merged.scoring_items) + 1}",
                    "category": str(candidate.get("category") or ""),
                    "item": item,
                    "max_score": _as_float(candidate.get("max_score")),
                    "criteria": str(candidate.get("criteria") or ""),
                }
            )

    # ---- 字符串数组字段 ----
    for field in (
        "format_requirements",
        "required_documents",
        "response_points",
        "notes",
    ):
        seen: set[str] = set()
        bucket: list[str] = getattr(merged, field)
        for part in partials:
            for raw in _as_list(part.get(field)):
                value = raw.strip() if isinstance(raw, str) else ""
                if len(value) < 2 or value in seen:
                    continue
                seen.add(value)
                bucket.append(value)

    # 材料清单：第七章格式目录若模型没读出来，用章节条目兜底
    if not merged.required_documents:
        merged.required_documents = list(prescan_result.get("document_candidates") or [])[:40]

    return TenderExtraction.model_validate(merged.model_dump())


STAR_LIMIT = 60

# 说明型/元信息句：它们描述"哪些条款是实质性要求"，本身不是实质性要求
_STAR_NOISE = re.compile(
    r"本文件中标识|均为实质性要求|标注.{0,4}的条款|请投标人注意|"
    r"投标人应认真阅读招标文件的全部内容|实质性要求和条件，投标人不得"
)


def _keep_star(content: str) -> bool:
    """星号项过滤：太短的是标题残片，说明型句子不是条款本身。"""
    text = re.sub(r"\s+", "", content or "")
    if len(text) < 12:
        return False
    return not _STAR_NOISE.search(text)


# 招标文件的四个必备章节。缺任何一块，对应的校验能力就会失去依据
_REQUIRED_SECTIONS: tuple[tuple[str, str], ...] = (
    ("评分办法", r"评分办法|评标办法|评分标准|综合评分法|评分因素|评审标准"),
    ("投标文件格式", r"投标文件格式|响应文件格式|投标文件的组成|投标文件组成"),
    ("资格要求", r"资格要求|资格审查|投标人资格|供应商资格"),
    ("采购需求", r"采购需求|技术要求|服务要求|采购标的|项目概况"),
)


def assess_completeness(text: str, extraction: TenderExtraction) -> list[str]:
    """输入完整性检查：这份文件够不够支撑废标清单与评分覆盖。

    用户手里常常只有一个几页的招标公告，而评分办法、投标文件格式、资格要求
    都在完整的招标文件里（往往还要 CA 证书才能下载）。这种情况下抽取结果全是 0，
    合规校验会显示「缺失 0」，看起来像全部通过——这是最危险的一种误读，
    所以必须在界面上明确告警，而不是让人自己从一堆 0 里猜。
    """
    compact = re.sub(r"\s+", "", text)
    missing = [name for name, pattern in _REQUIRED_SECTIONS if not re.search(pattern, compact)]

    warnings: list[str] = []
    if len(missing) >= 2:
        warnings.append(
            f"该文件疑似仅为招标公告或节选：未发现「{'」「'.join(missing)}」相关内容，"
            "废标清单与评分覆盖已失去依据，合规校验结果不可用。"
            "请上传完整招标文件（含评分办法与投标文件格式章节）后重新解析。"
        )
    elif missing:
        warnings.append(
            f"未发现「{missing[0]}」章节，对应内容可能抽取为 0，请确认上传的是完整招标文件。"
        )

    # 原文有、系统没抽到：说明是抽取质量而不是文档问题，同样要说清楚
    if re.search(r"评分办法|评标办法|评分标准|综合评分法|评分因素", compact) and not extraction.scoring_items:
        warnings.append("原文含评分办法，但未抽出评分项，请人工核对评分表。")
    if not extraction.star_requirements:
        warnings.append("未抽到任何实质性条款（星号项），请人工核对原文件是否存在否决性条款。")
    return warnings


def _as_list(value: object) -> list:
    return value if isinstance(value, list) else []


def _text_of(raw: object, key: str) -> str:
    if isinstance(raw, dict):
        value = raw.get(key)
        return value.strip() if isinstance(value, str) else ""
    if isinstance(raw, str) and key == "content":
        return raw.strip()
    return ""


def _as_float(value: object) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


# 金额：「1万元」「98 万元」「1,000,000元」
_AMOUNT_RE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?\s*(?:万元|元))")
# 完整时间：「2026 年 6 月 30 日 15 时 00 分」「2026年6月30日15:00」
_DATETIME_RE = re.compile(
    r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[:：时点]\s*(\d{1,2})\s*分?"
)
# 只有日期：「2026 年 6 月 30 日」
_DATE_RE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")


def _pick_deadline(candidates: list[str]) -> str:
    """从截止时间候选里取第一个带时刻的，退而求其次取只有日期的。"""
    for cand in candidates:
        m = _DATETIME_RE.search(cand)
        if m:
            year, month, day, hour, minute = m.groups()
            return f"{year}年{int(month)}月{int(day)}日{int(hour)}:{minute}"
    for cand in candidates:
        m = _DATE_RE.search(cand)
        if m:
            year, month, day = m.groups()
            return f"{year}年{int(month)}月{int(day)}日"
    return ""


def _pick_amount(candidates: list[str], keywords: tuple[str, ...]) -> str:
    """从候选里取金额，优先取紧跟关键词的那个，避免拿到同段的其它数字。"""
    for cand in candidates:
        for keyword in keywords:
            m = re.search(keyword + r"[^0-9]{0,10}" + r"([0-9][0-9,]*(?:\.[0-9]+)?\s*(?:万元|元))", cand)
            if m:
                return re.sub(r"\s+", "", m.group(1))
        m = _AMOUNT_RE.search(cand)
        if m:
            return re.sub(r"\s+", "", m.group(1))
    return ""


def _normalize_deadline(value: str, candidates: list[str]) -> str:
    """截止时间只保留日期与时刻，取不到就退回候选。"""
    m = _DATETIME_RE.search(value)
    if m:
        year, month, day, hour, minute = m.groups()
        return f"{year}年{int(month)}月{int(day)}日{int(hour)}:{minute}"
    m = _DATE_RE.search(value)
    if m:
        year, month, day = m.groups()
        return f"{year}年{int(month)}月{int(day)}日"
    return _pick_deadline(candidates) or value


def _normalize_amount(value: str, candidates: list[str], keywords: tuple[str, ...]) -> str:
    """金额字段只应包含一个金额。

    模型偶尔会把后续几行粘进来（「预算：860 万元 投标截止时间：… 保证金：10 万元」），
    这种值出现在封面比留空更难发现，所以金额个数不为 1 时改用规则候选。
    """
    amounts = _AMOUNT_RE.findall(value)
    if len(amounts) == 1:
        return re.sub(r"\s+", "", amounts[0])
    return _pick_amount(candidates, keywords) or value


# 名称类字段里出现这些词，说明抓到的是表格行或正文句，不是字段值
_IDENT_REJECT = re.compile(r"款|项目名称|项目编号|采购人|招标人|代理机构|[，。；]")
_CJK = re.compile(r"[\u4e00-\u9fa5]")


def _clean_identifier(value: str, max_len: int, *, allow_cjk: bool = True) -> str:
    # 「北京市昌平区城南街道办事处（以下简称采购人）」：括号是说明不是名称。
    # 必须在去掉首尾括号之前摘掉，否则「）���被 strip 掉后这段说明就留在值里，
    # 命中下面的 _IDENT_REJECT，整个招标人字段被丢掉。
    text = re.sub(r"[（(](?:以下简称|下称|简称)[^）)]*[）)]\s*$", "", (value or "").strip())
    text = re.sub(r"\s+", "", text.strip("　 |（）()【】[]：:，,、;；"))
    # PDF 抽取常把下一行的小标题粘到值尾，如「…有限公司目录」
    text = re.sub(r"(?:目录|招标公告|招标文件|投标邀请|正文)+$", "", text)
    if not text or "|" in text or len(text) > max_len:
        return ""
    if _IDENT_REJECT.search(text):
        return ""
    if not allow_cjk and _CJK.search(text):
        return ""
    return text


def _normalize_identifier(
    value: str, candidates: list[str], max_len: int, *, allow_cjk: bool = True
) -> str:
    """洗掉封面字段里的拼接串；洗不干净就退回结构化候选，再不行就留空。"""
    cleaned = _clean_identifier(value, max_len, allow_cjk=allow_cjk)
    if cleaned:
        return cleaned
    for candidate in candidates:
        cleaned = _clean_identifier(candidate, max_len, allow_cjk=allow_cjk)
        if cleaned:
            return cleaned
    return ""


def _fill_scalars_from_prescan(merged: TenderExtraction, prescan_result: dict[str, list[str]]) -> None:
    """把关键标量补齐并归一。

    模型漏答时用规则候选兜底；模型答了但格式脏（多个金额、夹带后文、整格表格）
    时也按候选纠正——这些字段会直接印在标书封面上，错一个字整份文件都不能交。
    """
    merged.bid_deadline = _normalize_deadline(
        merged.bid_deadline, prescan_result.get("deadline_candidates") or []
    )
    merged.bid_bond = _normalize_amount(
        merged.bid_bond,
        prescan_result.get("bond_candidates") or [],
        ("保证金金额", "保证金数额", "保证金"),
    )
    merged.budget = _normalize_amount(
        merged.budget,
        prescan_result.get("budget_candidates") or [],
        ("采购预算", "项目预算", "预算金额", "最高限价", "招标控制价", "采购控制价"),
    )
    merged.project_name = _normalize_identifier(
        merged.project_name, prescan_result.get("name_candidates") or [], 80
    )
    merged.project_code = _normalize_identifier(
        merged.project_code,
        prescan_result.get("code_candidates") or [],
        40,
        allow_cjk=False,
    )
    merged.tenderer = _normalize_identifier(
        merged.tenderer, prescan_result.get("tenderer_candidates") or [], 60
    )
    merged.agency = _normalize_identifier(
        merged.agency, prescan_result.get("agency_candidates") or [], 60
    )


def to_json(extraction: TenderExtraction) -> str:
    return json.dumps(extraction.model_dump(), ensure_ascii=False)


def from_json(raw: str) -> TenderExtraction:
    if not raw or raw.strip() in {"", "{}"}:
        return TenderExtraction()
    try:
        return TenderExtraction.model_validate(json.loads(raw))
    except (json.JSONDecodeError, ValueError):
        logger.warning("抽取结果反序列化失败，返回空结构")
        return TenderExtraction()

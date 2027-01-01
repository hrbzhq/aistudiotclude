"""事实核对：正文里的具体事实必须有出处，否则不许带出去。

为什么需要这一层：
生成模型的头号风险不是「写得不好」，而是**写到素材里没有的数字**——
合同金额、证书编号、有效期、下浮率。这类编造在标书里是法律风险，
而且模型自己不会承认。Prompt 里写「禁止编造」只能降低概率，无法归零，
所以这里做**确定性的后处理**：

1. 允许的事实来源只有两处，都由系统掌控
   - 企业知识库的全部切片
   - 招标文件原文
2. 正文里出现、但在上述来源中找不到的金额/日期/证书编号/百分比，
   一律记为「无出处事实」
3. 默认动作是**遮罩**：换成 `【待补充：金额（原写 486 万元，素材中无出处）】`。
   这样隐性风险变成显性待办，导出前必须人工处理；原值保留在占位里便于核对，
   同时记录到 `BidSection.fact_warnings` 供界面展示。
4. 关掉自动遮罩时，导出会被拦截（`fact_block_export`），必须人工确认后才能出件。

注意这是**可判定的比对**，不是语义核对：素材里换个写法的正确事实也可能被遮罩，
所以遮罩结果必须人工过一遍。它的价值是把「核对整篇标书」缩成「核对几十个词」。
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections import OrderedDict

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import BidProject, BidSection, KnowledgeChunk, Tender

logger = logging.getLogger(__name__)

# 正文里的待补充占位，其中的内容不算编造
PLACEHOLDER_RE = re.compile(r"【待补充[^】]*】")

# 需要核对出处的事实类型。与验收脚本共用同一份定义，避免两套口径。
FACT_PATTERNS: "OrderedDict[str, re.Pattern[str]]" = OrderedDict([
    ("金额", re.compile(r"\d+(?:\.\d+)?\s*万元")),
    ("日期", re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?")),
    ("证书编号", re.compile(r"[A-Z]{1,6}[-_]?\d{4,}[A-Z0-9\-_]*")),
    ("百分比", re.compile(r"\d+(?:\.\d+)?\s*%")),
])

_PUNCT = re.compile(r"[\s\u3000，。、；：！？“”‘’（）《》〈〉【】…—\-_,.;:!?()\[\]\"'/\\*]+")


def norm(text: str) -> str:
    """归一化：全角转半角、去标点空白、转小写。"""
    return _PUNCT.sub("", unicodedata.normalize("NFKC", str(text or ""))).lower()


def build_corpus(db: Session, project: BidProject) -> str:
    """允许的事实来源：知识库全部切片 + 招标文件原文。"""
    parts: list[str] = list(db.execute(select(KnowledgeChunk.text)).scalars().all())
    tender = db.get(Tender, project.tender_id)
    if tender is not None and (tender.raw_text or "").strip():
        parts.append(tender.raw_text)
    return "\n".join(parts)


def scan(
    text: str,
    corpus: str,
    relations: bool = True,
    arithmetic: bool = True,
) -> list[dict]:
    """列出正文里找不到出处的事实。占位符内的内容不计。

    - `relations=True`：追加关联校验（factgraph），金额/编号真实但挂错主体也算无出处
    - `arithmetic=True`：追加算术校验（arith），分项对不上合计、单价乘数量不符、
      大小写金额不一致。**算术问题不遮罩**，只标记并拦截导出——因为无从判断哪个数错了
    """
    corpus_n = norm(corpus)
    cleaned = PLACEHOLDER_RE.sub("", text or "")
    findings: list[dict] = []
    seen: set[tuple[str, str]] = set()

    for label, pattern in FACT_PATTERNS.items():
        for raw in pattern.findall(cleaned):
            token = norm(raw)
            if len(token) < 3 or token in corpus_n:
                continue
            key = (label, token)
            if key in seen:
                continue
            seen.add(key)
            findings.append({"type": label, "value": raw.strip(), "reason": "unverified"})

    if relations:
        # 延迟导入：factgraph 依赖本模块的规则定义，直接互相 import 会成环
        from . import factgraph

        for item in factgraph.mismatches(text or "", corpus):
            key = (item["type"], norm(item["value"]))
            if key in seen:
                continue
            seen.add(key)
            findings.append(item)

    if arithmetic:
        from . import arith

        for item in arith.check(text or ""):
            findings.append(item)

    return findings


def mask(text: str, findings: list[dict]) -> tuple[str, list[dict]]:
    """把无出处的事实替换成待补充占位，保留原值便于人工核对。"""
    if not findings:
        return text, []

    detail = {(item["type"], norm(item["value"])): item for item in findings}
    spans: list[tuple[int, int, str, str]] = []
    for label, pattern in FACT_PATTERNS.items():
        for match in pattern.finditer(text or ""):
            if (label, norm(match.group())) in detail:
                spans.append((match.start(), match.end(), label, match.group()))

    spans.sort(key=lambda item: item[0])
    pieces: list[str] = []
    applied: list[dict] = []
    cursor = 0
    for start, end, label, raw in spans:
        if start < cursor:  # 与前一个替换区间重叠，跳过
            continue
        item = detail.get((label, norm(raw)), {})
        if item.get("reason") == "mismatch":
            reason = f"与「{item.get('subject', '')}」在素材中无对应记录"
        else:
            reason = "素材中无出处"
        pieces.append(text[cursor:start])
        pieces.append(f"【待补充：{label}（原写 {raw.strip()}，{reason}）】")
        cursor = end
        applied.append({**item, "type": label, "value": raw.strip(), "masked": True})
    pieces.append(text[cursor:])

    return "".join(pieces), applied


def apply(db: Session, section: BidSection, corpus: str | None = None) -> list[dict]:
    """对单章执行核对；开启自动遮罩时直接改写正文。返回命中的事实列表。"""
    if not settings.fact_check_enabled:
        section.fact_warnings = ""
        return []

    if corpus is None:
        corpus = build_corpus(db, section.project)

    findings = scan(section.content or "", corpus)
    if not findings:
        section.fact_warnings = ""
        return []

    # 算术问题遮罩不了：不知道该改哪个数，只能标记出来拦在导出前
    maskable = [item for item in findings if item.get("reason") != "arithmetic"]
    marked = [{"masked": False, **item} for item in findings if item.get("reason") == "arithmetic"]

    if settings.fact_auto_mask:
        masked, applied = mask(section.content or "", maskable)
        section.content = masked
        section.word_count = len(masked)
        warnings = applied + marked
        section.fact_warnings = json.dumps(warnings, ensure_ascii=False)
        if applied or marked:
            logger.warning(
                "章节「%s」：遮罩 %s 处无出处事实，标记 %s 处算术问题",
                section.title,
                len(applied),
                len(marked),
            )
        return warnings

    section.fact_warnings = json.dumps(findings, ensure_ascii=False)
    logger.warning("章节「%s」有 %s 处待处理问题，导出将被拦截", section.title, len(findings))
    return findings


def reevaluate(db: Session, section: BidSection, corpus: str | None = None) -> list[dict]:
    """带还原的重新核对：先把占位还原成原值，再按当前素材重判。

    为什么需要它：事实是在生成那一刻判定的，那时知识库可能还没录素材，
    于是「486 万元」被遮罩成待补充。事后把业绩材料录进知识库，如果只跑 apply()，
    正文里的占位符会被 PLACEHOLDER_RE 直接跳过，永远判不出「现在有出处了」——
    素材补得再全也不会解锁。所以重新核对必须先还原再判。
    """
    return _reevaluate_detail(db, section, corpus)[0]


def _reevaluate_detail(
    db: Session, section: BidSection, corpus: str | None = None
) -> tuple[list[dict], list[str]]:
    """重新核对的内部实现，顺带返回「被还原的原值」列表供统计放行条数。"""
    if not settings.fact_check_enabled:
        section.fact_warnings = ""
        return [], []

    if corpus is None:
        corpus = build_corpus(db, section.project)

    restored, values = _restore_for_recheck(section.content or "")
    if restored != (section.content or ""):
        section.content = restored

    return apply(db, section, corpus), values


_RAW_VALUE_RE = re.compile(r"原写\s*([^，）]+)")


def _restore_for_recheck(text: str) -> tuple[str, list[str]]:
    """重新核对前的还原：有原值的放回原值，没有原值的占位原样保留。

    arith.restore_placeholders() 是为算术校验写的，无原值的占位会被替换成空字符串，
    直接拿来用会把这些待补充项静默删掉——占位是留给人填的活口，不能因为重跑一次就没了。
    """

    def _repl(match: re.Match[str]) -> str:
        raw = _RAW_VALUE_RE.search(match.group())
        if raw is None:
            return match.group()
        value = raw.group(1).strip()
        values.append(value)
        return value

    values: list[str] = []
    return PLACEHOLDER_RE.sub(_repl, text or ""), values


def apply_project(db: Session, project: BidProject) -> dict:
    """对整个项目重跑核对（用于清理历史数据、补录素材后解锁、改配置后补跑）。

    返回的统计按「条」计而不是按「先后差」计：before/after 是占位总数，
    unlocked 是原本被遮罩、这次因为素材里有出处而被放行的条数，
    remasked 是还原后仍然查不到出处、重新遮回去的条数。
    这样补了素材只解锁一部分时，也能看出「放行了 3 条、还差 2 条」。
    """
    corpus = build_corpus(db, project)
    total = 0
    touched = 0
    unlocked = 0
    remasked = 0
    before = sum(len(PLACEHOLDER_RE.findall(s.content or "")) for s in project.sections)
    for section in project.sections:
        applied, restored_values = _reevaluate_detail(db, section, corpus)
        if applied:
            total += len(applied)
            touched += 1
        if restored_values:
            # 占位被去掉后，原值要么留在正文里（有出处，放行），要么又被遮回去
            body = norm(PLACEHOLDER_RE.sub("", section.content or ""))
            freed = sum(1 for value in restored_values if norm(value) in body)
            unlocked += freed
            remasked += len(restored_values) - freed
    db.commit()
    after = sum(len(PLACEHOLDER_RE.findall(s.content or "")) for s in project.sections)
    return {
        "sections_affected": touched,
        "facts_masked": total,
        "placeholders_before": before,
        "placeholders_after": after,
        "unlocked": unlocked,
        "remasked": remasked,
    }


def load_warnings(section: BidSection) -> list[dict]:
    if not section.fact_warnings:
        return []
    try:
        items = json.loads(section.fact_warnings)
    except (TypeError, ValueError):
        return []
    return items if isinstance(items, list) else []


def unhandled(project: BidProject) -> list[dict]:
    """尚未处理的疑似编造事实（关闭自动遮罩时才会有），用于导出拦截。"""
    blocked: list[dict] = []
    for section in project.sections:
        for item in load_warnings(section):
            if not item.get("masked"):
                blocked.append({"section": section.title, **item})
    return blocked


def pending_placeholders(project: BidProject) -> list[dict]:
    """正文里仍留着的【待补充】占位。遮罩只标记「这里缺出处」，没填就不算完成。"""
    pending: list[dict] = []
    for section in project.sections:
        found = PLACEHOLDER_RE.findall(section.content or "")
        if found:
            pending.append({"section": section.title, "count": len(found), "sample": found[0][:60]})
    return pending

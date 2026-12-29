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

STAR_PATTERN = re.compile(
    r"[^\n]{0,300}?(?:[★▲]|\*{1,2}\s*(?=\d)|否决(?:其)?投标|视为无效|按无效标处理|实质性要求)[^\n]{0,300}",
)

DEADLINE_PATTERN = re.compile(
    r"[^\n]{0,60}?(?:投标截止时间|递交投标文件截止时间|开标时间)[^\n]{0,80}"
)

BOND_PATTERN = re.compile(r"[^\n]{0,60}?(?:投标保证金|保证金金额)[^\n]{0,100}")


def prescan(text: str, limit: int = 80) -> dict[str, list[str]]:
    """规则预扫描，返回候选清单供 prompt 参考。"""
    stars = _dedup([m.group(0).strip() for m in STAR_PATTERN.finditer(text)])[:limit]
    deadlines = _dedup([m.group(0).strip() for m in DEADLINE_PATTERN.finditer(text)])[:10]
    bonds = _dedup([m.group(0).strip() for m in BOND_PATTERN.finditer(text)])[:10]
    return {"star_candidates": stars, "deadline_candidates": deadlines, "bond_candidates": bonds}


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
4. 只输出 JSON，不要任何解释文字，不要 Markdown 代码块。"""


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


def extract(text: str) -> TenderExtraction:
    """完整抽取：分窗 → 逐窗抽取 → 合并。"""
    prescan_result = prescan(text)
    windows = window_text(text, settings.llm_context_chars)
    logger.info("招标文件长度 %s 字符，切分为 %s 个窗口", len(text), len(windows))

    partials: list[dict] = []
    for idx, window in enumerate(windows, start=1):
        star_hint = ""
        if prescan_result["star_candidates"]:
            sample = "\n".join(f"- {s}" for s in prescan_result["star_candidates"][:40])
            star_hint = (
                "以下是规则预扫描出的疑似星号项/否决项，请优先核对并纳入 star_requirements"
                f"（仍需以片段原文为准）：\n{sample}\n"
            )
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

    # ---- 星号项 ----
    seen_star: set[str] = set()
    for part in partials:
        for raw in _as_list(part.get("star_requirements")):
            content = _text_of(raw, "content")
            if not content:
                continue
            key = re.sub(r"\s+", "", content)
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

    # 规则预扫描的候选若模型漏掉，作为兜底补进来（宁可多提示人工复核，不可漏）
    for candidate in prescan_result.get("star_candidates", []):
        if len(merged.star_requirements) >= 120:
            break
        key = re.sub(r"\s+", "", candidate)
        if any(key in re.sub(r"\s+", "", s["content"]) or re.sub(r"\s+", "", s["content"]) in key
               for s in merged.star_requirements):
            continue
        merged.star_requirements.append(
            {
                "id": f"S{len(merged.star_requirements) + 1}",
                "content": candidate,
                "category": "其他",
                "is_star": True,
            }
        )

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

    return TenderExtraction.model_validate(merged.model_dump())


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

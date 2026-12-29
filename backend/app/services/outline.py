"""目录规划：把招标要求转成标书章节骨架。

输出为扁平列表（用 level 表达层级），比嵌套结构更抗模型输出波动。
关键设计：把每一条星号项/评分点强制分配到某个章节，
形成「要求 → 章节」的显式映射，供后续生成与合规校验共用。
"""

from __future__ import annotations

import logging

from ..config import settings
from ..schemas import TenderExtraction
from . import llm

logger = logging.getLogger(__name__)

_SYSTEM = """你是资深投标总监，负责编制投标文件的响应目录。
你的目标是让评标专家能最快找到每一个得分点和每一条强制要求的响应位置。

铁律：
1. 目录必须完整覆盖招标文件列出的全部星号项、实质性要求和评分点。
2. 章节标题要专业、具体，禁止出现「其他」「待定」这类空标题。
3. 每一个星号项编号都必须出现在某个章节的 requirement_refs 中，不能遗漏。
4. 只输出 JSON，不要解释文字，不要 Markdown 代码块。"""

_PROMPT = """请为下面这个招标项目编制投标文件目录。

## 项目信息
项目名称：{project_name}
招标人：{tenderer}
招标范围：{scope}

## 星号项/否决项清单（必须逐条有归属章节）
{stars}

## 评分项清单（尽可能让高分项有独立章节）
{scoring}

## 招标文件要求的投标文件组成
{required_docs}

## 需逐条响应的实质性要求
{response_points}

## 格式要求
{format_reqs}

请输出如下 JSON：

{{
  "outline": [
    {{
      "level": 1,
      "title": "第一章 投标函及商务响应",
      "intent": "本章要达成的写作目的，一句话",
      "requirement_refs": ["S1", "Q2"]
    }},
    {{
      "level": 2,
      "title": "1.1 投标函",
      "intent": "……",
      "requirement_refs": []
    }}
  ]
}}

要求：
- level 只能是 1 或 2，最多两级
- 章节数量控制在 8~25 个之间，覆盖全部要求但不许注水
- requirement_refs 只能填上面清单里出现过的编号（S1/S2…、Q1…、P1…）
- 一级章节用于「商务部分/技术部分/报价部分」这类大块，二级章节用于具体响应内容
"""


def build_outline(
    extraction: TenderExtraction,
    project_name: str,
    extra_note: str = "",
) -> list[dict]:
    """生成目录，返回 [{seq, level, title, intent, requirement_refs}]。"""
    stars = "\n".join(
        f"- {s.id} [{s.category}] {s.content}" for s in extraction.star_requirements
    ) or "（无）"
    scoring = "\n".join(
        f"- {p.id} [{p.category}] {p.item}（{p.max_score}分）{p.criteria[:120]}"
        for p in extraction.scoring_items
    ) or "（无）"
    required_docs = "\n".join(f"- {d}" for d in extraction.required_documents) or "（无）"
    response_points = "\n".join(f"- {r}" for r in extraction.response_points) or "（未识别）"
    format_reqs = "\n".join(f"- {f}" for f in extraction.format_requirements) or "（无）"

    prompt = _PROMPT.format(
        project_name=project_name or extraction.project_name or "（未知）",
        tenderer=extraction.tenderer or "（未知）",
        scope=extraction.project_scope[:800] or "（未知）",
        stars=stars,
        scoring=scoring,
        required_docs=required_docs,
        response_points=response_points,
        format_reqs=format_reqs,
    )
    if extra_note:
        prompt += f"\n\n## 额外要求\n{extra_note}"

    data = llm.chat_json(_SYSTEM, prompt, retries=1, max_tokens=min(settings.llm_max_tokens, 8192))
    raw_outline = data.get("outline") if isinstance(data, dict) else None
    if not isinstance(raw_outline, list) or not raw_outline:
        raise llm.LLMError(f"目录生成结果为空或格式错误: {str(data)[:300]}")

    valid_refs = (
        {s.id for s in extraction.star_requirements}
        | {q.id for q in extraction.qualifications}
        | {p.id for p in extraction.scoring_items}
    )

    sections: list[dict] = []
    for idx, item in enumerate(raw_outline):
        if not isinstance(item, dict):
            continue
        title = (item.get("title") or "").strip()
        if not title:
            continue
        level = item.get("level", 1)
        level = int(level) if isinstance(level, (int, float, str)) and str(level).isdigit() else 1
        refs = [r for r in _as_list(item.get("requirement_refs")) if r in valid_refs]
        sections.append(
            {
                "seq": idx,
                "level": 1 if level <= 1 else 2,
                "title": title[:480],
                "intent": (item.get("intent") or "").strip()[:1000],
                "requirement_refs": ",".join(dict.fromkeys(refs)),
            }
        )

    if not sections:
        raise llm.LLMError("目录生成结果未包含有效章节")

    return sections


def _as_list(value: object) -> list:
    return value if isinstance(value, list) else []

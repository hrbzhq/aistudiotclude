"""章节生成与 AI 改写。

两条铁律写进 prompt：
1. 禁止编造 —— 资质编号、证书有效期、合同金额、业绩数据必须来自知识库素材，
   没有就写【待补充：xxx】占位，绝不虚构。
2. 逐条响应 —— 章节绑定的星号项/评分点必须显式回应，不得回避。

素材来源：knowledge.search() 的 RAG 检索结果。
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from ..config import settings
from ..models import BidProject, BidSection, Tender
from ..schemas import TenderExtraction
from . import knowledge, llm

logger = logging.getLogger(__name__)

_SYSTEM = """你是一名专业投标文件撰写专家，熟悉中国招投标法规与评标规则。
你写的每一段内容都要服务于「拿到这一项的分数」或「证明满足这一条强制要求」。

不可违反的规则：
1. 严禁编造任何事实性数据：资质证书编号、发证机关、有效期、合同金额、项目名称、
   客户名称、人员姓名、日期、业绩数量。素材里没有的，一律写成
   【待补充：需要填写的内容】占位，不要猜、不要凑、不要写「假设」。
2. 只使用提供的参考素材和项目信息，不要引入外部知识冒充本企业情况。
3. 章节要求响应的星号项/评分点，必须在正文中明确、正面地予以响应。
4. 语言风格：正式、客观、简洁，符合投标文件公文体。不用感叹号，不用营销话术。
5. 直接输出正文，不要写「以下是」「本章将」这类引导语，不要输出 Markdown 标题符号
   （章节标题由系统生成），不要重复章节标题。
6. 段落之间用空行分隔，可用 1. 2. 3. 编号罗列，可用「（一）」层级。"""

_GENERATE_PROMPT = """请撰写投标文件中的指定章节。

## 项目信息
项目名称：{project_name}
招标人：{tenderer}
项目概况：{scope}

## 本章节
标题：{title}
层级：{level}
写作目的：{intent}

## 本章必须响应的招标要求
{requirements}

## 参考素材（来自本企业知识库，只能使用这些事实性信息）
{context}

{extra}

## 写作要求
- 目标字数：约 {words} 字（可上下浮动 20%）
- 条款式响应优先：先给出满足/优于的明确结论，再展开说明
- 涉及具体数据但素材中没有的，写【待补充：xxx】
- 不要重复章节标题，直接开始写正文"""

_REWRITE_PROMPT = """请按下面的要求改写这一章节内容。

## 章节标题
{title}

## 改写要求
{instruction}

## 原文
{content}

## 要求
- 保持事实性内容不变，不得新增原文和素材中都没有的具体数据
- 直接输出改写后的完整正文，不要解释改了什么"""


def generate_section_content(
    db: Session,
    section: BidSection,
    project: BidProject,
    tender: Tender,
    extraction: TenderExtraction,
    *,
    words: int | None = None,
    top_k: int | None = None,
    extra_instruction: str = "",
) -> str:
    """生成单章节正文。"""
    words = words or settings.section_default_words
    requirements = _requirement_text(extraction, section.requirement_refs)

    # 检索素材：章节标题 + 写作目的 + 关联要求 一起作为查询，提升召回准确度
    query = " ".join(
        part for part in (section.title, section.intent, requirements[:300]) if part
    )
    hits = knowledge.search(db, query, top_k=top_k)
    context = knowledge.format_context(hits)

    extra = ""
    if extra_instruction:
        extra = f"## 额外写作要求\n{extra_instruction}"
    if section.requirement_refs:
        extra += f"\n\n（本章关联要求编号：{section.requirement_refs}）"

    prompt = _GENERATE_PROMPT.format(
        project_name=extraction.project_name or project.name,
        tenderer=extraction.tenderer or "（未知）",
        scope=extraction.project_scope[:1000] or "（未提取到项目概况）",
        title=section.title,
        level=section.level,
        intent=section.intent or "（无特别说明）",
        requirements=requirements,
        context=context,
        extra=extra,
        words=words,
    )

    return llm.chat(
        [
            {"role": "system", "content": _SYSTEM_SECTION(section.level)},
            {"role": "user", "content": prompt},
        ],
        temperature=0.35,
    )


def rewrite_section_content(
    section: BidSection,
    instruction: str,
    extraction: TenderExtraction,
) -> str:
    """按指令改写已有内容。"""
    if not section.content.strip():
        raise llm.LLMError("该章节还没有内容，请先生成")

    requirements = _requirement_text(extraction, section.requirement_refs)
    system = _SYSTEM_SECTION(section.level)
    prompt = _REWRITE_PROMPT.format(
        title=section.title,
        instruction=instruction + (f"\n\n本章仍需响应的要求：\n{requirements}" if requirements else ""),
        content=section.content,
    )
    return llm.chat(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        temperature=0.3,
    )


def _SYSTEM_SECTION(level: int) -> str:
    if level > 1:
        return _SYSTEM + "\n\n注意：这是二级小节，篇幅要精炼聚焦，不要写成一整章。"
    return _SYSTEM


def _requirement_text(extraction: TenderExtraction, refs_csv: str) -> str:
    """把章节关联的要求编号还原成可读文本。"""
    refs = [r.strip() for r in (refs_csv or "").split(",") if r.strip()]
    if not refs:
        return "（本章无强制绑定的星号项，按常规投标文件规范撰写）"

    star_map = {s.id: s for s in extraction.star_requirements}
    qual_map = {q.id: q for q in extraction.qualifications}
    score_map = {p.id: p for p in extraction.scoring_items}

    lines: list[str] = []
    for ref in refs:
        if ref in star_map:
            star = star_map[ref]
            lines.append(f"- [{star.id}] 星号项（{star.category}）：{star.content}")
        elif ref in qual_map:
            qual = qual_map[ref]
            tag = "强制" if qual.mandatory else "非强制"
            lines.append(f"- [{qual.id}] 资质要求（{tag}）：{qual.name} —— {qual.requirement}")
        elif ref in score_map:
            item = score_map[ref]
            lines.append(
                f"- [{item.id}] 评分项（{item.category}，{item.max_score} 分）："
                f"{item.item} —— {item.criteria}"
            )

    return "\n".join(lines) if lines else "（关联要求编号未匹配到具体条款，请按招标文件通用要求撰写）"


def progress_summary(project: BidProject, limit: int = 3000) -> str:
    """已写章节清单，用于让模型了解前文脉络，避免内容重复。"""
    done = [s for s in project.sections if s.content.strip()]
    if not done:
        return "（尚未撰写任何章节）"

    lines = [f"- {s.title}（{s.word_count} 字）" for s in done]
    text = "\n".join(lines)
    return text[:limit]

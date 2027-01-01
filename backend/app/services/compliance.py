"""合规校验：逐条检查星号项/否决项是否在标书中得到响应。

这是整个系统里「防废标」的核心闸门。设计原则：
宁可报「缺失」让业务人员人工复核，也不要漏报。
判定依据是章节内容，不看章节标题猜测。
"""

from __future__ import annotations

import json
import logging

from sqlalchemy.orm import Session

from ..models import BidProject, BidSection
from ..schemas import ComplianceItemOut, ComplianceReport, TenderExtraction
from . import llm

logger = logging.getLogger(__name__)

BATCH_SIZE = 8
SECTION_EXCERPT = 1500

_SYSTEM = """你是投标文件合规审查专家，负责在标书递交前做废标风险体检。

判定标准：
- covered：章节内容中明确、正面地响应了该要求，有可核查的表述
- partial：有涉及但不完整，或表述含糊（如只写了「满足要求」却没有实质内容）
- missing：找不到任何响应表述

判定要严格：
1. 只写「我方完全响应」「完全满足」这类空话，无实质证据的，判 partial。
2. 仅在标题出现相关字样、正文毫无内容的，判 missing。
3. 引用其他章节可覆盖的，需在 evidence 中指明。

只输出 JSON，不要解释文字，不要 Markdown 代码块。"""

_PROMPT = """请审查以下招标要求是否在标书中得到响应。

## 标书目录
{outline}

## 待审查的要求
{requirements}

## 各要求关联章节的正文摘录
{excerpts}

请输出 JSON：

{{
  "results": [
    {{
      "requirement_id": "S1",
      "status": "covered|partial|missing",
      "evidence": "支撑判断的关键原文摘录，最多80字；missing 时填空字符串",
      "section_id": 12
    }}
  ]
}}

要求：results 必须覆盖上面列出的每一条要求，一条都不能少。section_id 填最有代表性的章节 id，
找不到就填 null。"""


def check_compliance(
    db: Session,
    project: BidProject,
    extraction: TenderExtraction,
) -> ComplianceReport:
    """对全部星号项做覆盖度审查。"""
    sections: list[BidSection] = list(project.sections)
    if not sections:
        raise llm.LLMError("标书还没有章节，请先生成目录")

    outline = "\n".join(
        f"- [id={s.id}][L{s.level}] {s.title}"
        + (f"（关联要求 {s.requirement_refs}）" if s.requirement_refs else "")
        + ("（空章节）" if not s.content.strip() else "")
        for s in sections
    )

    ref_map = _build_ref_map(sections)
    results: list[ComplianceItemOut] = []
    requirements = extraction.star_requirements

    # 一条星号项都没有时，"缺失 0 条"是假象：真正的问题是没东西可校验，
    # 而不是标书做得合规。必须把结论标成不可用，否则界面一片绿色最误导人。
    if not requirements:
        return _insufficient_input(db, project, sections)

    for start in range(0, len(requirements), BATCH_SIZE):
        batch = requirements[start : start + BATCH_SIZE]
        req_text = "\n".join(
            f"- {r.id} [{r.category}] {r.content}" for r in batch
        )
        excerpts = _build_excerpts(batch, ref_map)

        prompt = _PROMPT.format(outline=outline[:4000], requirements=req_text, excerpts=excerpts)

        judged: dict[str, dict] = {}
        try:
            data = llm.chat_json(_SYSTEM, prompt, retries=1)
            for row in data.get("results", []) if isinstance(data, dict) else []:
                if isinstance(row, dict) and row.get("requirement_id"):
                    judged[str(row["requirement_id"])] = row
        except llm.LLMError as exc:
            logger.warning("合规校验批次失败: %s", exc)

        for req in batch:
            row = judged.get(req.id, {})
            status = str(row.get("status", "")).lower()
            if status not in {"covered", "partial", "missing"}:
                # 模型没给出有效判断，保守地当作需要人工复核
                status = "partial" if ref_map.get(req.id) else "missing"

            section_id = row.get("section_id")
            if not isinstance(section_id, int):
                bound = ref_map.get(req.id) or []
                section_id = bound[0].id if bound else None

            results.append(
                ComplianceItemOut(
                    requirement_id=req.id,
                    content=req.content,
                    category=req.category,
                    status=status,
                    evidence=str(row.get("evidence") or "")[:300],
                    section_id=section_id,
                )
            )

    report = ComplianceReport(
        total=len(results),
        covered=sum(1 for r in results if r.status == "covered"),
        partial=sum(1 for r in results if r.status == "partial"),
        missing=sum(1 for r in results if r.status == "missing"),
        items=results,
    )

    project.compliance_json = json.dumps(report.model_dump(), ensure_ascii=False)
    db.commit()
    return report


def _insufficient_input(
    db: Session, project: BidProject, sections: list[BidSection]
) -> ComplianceReport:
    """没有可校验的星号项时，明确返回「结论不可用」，而不是一份全零的合格报告。"""
    tender = getattr(project, "tender", None)
    warning = (getattr(tender, "parse_warning", "") or "").strip()
    filled = sum(1 for s in sections if (s.content or "").strip())
    message = (
        "招标文件未抽到任何星号项/否决性条款，本次没有可校验的要求——"
        "「缺失 0 条」不代表合规，只代表无从判断，请人工核对原文件是否完整。"
        f"（当前 {len(sections)} 个章节，其中 {filled} 章有正文）"
    )
    if warning:
        message += f" 解析提示：{warning[:300]}"

    logger.warning("项目 %s 合规校验不可用：%s", project.id, message[:120])
    report = ComplianceReport(status="insufficient_input", message=message)
    project.compliance_json = json.dumps(report.model_dump(), ensure_ascii=False)
    db.commit()
    return report


def load_report(project: BidProject) -> ComplianceReport:
    raw = project.compliance_json or "{}"
    try:
        return ComplianceReport.model_validate(json.loads(raw))
    except (json.JSONDecodeError, ValueError):
        return ComplianceReport()


def _build_ref_map(sections: list[BidSection]) -> dict[str, list[BidSection]]:
    """要求编号 → 关联章节列表。"""
    mapping: dict[str, list[BidSection]] = {}
    for section in sections:
        for ref in (section.requirement_refs or "").split(","):
            ref = ref.strip()
            if ref:
                mapping.setdefault(ref, []).append(section)
    return mapping


def _build_excerpts(requirements: list, ref_map: dict[str, list[BidSection]]) -> str:
    blocks: list[str] = []
    for req in requirements:
        bound = ref_map.get(req.id, [])
        if not bound:
            blocks.append(f"### {req.id}\n（没有章节显式绑定该要求）")
            continue
        inner: list[str] = []
        for section in bound:
            content = section.content.strip()
            if not content:
                inner.append(f"[章节 id={section.id} {section.title}] —— 空章节")
                continue
            inner.append(
                f"[章节 id={section.id} {section.title}]\n{content[:SECTION_EXCERPT]}"
            )
        blocks.append(f"### {req.id}\n" + "\n\n".join(inner))
    return "\n\n".join(blocks)

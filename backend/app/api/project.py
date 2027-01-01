"""标书项目 API：目录规划、章节生成、改写、合规校验、Word 导出。"""

from __future__ import annotations

import re

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..jobs import compliance_job, generate_all_job
from ..models import BidProject, BidSection, ExportTemplate, Tender
from ..schemas import (
    ComplianceReport,
    GenerateRequest,
    ProjectCreate,
    ProjectOut,
    RewriteRequest,
    SectionOut,
    SectionUpdate,
    TenderExtraction,
)
from ..services import compliance, exporter, export_plan, extractor, factcheck, generator, history, outline, llm

router = APIRouter(prefix="/api", tags=["标书项目"])


# --------------------------------------------------------------------------
# 项目
# --------------------------------------------------------------------------
@router.post("/projects", response_model=ProjectOut, summary="基于招标文件创建标书项目")
def create_project(payload: ProjectCreate, db: Session = Depends(get_db)) -> ProjectOut:
    tender = db.get(Tender, payload.tender_id)
    if tender is None:
        raise HTTPException(404, "招标文件不存在")

    extraction = extractor.from_json(tender.extracted_json)
    project = BidProject(
        tender_id=tender.id,
        name=payload.name or extraction.project_name or tender.name,
        status="draft",
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    return _to_out(project)


@router.get("/projects", summary="标书项目列表")
def list_projects(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.execute(select(BidProject).order_by(BidProject.id.desc())).scalars().all()
    return [
        {
            "id": p.id,
            "name": p.name,
            "tender_id": p.tender_id,
            "status": p.status,
            "section_count": len(p.sections),
            "filled_count": sum(1 for s in p.sections if s.content.strip()),
            "created_at": p.created_at,
        }
        for p in rows
    ]


@router.get("/projects/{project_id}", response_model=ProjectOut, summary="项目详情")
def get_project(project_id: int, db: Session = Depends(get_db)) -> ProjectOut:
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")
    return _to_out(project)


@router.delete("/projects/{project_id}", summary="删除项目")
def delete_project(project_id: int, db: Session = Depends(get_db)) -> dict[str, str]:
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")
    db.delete(project)
    db.commit()
    return {"status": "deleted"}


# --------------------------------------------------------------------------
# 目录规划
# --------------------------------------------------------------------------
@router.post("/projects/{project_id}/outline", response_model=ProjectOut, summary="生成/重建目录")
def build_outline(project_id: int, extra_note: str = "", db: Session = Depends(get_db)) -> ProjectOut:
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")

    tender = db.get(Tender, project.tender_id)
    if tender is None or tender.parse_status != "ready":
        raise HTTPException(400, "招标文件尚未解析完成，请先等待或重新解析")

    extraction = extractor.from_json(tender.extracted_json)
    try:
        sections = outline.build_outline(extraction, project.name, extra_note)
    except llm.LLMError as exc:
        raise HTTPException(502, f"目录生成失败: {exc}") from exc

    # 先整体存档：新目录可能删掉一些章节，那些章节的正文只存在于快照里
    history.snapshot_project(db, project, reason="重建目录前的自动存档")

    # 按标题复用章节：标题没变的章节保留已写正文与历史版本，只调整结构
    history.apply_sections(db, project, sections, preserve_content=True)

    project.status = "outlined"
    db.commit()
    db.refresh(project)
    return _to_out(project)


# --------------------------------------------------------------------------
# 章节
# --------------------------------------------------------------------------
@router.patch("/sections/{section_id}", response_model=SectionOut, summary="编辑章节")
def update_section(
    section_id: int,
    payload: SectionUpdate,
    db: Session = Depends(get_db),
) -> SectionOut:
    section = db.get(BidSection, section_id)
    if section is None:
        raise HTTPException(404, "章节不存在")

    changed = False
    if payload.title is not None:
        section.title = payload.title
    if payload.intent is not None:
        section.intent = payload.intent
    if payload.content is not None:
        # 只有正文真的变了才产生版本，避免前端反复保存刷出一堆空版本
        changed = payload.content != (section.content or "")
        section.content = payload.content
        section.word_count = len(payload.content)
        section.status = "ready" if payload.content.strip() else "empty"
        # 手工粘贴的内容同样要过事实核对，否则人工补的编造反而绕过了防线
        factcheck.reevaluate(db, section)

    db.commit()
    if changed:
        history.snapshot_section(db, section, source="manual")
    db.refresh(section)
    return SectionOut.model_validate(section)


@router.post("/sections/{section_id}/generate", response_model=SectionOut, summary="生成单章节")
def generate_section(
    section_id: int,
    payload: GenerateRequest,
    db: Session = Depends(get_db),
) -> SectionOut:
    section = db.get(BidSection, section_id)
    if section is None:
        raise HTTPException(404, "章节不存在")

    project = db.get(BidProject, section.project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")
    tender = db.get(Tender, project.tender_id)
    if tender is None:
        raise HTTPException(404, "招标文件不存在")

    extraction = extractor.from_json(tender.extracted_json)

    section.status = "generating"
    db.commit()

    try:
        content = generator.generate_section_content(
            db,
            section,
            project,
            tender,
            extraction,
            words=payload.words,
            top_k=payload.top_k,
            extra_instruction=payload.extra_instruction,
        )
    except llm.LLMError as exc:
        section.status = "failed"
        section.error = str(exc)[:1000]
        db.commit()
        raise HTTPException(502, f"生成失败: {exc}") from exc

    section.content = content
    section.word_count = len(content)
    section.status = "ready"
    section.error = ""
    # 生成完立刻核对：素材里没有的金额/编号/日期一律换成待补充
    factcheck.reevaluate(db, section)
    db.commit()
    # 生成会覆盖原内容，先存一版再返回，保证「新的不如旧的」时能退回
    history.snapshot_section(
        db, section, source="generate", instruction=payload.extra_instruction or ""
    )
    db.refresh(section)
    return SectionOut.model_validate(section)


@router.post("/sections/{section_id}/rewrite", response_model=SectionOut, summary="AI 改写章节")
def rewrite_section(
    section_id: int,
    payload: RewriteRequest,
    db: Session = Depends(get_db),
) -> SectionOut:
    section = db.get(BidSection, section_id)
    if section is None:
        raise HTTPException(404, "章节不存在")

    project = db.get(BidProject, section.project_id)
    tender = db.get(Tender, project.tender_id) if project else None
    extraction = extractor.from_json(tender.extracted_json) if tender else TenderExtraction()

    try:
        content = generator.rewrite_section_content(section, payload.instruction, extraction)
    except llm.LLMError as exc:
        raise HTTPException(502, f"改写失败: {exc}") from exc

    section.content = content
    section.word_count = len(content)
    section.status = "ready"
    factcheck.reevaluate(db, section)
    db.commit()
    history.snapshot_section(db, section, source="rewrite", instruction=payload.instruction)
    db.refresh(section)
    return SectionOut.model_validate(section)


@router.post("/projects/{project_id}/generate", summary="批量生成全部空章节（后台）")
def generate_project(
    project_id: int,
    background: BackgroundTasks,
    words: int | None = None,
    db: Session = Depends(get_db),
) -> dict:
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")
    if not project.sections:
        raise HTTPException(400, "请先生成目录")

    pending = sum(1 for s in project.sections if not s.content.strip())
    background.add_task(generate_all_job, project_id, words)
    return {"status": "started", "pending_sections": pending}


# --------------------------------------------------------------------------
# 合规校验 / 导出
# --------------------------------------------------------------------------
@router.post("/projects/{project_id}/compliance", response_model=ComplianceReport, summary="运行合规校验")
def run_compliance(project_id: int, db: Session = Depends(get_db)) -> ComplianceReport:
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")

    tender = db.get(Tender, project.tender_id)
    if tender is None:
        raise HTTPException(404, "招标文件不存在")

    extraction = extractor.from_json(tender.extracted_json)
    try:
        return compliance.check_compliance(db, project, extraction)
    except llm.LLMError as exc:
        raise HTTPException(502, f"合规校验失败: {exc}") from exc


@router.get("/projects/{project_id}/compliance", response_model=ComplianceReport, summary="查看最近一次校验结果")
def get_compliance(project_id: int, db: Session = Depends(get_db)) -> ComplianceReport:
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")
    return compliance.load_report(project)


@router.post("/projects/{project_id}/compliance/async", summary="后台运行合规校验")
def run_compliance_async(
    project_id: int,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    if db.get(BidProject, project_id) is None:
        raise HTTPException(404, "项目不存在")
    background.add_task(compliance_job, project_id)
    return {"status": "started"}


@router.post("/projects/{project_id}/export", summary="导出 Word 标书")
def export_project(
    project_id: int,
    bidder_name: str = "",
    template_id: int | None = None,
    force: bool = False,
    auto_filter: bool = True,
    db: Session = Depends(get_db),
) -> FileResponse:
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")
    if not project.sections:
        raise HTTPException(400, "标书还没有章节")

    # 带编造事实的标书不许出门：先把无出处的事实处理掉，或显式确认
    if settings.fact_block_export and not force:
        blocked = factcheck.unhandled(project)
        pending = factcheck.pending_placeholders(project)
        if blocked or pending:
            total_placeholder = sum(item["count"] for item in pending)
            raise HTTPException(
                409,
                detail={
                    "message": (
                        f"有 {len(blocked)} 处问题未处理、{total_placeholder} 处【待补充】占位未填写，"
                        "已阻止导出。请核对补全后重新导出；确认无误可带 force=true 强制导出。"
                    ),
                    "findings": blocked[:20],
                    "placeholders": pending[:20],
                },
            )

    tender = db.get(Tender, project.tender_id)
    extraction = extractor.from_json(tender.extracted_json) if tender else TenderExtraction()

    # template_id 为 0/None 用内置默认模板，否则用企业上传的模板
    template_path = None
    if template_id:
        item = db.get(ExportTemplate, template_id)
        if item is None:
            raise HTTPException(404, "模板不存在")
        template_path = item.stored_path

    try:
        path = exporter.export_bid_document(
            project,
            extraction,
            bidder_name=bidder_name,
            template_path=template_path,
            tender_text=tender.raw_text if tender else "",
            auto_filter=auto_filter,
        )
    except Exception as exc:
        raise HTTPException(502, f"导出失败：{exc}") from exc

    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=path.name,
    )


@router.get("/projects/{project_id}/export-plan", summary="导出计划：本次输出哪些章节")
def get_export_plan(project_id: int, auto_filter: bool = True, db: Session = Depends(get_db)) -> dict:
    """按招标特征算一遍章节取舍，供前端在导出前预览与被省的章节及原因。"""
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")

    tender = db.get(Tender, project.tender_id)
    plan = export_plan.build_plan(
        project,
        tender.raw_text if tender else "",
        enabled=auto_filter,
    )
    return plan


@router.get("/projects/{project_id}/pending-placeholders", summary="统计待补充占位")
def pending_placeholders(project_id: int, db: Session = Depends(get_db)) -> dict:
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")
    return {"count": exporter.count_pending_placeholders(project)}


@router.post("/projects/{project_id}/fact-check/reevaluate", summary="重新核对事实（补录素材后可解锁占位）")
def reevaluate_fact_check(project_id: int, db: Session = Depends(get_db)) -> dict:
    """把正文里已遮罩的占位还原成原值，再按当前知识库重判一次。

    素材是事后补录的，而事实在生成那一刻就已判定，所以需要这个入口：
    把业绩、资质材料录进知识库以后点一次，本来无出处被遮罩的数据只要现在有出处
    就会自动解锁；仍然无出处的继续保留占位。
    """
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")
    result = factcheck.apply_project(db, project)
    return {"ok": True, **result}


@router.get("/projects/{project_id}/fact-check", summary="事实核对结果")
def get_fact_check(project_id: int, db: Session = Depends(get_db)) -> dict:
    """列出各章节里被判定为「素材中无出处」的事实。"""
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")

    sections = []
    total = 0
    for section in project.sections:
        items = factcheck.load_warnings(section)
        if not items:
            continue
        total += len(items)
        sections.append({"id": section.id, "title": section.title, "items": items})

    return {
        "total": total,
        "unhandled": sum(1 for item in factcheck.unhandled(project)),
        "auto_mask": settings.fact_auto_mask,
        "sections": sections,
    }


@router.post("/projects/{project_id}/fact-check", summary="重跑事实核对")
def run_fact_check(project_id: int, db: Session = Depends(get_db)) -> dict:
    """对整本项目 重新核对（用于改配置后补跑历史数据）。"""
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")
    return factcheck.apply_project(db, project)


def _to_out(project: BidProject) -> ProjectOut:
    return ProjectOut(
        id=project.id,
        tender_id=project.tender_id,
        name=project.name,
        status=project.status,
        created_at=project.created_at,
        sections=[SectionOut.model_validate(s) for s in project.sections],
    )

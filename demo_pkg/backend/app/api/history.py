"""章节版本历史与标书快照 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import BidProject, BidSection, ProjectSnapshot, SectionVersion
from ..schemas import ProjectSnapshotOut, SectionVersionOut
from ..services import history

router = APIRouter(prefix="/api", tags=["版本历史"])


# --------------------------------------------------------------------------
# 章节版本
# --------------------------------------------------------------------------
@router.get(
    "/sections/{section_id}/versions",
    response_model=list[SectionVersionOut],
    summary="章节历史版本列表（不含正文，列表更轻）",
)
def list_section_versions(section_id: int, db: Session = Depends(get_db)) -> list[SectionVersionOut]:
    if db.get(BidSection, section_id) is None:
        raise HTTPException(404, "章节不存在")
    return [
        SectionVersionOut(
            id=v.id,
            version_no=v.version_no,
            title=v.title,
            word_count=v.word_count,
            source=v.source,
            instruction=v.instruction,
            created_at=v.created_at,
            preview=(v.content or "")[:120],
        )
        for v in history.list_versions(db, section_id)
    ]


@router.get(
    "/sections/{section_id}/versions/{version_id}",
    summary="取某个历史版本的完整正文",
)
def get_section_version(
    section_id: int,
    version_id: int,
    db: Session = Depends(get_db),
) -> dict:
    version = db.get(SectionVersion, version_id)
    if version is None or version.section_id != section_id:
        raise HTTPException(404, "版本不存在")
    return {
        "id": version.id,
        "version_no": version.version_no,
        "title": version.title,
        "content": version.content,
        "word_count": version.word_count,
        "source": version.source,
        "instruction": version.instruction,
        "created_at": version.created_at,
    }


@router.post(
    "/sections/{section_id}/versions/{version_id}/restore",
    summary="回滚到指定版本",
)
def restore_section_version(
    section_id: int,
    version_id: int,
    db: Session = Depends(get_db),
) -> dict:
    section = db.get(BidSection, section_id)
    if section is None:
        raise HTTPException(404, "章节不存在")

    version = db.get(SectionVersion, version_id)
    if version is None or version.section_id != section_id:
        raise HTTPException(404, "版本不存在")

    history.restore_section_version(db, section, version)
    db.refresh(section)
    return {
        "status": "restored",
        "section_id": section.id,
        "content": section.content,
        "word_count": section.word_count,
    }


# --------------------------------------------------------------------------
# 项目快照
# --------------------------------------------------------------------------
@router.get(
    "/projects/{project_id}/snapshots",
    response_model=list[ProjectSnapshotOut],
    summary="标书整体快照列表",
)
def list_snapshots(project_id: int, db: Session = Depends(get_db)) -> list[ProjectSnapshotOut]:
    if db.get(BidProject, project_id) is None:
        raise HTTPException(404, "项目不存在")
    return [ProjectSnapshotOut.model_validate(s) for s in history.list_project_snapshots(db, project_id)]


@router.post("/projects/{project_id}/snapshots", response_model=ProjectSnapshotOut, summary="手动存档一份快照")
def create_snapshot(
    project_id: int,
    reason: str = "手动存档",
    db: Session = Depends(get_db),
) -> ProjectSnapshotOut:
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")

    snap = history.snapshot_project(db, project, reason=reason)
    if snap is None:
        raise HTTPException(400, "当前标书还没有任何章节内容，无需存档")
    return ProjectSnapshotOut.model_validate(snap)


@router.post(
    "/projects/{project_id}/snapshots/{snapshot_id}/restore",
    summary="从快照恢复整本标书",
)
def restore_snapshot(
    project_id: int,
    snapshot_id: int,
    db: Session = Depends(get_db),
) -> dict:
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")

    snap = db.get(ProjectSnapshot, snapshot_id)
    if snap is None or snap.project_id != project_id:
        raise HTTPException(404, "快照不存在")

    count = history.restore_project_snapshot(db, project, snap)
    return {"status": "restored", "section_count": count}

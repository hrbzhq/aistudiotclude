"""章节级版本历史与标书整体快照。

两条防线：
1. 章节版本 —— 每次内容变化追加一条，随时能退回任意历史版本
2. 项目快照 —— 「重建目录」是唯一会批量删除章节的操作，删除前整体存档

版本数量按 SECTION_VERSION_LIMIT 裁剪，只保留最近若干条，避免 SQLite 无限膨胀。
"""

from __future__ import annotations

import json
import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import BidProject, BidSection, ProjectSnapshot, SectionVersion

logger = logging.getLogger(__name__)

VALID_SOURCES = {"generate", "rewrite", "manual", "rollback"}


# --------------------------------------------------------------------------
# 章节版本
# --------------------------------------------------------------------------
def snapshot_section(
    db: Session,
    section: BidSection,
    *,
    source: str = "manual",
    instruction: str = "",
    commit: bool = True,
) -> SectionVersion | None:
    """给当前章节内容存一个版本。内容为空则不存（空版本没有回滚价值）。"""
    content = section.content or ""
    if not content.strip():
        return None

    if source not in VALID_SOURCES:
        source = "manual"

    last_no = db.execute(
        select(func.max(SectionVersion.version_no)).where(
            SectionVersion.section_id == section.id
        )
    ).scalar()
    version_no = (last_no or 0) + 1

    version = SectionVersion(
        section_id=section.id,
        version_no=version_no,
        title=section.title or "",
        content=content,
        word_count=len(content),
        source=source,
        instruction=(instruction or "")[:2000],
    )
    db.add(version)
    if commit:
        db.commit()
    else:
        db.flush()

    _prune(db, section.id, commit=commit)
    return version


def _prune(db: Session, section_id: int, *, commit: bool) -> None:
    """只保留最近 N 个版本。"""
    limit = max(1, settings.section_version_limit)
    rows = db.execute(
        select(SectionVersion.id)
        .where(SectionVersion.section_id == section_id)
        .order_by(SectionVersion.version_no.desc())
    ).scalars().all()

    if len(rows) <= limit:
        return

    for old_id in rows[limit:]:
        stale = db.get(SectionVersion, old_id)
        if stale is not None:
            db.delete(stale)

    if commit:
        db.commit()
    else:
        db.flush()


def list_versions(db: Session, section_id: int) -> list[SectionVersion]:
    return list(
        db.execute(
            select(SectionVersion)
            .where(SectionVersion.section_id == section_id)
            .order_by(SectionVersion.version_no.desc())
        ).scalars().all()
    )


def restore_section_version(db: Session, section: BidSection, version: SectionVersion) -> BidSection:
    """回滚到指定版本。回滚本身也留一条记录，方便再撤销。"""
    section.content = version.content
    section.word_count = len(version.content)
    section.status = "ready" if version.content.strip() else "empty"
    section.error = ""
    db.commit()

    snapshot_section(
        db,
        section,
        source="rollback",
        instruction=f"回滚到 v{version.version_no}",
    )
    return section


# --------------------------------------------------------------------------
# 项目级快照
# --------------------------------------------------------------------------
def snapshot_project(db: Session, project: BidProject, reason: str = "") -> ProjectSnapshot | None:
    """把当前所有章节存一份。没有已写内容时不必存。"""
    sections = list(project.sections)
    filled = [s for s in sections if (s.content or "").strip()]
    if not filled:
        return None

    payload = [
        {
            "seq": s.seq,
            "level": s.level,
            "title": s.title,
            "intent": s.intent,
            "requirement_refs": s.requirement_refs,
            "content": s.content,
            "word_count": s.word_count,
            "status": s.status,
        }
        for s in sections
    ]

    snap = ProjectSnapshot(
        project_id=project.id,
        reason=(reason or "")[:128],
        payload=json.dumps(payload, ensure_ascii=False),
        section_count=len(sections),
        filled_count=len(filled),
        word_count=sum(len(s.content or "") for s in sections),
    )
    db.add(snap)
    db.commit()
    logger.info(
        "项目 %s 已存档快照（%s 个章节，%s 章有内容）", project.id, len(sections), len(filled)
    )
    return snap


def list_project_snapshots(db: Session, project_id: int) -> list[ProjectSnapshot]:
    return list(
        db.execute(
            select(ProjectSnapshot)
            .where(ProjectSnapshot.project_id == project_id)
            .order_by(ProjectSnapshot.id.desc())
        ).scalars().all()
    )


def apply_sections(
    db: Session,
    project: BidProject,
    items: list[dict],
    *,
    preserve_content: bool = False,
) -> int:
    """用 items 重建项目章节结构。

    按标题原地复用已有章节，而不是删了重建：
    章节 id 一旦变化，挂在它上面的历史版本会被级联删除，等于用一个 bug 换一个坑。

    preserve_content=True 时（重建目录场景），标题未变的章节保留原有正文；
    否则一律用 items 里的 content 覆盖（快照恢复场景）。
    """
    existing: dict[str, list[BidSection]] = {}
    for section in project.sections:
        existing.setdefault(section.title or "", []).append(section)

    kept_ids: set[int] = set()
    applied = 0

    for item in items:
        if not isinstance(item, dict):
            continue

        title = (item.get("title") or "")[:480]
        bucket = existing.get(title) or []
        target = bucket.pop(0) if bucket else None

        if target is None:
            target = BidSection(project_id=project.id, seq=0, level=1, title=title)
            db.add(target)
        else:
            kept_ids.add(target.id)

        target.seq = int(item.get("seq", 0))
        target.level = int(item.get("level", 1))
        target.title = title
        target.intent = item.get("intent") or ""
        target.requirement_refs = item.get("requirement_refs") or ""

        if not (preserve_content and (target.content or "").strip()):
            target.content = item.get("content") or ""
            target.word_count = len(target.content)
        target.status = "ready" if (target.content or "").strip() else "empty"

        applied += 1

    # items 里没有的章节才删除
    for section in list(project.sections):
        if section.id is not None and section.id not in kept_ids:
            db.delete(section)

    return applied


def restore_project_snapshot(db: Session, project: BidProject, snap: ProjectSnapshot) -> int:
    """用快照覆盖当前章节。先把现有内容再存一份，避免恢复本身造成丢失。"""
    snapshot_project(db, project, reason=f"恢复快照 #{snap.id} 之前的自动存档")

    try:
        payload = json.loads(snap.payload or "[]")
    except json.JSONDecodeError:
        payload = []

    count = apply_sections(db, project, payload, preserve_content=False)
    project.status = "done"
    db.commit()
    logger.info("项目 %s 已从快照 #%s 恢复 %s 个章节", project.id, snap.id, count)
    return count


def count_versions(db: Session, section_id: int) -> int:
    return (
        db.execute(
            select(func.count(SectionVersion.id)).where(SectionVersion.section_id == section_id)
        ).scalar()
        or 0
    )

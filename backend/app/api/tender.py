"""招标文件 API：上传、解析、查看抽取结果。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..jobs import parse_tender_job
from ..models import Tender
from ..schemas import TenderOut
from ..services import extractor, knowledge
from ..services.parser import SUPPORTED_SUFFIXES

router = APIRouter(prefix="/api/tenders", tags=["招标文件"])


def _to_out(tender: Tender) -> TenderOut:
    return TenderOut(
        id=tender.id,
        name=tender.name,
        filename=tender.filename,
        page_count=tender.page_count,
        parse_status=tender.parse_status,
        parse_error=tender.parse_error,
        parse_warning=tender.parse_warning,
        extracted=extractor.from_json(tender.extracted_json),
        created_at=tender.created_at,
    )


@router.post("", response_model=TenderOut, summary="上传招标文件并触发解析")
async def upload_tender(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    name: str = Form(""),
    db: Session = Depends(get_db),
) -> TenderOut:
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise HTTPException(400, f"仅支持 {sorted(SUPPORTED_SUFFIXES)}")

    content = await file.read()
    if not content:
        raise HTTPException(400, "文件内容为空")

    stored = knowledge.save_upload(file.filename or "tender.pdf", content)
    tender = Tender(
        name=name.strip() or Path(file.filename or stored.stem).stem,
        filename=file.filename or stored.name,
        stored_path=str(stored),
        parse_status="pending",
    )
    db.add(tender)
    db.commit()
    db.refresh(tender)

    background.add_task(parse_tender_job, tender.id)
    return _to_out(tender)


@router.get("", response_model=list[TenderOut], summary="招标文件列表")
def list_tenders(db: Session = Depends(get_db)) -> list[TenderOut]:
    rows = db.execute(select(Tender).order_by(Tender.id.desc())).scalars().all()
    return [_to_out(r) for r in rows]


@router.get("/{tender_id}", response_model=TenderOut, summary="招标文件详情（含抽取结果）")
def get_tender(tender_id: int, db: Session = Depends(get_db)) -> TenderOut:
    tender = db.get(Tender, tender_id)
    if tender is None:
        raise HTTPException(404, "招标文件不存在")
    return _to_out(tender)


@router.post("/{tender_id}/reparse", response_model=TenderOut, summary="重新解析")
def reparse_tender(
    tender_id: int,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
) -> TenderOut:
    tender = db.get(Tender, tender_id)
    if tender is None:
        raise HTTPException(404, "招标文件不存在")

    tender.parse_status = "pending"
    tender.parse_error = ""
    db.commit()
    background.add_task(parse_tender_job, tender_id)
    return _to_out(tender)


@router.delete("/{tender_id}", summary="删除招标文件")
def delete_tender(tender_id: int, db: Session = Depends(get_db)) -> dict[str, str]:
    tender = db.get(Tender, tender_id)
    if tender is None:
        raise HTTPException(404, "招标文件不存在")
    Path(tender.stored_path).unlink(missing_ok=True)
    db.delete(tender)
    db.commit()
    return {"status": "deleted"}

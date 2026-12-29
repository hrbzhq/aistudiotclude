"""知识库 API：上传、列表、删除、检索。"""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..jobs import ingest_knowledge_job
from ..models import KnowledgeDoc
from ..schemas import KnowledgeDocOut, KnowledgeSearchHit, KnowledgeSearchRequest
from ..services import knowledge

router = APIRouter(prefix="/api/knowledge", tags=["知识库"])


@router.post("/documents", response_model=KnowledgeDocOut, summary="上传知识库文档")
async def upload_document(
    background: BackgroundTasks,
    file: UploadFile = File(..., description="PDF / DOCX / TXT"),
    title: str = Form(""),
    category: str = Form("other"),
    db: Session = Depends(get_db),
) -> KnowledgeDocOut:
    if category not in knowledge.CATEGORY_LABELS:
        raise HTTPException(400, f"category 必须是 {list(knowledge.CATEGORY_LABELS)} 之一")

    content = await file.read()
    if not content:
        raise HTTPException(400, "文件内容为空")

    stored = knowledge.save_upload(file.filename or "upload.bin", content)
    doc = KnowledgeDoc(
        title=title.strip() or (file.filename or stored.stem),
        category=category,
        filename=file.filename or stored.name,
        stored_path=str(stored),
        status="pending",
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)

    # 解析 + 向量化耗时较长，放后台执行，前端轮询 status
    background.add_task(ingest_knowledge_job, doc.id)
    return KnowledgeDocOut.model_validate(doc)


@router.get("/documents", response_model=list[KnowledgeDocOut], summary="知识库文档列表")
def list_documents(
    category: str | None = None,
    db: Session = Depends(get_db),
) -> list[KnowledgeDocOut]:
    stmt = select(KnowledgeDoc).order_by(KnowledgeDoc.id.desc())
    if category:
        stmt = stmt.where(KnowledgeDoc.category == category)
    rows = db.execute(stmt).scalars().all()
    return [KnowledgeDocOut.model_validate(r) for r in rows]


@router.delete("/documents/{doc_id}", summary="删除知识库文档")
def delete_document(doc_id: int, db: Session = Depends(get_db)) -> dict[str, str]:
    doc = db.get(KnowledgeDoc, doc_id)
    if doc is None:
        raise HTTPException(404, "文档不存在")
    knowledge.delete_document(db, doc)
    return {"status": "deleted"}


@router.post("/search", response_model=list[KnowledgeSearchHit], summary="语义检索")
def search_documents(
    payload: KnowledgeSearchRequest,
    db: Session = Depends(get_db),
) -> list[KnowledgeSearchHit]:
    try:
        return knowledge.search(db, payload.query, payload.top_k, payload.categories)
    except Exception as exc:
        raise HTTPException(500, f"检索失败: {exc}") from exc


@router.get("/stats", summary="知识库统计")
def knowledge_stats(db: Session = Depends(get_db)) -> dict:
    data = knowledge.stats(db)
    data["categories"] = knowledge.CATEGORY_LABELS
    return data

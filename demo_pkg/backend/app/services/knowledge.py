"""企业知识库：文档入库、切片、向量化、语义检索。

存储策略（私有化、零外部依赖）：
- 切片与 float32 向量存 SQLite
- 检索时在进程内建一个归一化向量矩阵做余弦相似度
- 适合 ≤ 5 万切片的单机场景；再大请换 pgvector / Milvus（接口已隔离在本模块）
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import KnowledgeChunk, KnowledgeDoc
from ..schemas import KnowledgeSearchHit
from . import llm
from .parser import parse_document, split_text

logger = logging.getLogger(__name__)

# 进程内索引缓存
_index_matrix: np.ndarray | None = None
_index_ids: list[int] = []
_index_dirty = True

CATEGORY_LABELS = {
    "qualification": "资质证书",
    "performance": "业绩/中标",
    "contract": "合同",
    "solution": "技术方案",
    "template": "标书模板",
    "other": "其他",
}


def invalidate_index() -> None:
    global _index_dirty
    _index_dirty = True


# --------------------------------------------------------------------------
# 入库
# --------------------------------------------------------------------------
def save_upload(filename: str, content: bytes) -> Path:
    """保存上传文件到 data/uploads，返回落盘路径。"""
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(filename).suffix.lower()
    target = settings.upload_dir / f"{uuid.uuid4().hex}{suffix}"
    target.write_bytes(content)
    return target


def ingest_document(db: Session, doc: KnowledgeDoc) -> KnowledgeDoc:
    """解析 → 切片 → 向量化 → 落库。失败时把原因写入 doc.error。"""
    try:
        parsed = parse_document(doc.stored_path)
        doc.char_count = len(parsed.text)

        chunks = split_text(parsed.text, settings.chunk_size, settings.chunk_overlap)
        if not chunks:
            raise ValueError("切片结果为空")

        # 记录每个切片大致所在页码，便于溯源
        page_marks = _locate_pages(chunks, parsed.pages)

        vectors = llm.embed(chunks)

        for idx, (chunk_text, vector) in enumerate(zip(chunks, vectors, strict=False)):
            db.add(
                KnowledgeChunk(
                    doc_id=doc.id,
                    seq=idx,
                    page=page_marks[idx] if idx < len(page_marks) else 0,
                    text=chunk_text,
                    embedding=_to_bytes(vector),
                )
            )

        doc.chunk_count = len(chunks)
        doc.status = "ready"
        doc.error = ""
        db.commit()
        invalidate_index()
        logger.info("知识库文档 %s 入库完成，切片 %s 条", doc.id, len(chunks))
    except Exception as exc:  # 入库失败要保留记录便于排查
        db.rollback()
        doc.status = "failed"
        doc.error = str(exc)[:1000]
        db.commit()
        logger.exception("知识库文档 %s 入库失败", doc.id)

    return doc


def delete_document(db: Session, doc: KnowledgeDoc) -> None:
    stored = Path(doc.stored_path)
    if stored.exists():
        stored.unlink(missing_ok=True)
    db.delete(doc)
    db.commit()
    invalidate_index()


def _locate_pages(chunks: list[str], pages: list[str]) -> list[int]:
    """粗略定位每个切片来自第几页（页码从 1 开始，0 表示未知）。"""
    if len(pages) <= 1:
        return [1 if pages else 0] * len(chunks)

    marks: list[int] = []
    cursor = 0
    for chunk in chunks:
        probe = chunk[:60]
        found = 0
        for page_idx in range(cursor, len(pages)):
            if probe and probe in pages[page_idx]:
                found = page_idx + 1
                cursor = page_idx
                break
        marks.append(found)
    return marks


def _to_bytes(vector: list[float]) -> bytes:
    """归一化后存 float32，检索时用点积即余弦相似度。"""
    arr = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm > 0:
        arr = arr / norm
    return arr.tobytes()


def _from_bytes(raw: bytes) -> np.ndarray:
    return np.frombuffer(raw, dtype=np.float32)


# --------------------------------------------------------------------------
# 检索
# --------------------------------------------------------------------------
def _build_index(db: Session) -> tuple[np.ndarray | None, list[int]]:
    global _index_matrix, _index_ids, _index_dirty

    if not _index_dirty and _index_matrix is not None:
        return _index_matrix, _index_ids

    rows = db.execute(
        select(KnowledgeChunk.id, KnowledgeChunk.embedding).where(
            KnowledgeChunk.embedding.is_not(None)
        )
    ).all()

    if not rows:
        _index_matrix, _index_ids = np.zeros((0, 0), dtype=np.float32), []
        _index_dirty = False
        return _index_matrix, _index_ids

    ids: list[int] = []
    vectors: list[np.ndarray] = []
    for chunk_id, raw in rows:
        vectors.append(_from_bytes(raw))
        ids.append(chunk_id)

    _index_matrix = np.vstack(vectors).astype(np.float32)
    _index_ids = ids
    _index_dirty = False
    logger.info("向量索引已加载: %s 条", len(ids))
    return _index_matrix, _index_ids


def search(
    db: Session,
    query: str,
    top_k: int | None = None,
    categories: list[str] | None = None,
) -> list[KnowledgeSearchHit]:
    """语义检索，返回带来源文档标题的命中片段。"""
    top_k = top_k or settings.retrieval_top_k
    if not query.strip():
        return []

    matrix, ids = _build_index(db)
    if matrix is None or matrix.size == 0:
        return []

    query_vec = np.asarray(llm.embed([query])[0], dtype=np.float32)
    norm = float(np.linalg.norm(query_vec))
    if norm == 0:
        return []
    query_vec = query_vec / norm

    if query_vec.shape[0] != matrix.shape[1]:
        raise llm.LLMError(
            f"向量维度不匹配：知识库 {matrix.shape[1]} 维，当前模型 {query_vec.shape[0]} 维。"
            "换 embedding 模型后需要重建知识库索引。"
        )

    scores = matrix @ query_vec
    order = np.argsort(-scores)[: max(top_k * 4, top_k)]

    chunk_ids = [ids[i] for i in order]
    rows = db.execute(
        select(KnowledgeChunk, KnowledgeDoc)
        .join(KnowledgeDoc, KnowledgeDoc.id == KnowledgeChunk.doc_id)
        .where(KnowledgeChunk.id.in_(chunk_ids))
    ).all()

    by_chunk = {
        chunk.id: (chunk, doc) for chunk, doc in rows
    }
    score_map = {ids[i]: float(scores[i]) for i in order}

    hits: list[KnowledgeSearchHit] = []
    for chunk_id in chunk_ids:
        pair = by_chunk.get(chunk_id)
        if pair is None:
            continue
        chunk, doc = pair
        if categories and doc.category not in categories:
            continue
        score = score_map[chunk_id]
        if score < settings.retrieval_min_score:
            continue
        hits.append(
            KnowledgeSearchHit(
                doc_id=doc.id,
                doc_title=doc.title,
                category=doc.category,
                chunk_id=chunk.id,
                page=chunk.page,
                score=round(score, 4),
                text=chunk.text,
            )
        )
        if len(hits) >= top_k:
            break

    return hits


def format_context(hits: list[KnowledgeSearchHit], max_chars: int = 6000) -> str:
    """把检索结果拼成给模型的参考素材块。"""
    if not hits:
        return "（知识库未检索到相关资料）"

    blocks: list[str] = []
    used = 0
    for idx, hit in enumerate(hits, start=1):
        label = CATEGORY_LABELS.get(hit.category, hit.category)
        header = f"[素材{idx}] 来源《{hit.doc_title}》({label}{f' 第{hit.page}页' if hit.page else ''})"
        block = f"{header}\n{hit.text}"
        if used + len(block) > max_chars:
            break
        blocks.append(block)
        used += len(block)

    return "\n\n---\n\n".join(blocks) if blocks else "（知识库未检索到相关资料）"


def stats(db: Session) -> dict[str, int]:
    total_docs = db.execute(select(KnowledgeDoc.id)).all()
    total_chunks = db.execute(select(KnowledgeChunk.id)).all()
    return {"documents": len(total_docs), "chunks": len(total_chunks)}


__all__ = [
    "CATEGORY_LABELS",
    "delete_document",
    "format_context",
    "ingest_document",
    "invalidate_index",
    "save_upload",
    "search",
    "stats",
]

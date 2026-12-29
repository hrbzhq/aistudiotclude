"""导出模板 API：上传、列表、删除、预览。"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import BidProject, ExportTemplate, Tender
from ..services import exporter, extractor
from ..services import template as template_service

router = APIRouter(prefix="/api/templates", tags=["导出模板"])

BUILTIN_ID = 0


def _to_dict(item: ExportTemplate) -> dict:
    return {
        "id": item.id,
        "name": item.name,
        "filename": item.filename,
        "builtin": False,
        "has_body": bool(item.has_body),
        "unknown_vars": json.loads(item.unknown_vars or "[]"),
        "created_at": item.created_at,
    }


@router.get("", summary="模板列表（含内置默认模板）")
def list_templates(db: Session = Depends(get_db)) -> list[dict]:
    template_service.ensure_default_template()
    rows = db.execute(select(ExportTemplate).order_by(ExportTemplate.id.desc())).scalars().all()
    return [
        {
            "id": BUILTIN_ID,
            "name": "内置默认模板",
            "filename": "default_bid.docx",
            "builtin": True,
            "has_body": True,
            "unknown_vars": [],
            "created_at": None,
        },
        *[_to_dict(r) for r in rows],
    ]


@router.get("/variables", summary="模板可用变量清单")
def list_variables() -> dict:
    return {"variables": template_service.TEMPLATE_VARIABLES}


@router.post("", summary="上传自定义模板")
async def upload_template(
    file: UploadFile = File(..., description=".docx 模板，需含 {{ content }} 正文锚点"),
    name: str = Form(""),
    db: Session = Depends(get_db),
) -> dict:
    filename = file.filename or ""
    if not filename.lower().endswith(".docx"):
        raise HTTPException(400, "模板必须是 .docx 格式（.doc 请先用 Word 另存为 docx）")

    content = await file.read()
    if not content:
        raise HTTPException(400, "文件内容为空")

    stored = template_service.save_template_bytes(filename, content)

    # 上传即校验：模板写错要在这里暴露，而不是等导出时才报错
    try:
        info = template_service.inspect_template(stored)
    except Exception as exc:
        stored.unlink(missing_ok=True)
        raise HTTPException(400, f"模板解析失败，请确认是合法的 Word 文档：{exc}") from exc

    if not info["has_body"]:
        stored.unlink(missing_ok=True)
        raise HTTPException(
            400,
            "模板中未找到 {{ content }} 正文占位符。请在需要放标书正文的位置单独插入一段 {{ content }}。",
        )

    item = ExportTemplate(
        name=(name or Path(filename).stem)[:256],
        filename=filename,
        stored_path=str(stored),
        unknown_vars=json.dumps(info["unknown"], ensure_ascii=False),
        has_body=1,
    )
    db.add(item)
    db.commit()
    db.refresh(item)

    result = _to_dict(item)
    result["variables"] = info["variables"]
    return result


@router.delete("/{template_id}", summary="删除模板")
def delete_template(template_id: int, db: Session = Depends(get_db)) -> dict[str, str]:
    item = db.get(ExportTemplate, template_id)
    if item is None:
        raise HTTPException(404, "模板不存在")
    Path(item.stored_path).unlink(missing_ok=True)
    db.delete(item)
    db.commit()
    return {"status": "deleted"}


@router.post("/{template_id}/preview", summary="用指定项目的真实数据预览渲染效果")
def preview_template(
    template_id: int,
    project_id: int,
    bidder_name: str = "",
    db: Session = Depends(get_db),
) -> FileResponse:
    project = db.get(BidProject, project_id)
    if project is None:
        raise HTTPException(404, "项目不存在")
    if not project.sections:
        raise HTTPException(400, "该项目还没有章节，无法预览")

    tender = db.get(Tender, project.tender_id)
    extraction = extractor.from_json(tender.extracted_json) if tender else extractor.TenderExtraction()

    if template_id == BUILTIN_ID:
        template_path = template_service.ensure_default_template()
    else:
        item = db.get(ExportTemplate, template_id)
        if item is None:
            raise HTTPException(404, "模板不存在")
        template_path = Path(item.stored_path)

    try:
        path = exporter.export_bid_document(
            project,
            extraction,
            bidder_name=bidder_name,
            template_path=template_path,
        )
    except Exception as exc:
        raise HTTPException(502, f"模板渲染失败：{exc}") from exc

    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=path.name,
    )

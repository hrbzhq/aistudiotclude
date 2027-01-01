"""后台作业：在独立数据库会话中执行耗时任务。

FastAPI 的 BackgroundTasks 在请求返回后同进程执行，
因此这里必须自己开 Session，不能复用请求级会话。
"""

from __future__ import annotations

import json
import logging

from .db import SessionLocal
from .models import BidProject, BidSection, KnowledgeDoc, Tender
from .services import compliance, extractor, factcheck, generator, history, knowledge, parser

logger = logging.getLogger(__name__)


def parse_tender_job(tender_id: int) -> None:
    """解析招标文件并做结构化抽取。"""
    with SessionLocal() as db:
        tender = db.get(Tender, tender_id)
        if tender is None:
            logger.warning("招标文件 %s 不存在，跳过", tender_id)
            return

        tender.parse_status = "parsing"
        tender.parse_error = ""
        tender.parse_warning = ""
        db.commit()

        try:
            parsed = parser.parse_document(tender.stored_path)
            tender.raw_text = parsed.text
            tender.page_count = parsed.page_count
            # OCR 识别缺口必须让人看到：漏掉的页里可能就是星号项
            tender.parse_warning = parsed.warning[:2000]
            db.commit()

            extraction = extractor.extract(parsed.text)
            tender.extracted_json = extractor.to_json(extraction)
            # 输入完整性检查：只有公告时抽取结果全为 0，合规校验会显示「缺失 0」，
            # 必须在解析提示里说清楚，否则等于给出虚假的安全感
            completeness = extractor.assess_completeness(parsed.text, extraction)
            if completeness:
                joined = "；".join(completeness)
                tender.parse_warning = f"{tender.parse_warning}；{joined}"[:2000] if tender.parse_warning else joined[:2000]
            tender.parse_status = "ready"
            db.commit()
            logger.info(
                "招标文件 %s 解析完成：星号项 %s 条，评分项 %s 条",
                tender_id,
                len(extraction.star_requirements),
                len(extraction.scoring_items),
            )
        except Exception as exc:
            db.rollback()
            tender = db.get(Tender, tender_id)
            if tender is not None:
                tender.parse_status = "failed"
                tender.parse_error = str(exc)[:2000]
                db.commit()
            logger.exception("招标文件 %s 解析失败", tender_id)


def ingest_knowledge_job(doc_id: int) -> None:
    """知识库文档入库。"""
    with SessionLocal() as db:
        doc = db.get(KnowledgeDoc, doc_id)
        if doc is None:
            return
        knowledge.ingest_document(db, doc)


def generate_all_job(project_id: int, words: int | None = None) -> None:
    """批量生成所有空章节。"""
    with SessionLocal() as db:
        project = db.get(BidProject, project_id)
        if project is None:
            return

        project.status = "generating"
        db.commit()

        extraction = extractor.from_json(project.tender.extracted_json)
        pending = [s for s in project.sections if not s.content.strip()]
        # 语料只算一次，18 章不必重复拼知识库
        corpus = factcheck.build_corpus(db, project)

        for section in pending:
            try:
                section.status = "generating"
                db.commit()

                content = generator.generate_section_content(
                    db, section, project, project.tender, extraction, words=words
                )
                section.content = content
                section.word_count = len(content)
                section.status = "ready"
                section.error = ""
                factcheck.apply(db, section, corpus)
                db.commit()
                history.snapshot_section(db, section, source="generate")
            except Exception as exc:
                db.rollback()
                fresh = db.get(BidSection, section.id)
                if fresh is not None:
                    fresh.status = "failed"
                    fresh.error = str(exc)[:1000]
                    db.commit()
                logger.exception("章节 %s 生成失败", section.id)

        project = db.get(BidProject, project_id)
        if project is not None:
            project.status = "done"
            db.commit()


def compliance_job(project_id: int) -> None:
    """异步执行合规校验，结果写入 project.compliance_json。"""
    with SessionLocal() as db:
        project = db.get(BidProject, project_id)
        if project is None:
            return
        try:
            extraction = extractor.from_json(project.tender.extracted_json)
            report = compliance.check_compliance(db, project, extraction)
            logger.info(
                "项目 %s 合规校验完成：%s，覆盖 %s / 部分 %s / 缺失 %s",
                project_id,
                report.status,
                report.covered,
                report.partial,
                report.missing,
            )
        except Exception as exc:
            logger.exception("项目 %s 合规校验失败", project_id)
            project.compliance_json = json.dumps(
                {"error": str(exc)[:1000]}, ensure_ascii=False
            )
            db.commit()

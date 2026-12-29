"""ORM 模型。

领域对象关系：
    KnowledgeDoc 1─N KnowledgeChunk          企业知识库（资质/业绩/方案/模板）
    Tender       1─N BidProject 1─N BidSection  招标项目 → 标书项目 → 章节
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, LargeBinary, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class KnowledgeDoc(Base):
    """知识库文档：历史标书、资质证书、业绩合同、技术方案等。"""

    __tablename__ = "knowledge_docs"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(512))
    # qualification / performance / contract / solution / template / other
    category: Mapped[str] = mapped_column(String(32), default="other", index=True)
    filename: Mapped[str] = mapped_column(String(512))
    stored_path: Mapped[str] = mapped_column(String(1024))
    char_count: Mapped[int] = mapped_column(Integer, default=0)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    # pending / ready / failed
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    chunks: Mapped[list["KnowledgeChunk"]] = relationship(
        back_populates="doc", cascade="all, delete-orphan"
    )


class KnowledgeChunk(Base):
    """知识库切片，embedding 以 float32 二进制存储。"""

    __tablename__ = "knowledge_chunks"

    id: Mapped[int] = mapped_column(primary_key=True)
    doc_id: Mapped[int] = mapped_column(ForeignKey("knowledge_docs.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    page: Mapped[int] = mapped_column(Integer, default=0)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)

    doc: Mapped[KnowledgeDoc] = relationship(back_populates="chunks")


class Tender(Base):
    """招标文件及其结构化解析结果。"""

    __tablename__ = "tenders"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(512))
    filename: Mapped[str] = mapped_column(String(512))
    stored_path: Mapped[str] = mapped_column(String(1024))
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    raw_text: Mapped[str] = mapped_column(Text, default="")
    # 结构化抽取结果（JSON 字符串，见 services/extractor.py::TenderExtraction）
    extracted_json: Mapped[str] = mapped_column(Text, default="{}")
    # pending / parsing / ready / failed
    parse_status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    parse_error: Mapped[str] = mapped_column(Text, default="")
    # 非致命提示，如「第 12 页为扫描页已 OCR」「第 30 页未识别出文字，需人工核对」
    parse_warning: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    projects: Mapped[list["BidProject"]] = relationship(
        back_populates="tender", cascade="all, delete-orphan"
    )


class BidProject(Base):
    """投标项目（一份标书）。"""

    __tablename__ = "bid_projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    tender_id: Mapped[int] = mapped_column(ForeignKey("tenders.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(512))
    # draft / outlined / generating / done
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    compliance_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    tender: Mapped[Tender] = relationship(back_populates="projects")
    sections: Mapped[list["BidSection"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", order_by="BidSection.seq"
    )
    snapshots: Mapped[list["ProjectSnapshot"]] = relationship(cascade="all, delete-orphan")


class BidSection(Base):
    """标书章节。level=1 为一级标题，依此类推。"""

    __tablename__ = "bid_sections"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("bid_projects.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer, default=0)
    level: Mapped[int] = mapped_column(Integer, default=1)
    title: Mapped[str] = mapped_column(String(512))
    # 该章节要覆盖的招标要求（星号项 / 评分点）编号，逗号分隔
    requirement_refs: Mapped[str] = mapped_column(Text, default="")
    intent: Mapped[str] = mapped_column(Text, default="")
    content: Mapped[str] = mapped_column(Text, default="")
    word_count: Mapped[int] = mapped_column(Integer, default=0)
    # empty / generating / ready / failed
    status: Mapped[str] = mapped_column(String(16), default="empty", index=True)
    error: Mapped[str] = mapped_column(Text, default="")
    # 事实核对结果（JSON 数组）：正文里找不到出处的事实，默认已遮罩为待补充占位
    fact_warnings: Mapped[str] = mapped_column(Text, default="")

    project: Mapped[BidProject] = relationship(back_populates="sections")
    versions: Mapped[list["SectionVersion"]] = relationship(cascade="all, delete-orphan")


class ExportTemplate(Base):
    """企业自有 Word 导出模板。内置默认模板存在 data/templates/default_bid.docx，不落表。"""

    __tablename__ = "export_templates"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(256))
    filename: Mapped[str] = mapped_column(String(512))
    stored_path: Mapped[str] = mapped_column(String(1024))
    # 模板里扫描到的未知变量（JSON 数组字符串），用于提示作者
    unknown_vars: Mapped[str] = mapped_column(Text, default="[]")
    has_body: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class SectionVersion(Base):
    """章节内容版本快照。

    每次内容发生变化（AI 生成 / AI 改写 / 手工保存 / 回滚）都追加一条，
    保证「重写不如上一版」时随时能退回去。
    """

    __tablename__ = "section_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    section_id: Mapped[int] = mapped_column(
        ForeignKey("bid_sections.id", ondelete="CASCADE"), index=True
    )
    version_no: Mapped[int] = mapped_column(Integer, default=1)
    title: Mapped[str] = mapped_column(String(512), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    word_count: Mapped[int] = mapped_column(Integer, default=0)
    # generate / rewrite / manual / rollback
    source: Mapped[str] = mapped_column(String(16), default="manual", index=True)
    # 改写指令或生成时的额外要求，便于追溯「这一版为什么长这样」
    instruction: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class ProjectSnapshot(Base):
    """整本标书快照。

    重建目录会删除全部章节，这是唯一可能误删大量已写内容的操作，
    所以在删除前整体存一份，支持整本恢复。
    """

    __tablename__ = "project_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("bid_projects.id", ondelete="CASCADE"), index=True
    )
    reason: Mapped[str] = mapped_column(String(128), default="")
    # [{seq, level, title, intent, requirement_refs, content, word_count, status}, ...]
    payload: Mapped[str] = mapped_column(Text, default="[]")
    section_count: Mapped[int] = mapped_column(Integer, default=0)
    filled_count: Mapped[int] = mapped_column(Integer, default=0)
    word_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class User(Base):
    """系统用户。

    角色：admin 管理员 / editor 投标专员 / viewer 只读。
    不存明文密码，password_hash 为 pbkdf2_sha256$轮数$盐$摘要。
    """

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(64), default="")
    password_hash: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(16), default="editor")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

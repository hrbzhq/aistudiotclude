"""Pydantic 数据结构：API 出入参 + 招标文件抽取结果 Schema。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------
# 招标文件结构化抽取结果
# --------------------------------------------------------------------------
class StarRequirement(BaseModel):
    """星号项 / 否决项 —— 漏一条即废标，是全系统最高优先级的对象。"""

    id: str = Field(description="形如 S1、S2，由抽取阶段生成")
    content: str = Field(description="原文表述，尽量逐字保留")
    category: str = Field(default="其他", description="资格/技术/商务/格式/其他")
    is_star: bool = Field(default=True, description="是否为星号或否决条款")


class QualificationItem(BaseModel):
    id: str = Field(description="形如 Q1")
    name: str = Field(description="资质名称，如 建筑工程施工总承包二级")
    requirement: str = Field(default="", description="具体要求原文")
    mandatory: bool = Field(default=True, description="是否为强制性/否决性要求")


class ScoringItem(BaseModel):
    id: str = Field(description="形如 P1")
    category: str = Field(default="", description="评分大类，如 商务部分/技术部分")
    item: str = Field(description="评分项名称")
    max_score: float = Field(default=0, description="满分分值")
    criteria: str = Field(default="", description="评分标准原文")


class TenderExtraction(BaseModel):
    """一份招标文件解析后的完整结构化结果。"""

    project_name: str = ""
    project_code: str = ""
    tenderer: str = Field(default="", description="招标人")
    agency: str = Field(default="", description="代理机构")
    budget: str = ""
    bid_deadline: str = Field(default="", description="投标截止时间")
    bid_bond: str = Field(default="", description="投标保证金要求")
    project_scope: str = Field(default="", description="项目概况与招标范围")

    star_requirements: list[StarRequirement] = Field(default_factory=list)
    qualifications: list[QualificationItem] = Field(default_factory=list)
    scoring_items: list[ScoringItem] = Field(default_factory=list)
    format_requirements: list[str] = Field(default_factory=list)
    required_documents: list[str] = Field(default_factory=list)
    response_points: list[str] = Field(default_factory=list, description="需逐条响应的实质性要求")
    notes: list[str] = Field(default_factory=list, description="其他风险提示")


# --------------------------------------------------------------------------
# 知识库
# --------------------------------------------------------------------------
class KnowledgeDocOut(BaseModel):
    id: int
    title: str
    category: str
    filename: str
    char_count: int
    chunk_count: int
    status: str
    error: str = ""
    created_at: datetime | None = None

    model_config = {"from_attributes": True}


class KnowledgeSearchRequest(BaseModel):
    query: str
    top_k: int = 6
    categories: list[str] | None = None


class KnowledgeSearchHit(BaseModel):
    doc_id: int
    doc_title: str
    category: str
    chunk_id: int
    page: int
    score: float
    text: str


# --------------------------------------------------------------------------
# 招标 / 标书
# --------------------------------------------------------------------------
class TenderOut(BaseModel):
    id: int
    name: str
    filename: str
    page_count: int
    parse_status: str
    parse_error: str = ""
    parse_warning: str = ""
    extracted: TenderExtraction = Field(default_factory=TenderExtraction)
    created_at: datetime | None = None


class ProjectCreate(BaseModel):
    tender_id: int
    name: str | None = None


class SectionOut(BaseModel):
    id: int
    seq: int
    level: int
    title: str
    intent: str = ""
    requirement_refs: str = ""
    content: str = ""
    word_count: int
    status: str
    error: str = ""
    # 事实核对结果（JSON 字符串，前端解析）：无出处的事实及其原值
    fact_warnings: str = ""

    model_config = {"from_attributes": True}


class ProjectOut(BaseModel):
    id: int
    tender_id: int
    name: str
    status: str
    created_at: datetime | None = None
    sections: list[SectionOut] = Field(default_factory=list)


class SectionUpdate(BaseModel):
    title: str | None = None
    content: str | None = None
    intent: str | None = None


class GenerateRequest(BaseModel):
    words: int | None = Field(default=None, description="目标字数，默认取配置")
    top_k: int | None = Field(default=None, description="检索素材条数")
    extra_instruction: str = Field(default="", description="额外写作要求")


class RewriteRequest(BaseModel):
    instruction: str = Field(description="改写要求，如 更简洁、强化技术细节、贴合评分点")


class ComplianceItemOut(BaseModel):
    requirement_id: str
    content: str
    category: str
    status: str = Field(description="covered / partial / missing")
    evidence: str = ""
    section_id: int | None = None


class ComplianceReport(BaseModel):
    # ok：正常校验；insufficient_input：没有可校验的要求，结论不可用
    status: str = Field(default="ok", description="ok / insufficient_input")
    message: str = ""
    total: int = 0
    covered: int = 0
    partial: int = 0
    missing: int = 0
    items: list[ComplianceItemOut] = Field(default_factory=list)


# --------------------------------------------------------------------------
# 版本历史
# --------------------------------------------------------------------------
class SectionVersionOut(BaseModel):
    id: int
    version_no: int
    title: str = ""
    word_count: int = 0
    source: str = "manual"
    instruction: str = ""
    created_at: datetime | None = None
    # 列表只带正文摘要，完整正文走单独接口
    preview: str = ""


class ProjectSnapshotOut(BaseModel):
    id: int
    project_id: int
    reason: str = ""
    section_count: int = 0
    filled_count: int = 0
    word_count: int = 0
    created_at: datetime | None = None

    model_config = {"from_attributes": True}


# --------------------------------------------------------------------------
# 认证与权限
# --------------------------------------------------------------------------
class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    id: int
    username: str
    display_name: str = ""
    role: str
    is_active: bool
    must_change_password: bool = False
    last_login_at: datetime | None = None
    created_at: datetime | None = None

    model_config = {"from_attributes": True}


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut


class UserCreate(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(default="", max_length=64)
    role: str = Field(default="editor", description="admin / editor / viewer")


class UserUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=64)
    role: str | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=128)


class PasswordChange(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)

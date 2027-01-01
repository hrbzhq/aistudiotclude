"""全局配置：全部通过环境变量覆盖，便于私有化部署。"""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ---------- 基础 ----------
    app_name: str = "商务智能体 · 标书生成平台"
    data_dir: Path = Path("data")
    host: str = "0.0.0.0"
    port: int = 8080

    # ---------- 大模型（内网 OpenAI 兼容网关）----------
    llm_base_url: str = "http://127.0.0.1:9000/v1"
    llm_api_key: str = "internal-key"
    llm_model: str = "qwen3-32b-instruct"
    llm_embed_model: str = "bge-m3"
    llm_timeout: int = 600
    llm_temperature: float = 0.3
    llm_max_tokens: int = 4096
    # 单次送模型的字符上限，超出则分窗抽取后合并
    llm_context_chars: int = 24000

    # ---------- 知识库 / 检索 ----------
    chunk_size: int = 800
    chunk_overlap: int = 120
    retrieval_top_k: int = 6
    retrieval_min_score: float = 0.25

    # ---------- 生成 ----------
    section_default_words: int = 900

    # ---------- 版本历史 ----------
    # 每个章节保留的最近版本数，超出后删除最旧的
    section_version_limit: int = 30

    # ---------- OCR（扫描件识别）----------
    # auto: 优先 PaddleOCR，不可用则回退内网视觉模型；也可显式指定 paddle / vlm
    # none: 关闭 OCR，扫描页会被记为识别缺口并在接口里告警
    ocr_provider: str = "auto"
    # 单页文本少于该字符数就判定为扫描页，转去 OCR
    ocr_min_chars_per_page: int = 30
    ocr_dpi: int = 200
    ocr_lang: str = "ch"
    # 整份文档 OCR 页数上限，超出直接报错，避免静默丢弃页面
    ocr_max_pages: int = 300
    # 无 OCR 时允许跳过的扫描页占比上限；超过则整份报错，避免只解析出零星几页还当成完整文件
    ocr_max_scanned_ratio: float = 0.3
    # 视觉模型名，留空则复用 LLM_MODEL
    ocr_vlm_model: str = ""
    ocr_vlm_timeout: int = 300

    # ---------- 认证与权限 ----------
    # JWT 签名密钥。留空则首次启动自动生成并写入 data/.secret_key，重启后沿用
    auth_secret: str = ""
    # 登录令牌有效期（分钟）
    auth_token_ttl_minutes: int = 720
    # 首次启动创建的管理员账号
    admin_username: str = "admin"
    # 留空则自动生成随机密码并打印到日志（仅首次创建时）
    admin_initial_password: str = ""
    # 是否强制登录。仅用于本地调试，生产环境不要关闭
    auth_enabled: bool = True

    # ==================== 事实核对 ====================
    # 生成后自动核对金额/日期/证书编号/百分比是否有出处
    fact_check_enabled: bool = True
    # 无出处的事实自动换成【待补充】占位（关闭则只在导出时拦截，交由人工处理）
    fact_auto_mask: bool = True
    # 存在未处理的疑似编造事实时拒绝导出
    fact_block_export: bool = True

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.db_path}"

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def export_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def template_dir(self) -> Path:
        return self.data_dir / "templates"


settings = Settings()


def ensure_dirs() -> None:
    for p in (settings.data_dir, settings.upload_dir, settings.export_dir, settings.template_dir):
        p.mkdir(parents=True, exist_ok=True)

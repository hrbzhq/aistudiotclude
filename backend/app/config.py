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


settings = Settings()


def ensure_dirs() -> None:
    for p in (settings.data_dir, settings.upload_dir, settings.export_dir):
        p.mkdir(parents=True, exist_ok=True)

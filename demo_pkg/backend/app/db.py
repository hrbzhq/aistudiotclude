"""数据库连接与会话管理（SQLite，可平滑替换为 PostgreSQL）。"""

from __future__ import annotations

import logging
from collections.abc import Iterator

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings

logger = logging.getLogger(__name__)

engine = create_engine(
    settings.database_url,
    connect_args={"check_same_thread": False},
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# 后续新增的列：create_all 不会给已存在的表补列，这里做一次轻量对齐，
# 避免升级版本后老库直接报 "no such column"。
_LATE_COLUMNS: dict[str, dict[str, str]] = {
    "tenders": {"parse_warning": "TEXT DEFAULT ''"},
    "bid_sections": {"fact_warnings": "TEXT DEFAULT ''"},
}


def init_db() -> None:
    from . import models  # noqa: F401  确保模型注册到元数据

    Base.metadata.create_all(bind=engine)
    _align_columns()


def _align_columns() -> None:
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    with engine.begin() as conn:
        for table, columns in _LATE_COLUMNS.items():
            if table not in tables:
                continue
            present = {col["name"] for col in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name in present:
                    continue
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                logger.info("已为表 %s 补充列 %s", table, name)

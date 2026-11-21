"""
資料庫連接和設定
"""

from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession

try:
    from sqlalchemy.ext.asyncio import async_sessionmaker
except ImportError:
    from sqlalchemy.orm import sessionmaker as async_sessionmaker
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy import MetaData
from typing import AsyncGenerator
import logging

import os
import sys
from core.database_url import make_async_database_url, make_async_engine_kwargs

# 設定日誌
logger = logging.getLogger(__name__)

# 檢查是否在測試環境中
_is_testing = (
    "pytest" in sys.modules
    or os.getenv("TESTING", "").lower() == "true"
    or os.getenv("ENV", "") == "test"
)

if not _is_testing:
    try:
        from app.settings import settings

        # 建立異步資料庫引擎
        engine = create_async_engine(
            make_async_database_url(settings.database.url),
            echo=settings.app.debug,
            future=True,
            pool_pre_ping=True,
            **make_async_engine_kwargs(
                settings.database.url,
                pool_size=settings.database.pool_size,
                max_overflow=settings.database.max_overflow,
            ),
        )
    except Exception as e:
        # 如果設定有問題，則使用記憶體資料庫
        logger.warning(
            f"Failed to load database settings, using in-memory database: {e}"
        )
        engine = create_async_engine(
            "sqlite+aiosqlite:///:memory:", echo=False, future=True
        )
else:
    # 測試環境中使用同步 SQLite 記憶體資料庫
    from sqlalchemy import create_engine

    engine = None  # 在測試中不創建引擎，讓測試自己處理

# 建立異步會話工廠
if engine is not None:
    from core.metrics import instrument_database

    instrument_database(engine.sync_engine)
    AsyncSessionLocal = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
else:
    AsyncSessionLocal = None

# 建立基礎模型類別
# 設定元數據命名約定
convention = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# 在測試環境中，我們需要處理表重複定義的問題
if _is_testing:
    # 使用獨立的 metadata，避免表重複定義
    metadata = MetaData(naming_convention=convention)
    Base = declarative_base(metadata=metadata)
else:
    Base = declarative_base()
    Base.metadata = MetaData(naming_convention=convention)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """取得資料庫會話"""
    if AsyncSessionLocal is None:
        raise RuntimeError(
            "Database not initialized. AsyncSessionLocal is None. "
            "This usually happens in test environments. "
            "Please ensure the database is properly configured."
        )

    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


# 別名函式以保持向後相容性
get_db_session = get_db

"""SQLAlchemy 2.0 async setup."""
from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


_settings = get_settings()

engine = create_async_engine(
    _settings.database_url,
    pool_size=20,
    max_overflow=40,
    # pool_pre_ping=True вызывает asyncpg InterfaceError "another operation
    # is in progress" под конкурентной нагрузкой, потому что ping выполняет
    # transaction.start на коннекшне, который может быть параллельно занят
    # другой корутиной. Отключаем; SQLAlchemy сам пересоздаёт коннекшн при
    # ошибке протокола.
    pool_pre_ping=False,
    pool_recycle=1800,
    echo=False,
)

async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with async_session_factory() as session:
        yield session

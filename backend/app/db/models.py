"""SQLAlchemy ORM."""
from __future__ import annotations

from sqlalchemy import BigInteger, Boolean, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base


class Market(Base):
    __tablename__ = "markets"

    market_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    condition_id: Mapped[str] = mapped_column(String(66), nullable=False, index=True)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    creator: Mapped[str] = mapped_column(String(42), nullable=False)
    yes_token_id: Mapped[str] = mapped_column(String(66), nullable=False)
    no_token_id: Mapped[str] = mapped_column(String(66), nullable=False)
    yes_price: Mapped[int] = mapped_column(BigInteger, nullable=False, default=500_000)
    no_price: Mapped[int] = mapped_column(BigInteger, nullable=False, default=500_000)
    volume_24h: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    resolved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    outcome: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Order(Base):
    __tablename__ = "orders"

    order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    order_hash: Mapped[str] = mapped_column(String(66), nullable=False, unique=True, index=True)
    maker: Mapped[str] = mapped_column(String(42), nullable=False, index=True)
    market_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    condition_id: Mapped[str] = mapped_column(String(66), nullable=False)
    token_id: Mapped[str] = mapped_column(String(66), nullable=False, index=True)
    outcome: Mapped[int] = mapped_column(Integer, nullable=False)
    side: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[int] = mapped_column(BigInteger, nullable=False)
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    filled_size: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    remaining_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="OPEN")
    # TODO: расширить до NUMERIC(78,0) для полного uint256 salt из EIP-712.
    # Сейчас BIGINT (signed int64, max 2^63-1) — клиенты обязаны генерить salt
    # в диапазоне 0..2^63-1, иначе INSERT падает с asyncpg DataError.
    # Фронт уже соблюдает (48 бит), бот ограничен 56 битами в clob_client.py.
    salt: Mapped[int] = mapped_column(BigInteger, nullable=False)
    maker_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    taker_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expiration: Mapped[int] = mapped_column(BigInteger, nullable=False)
    nonce: Mapped[int] = mapped_column(BigInteger, nullable=False)
    signature: Mapped[str] = mapped_column(String(132), nullable=False)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)

    __table_args__ = (
        Index("ix_orders_book", "token_id", "side", "price", "status"),
        Index("ix_orders_maker_status", "maker", "status"),
    )


class Trade(Base):
    __tablename__ = "trades"

    trade_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    market_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    condition_id: Mapped[str] = mapped_column(String(66), nullable=False)
    maker: Mapped[str] = mapped_column(String(42), nullable=False, index=True)
    taker: Mapped[str] = mapped_column(String(42), nullable=False, index=True)
    maker_order_id: Mapped[str] = mapped_column(String(64), nullable=False)
    taker_order_id: Mapped[str] = mapped_column(String(64), nullable=False)
    token_id: Mapped[str] = mapped_column(String(66), nullable=False)
    price: Mapped[int] = mapped_column(BigInteger, nullable=False)
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    timestamp: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    tx_hash: Mapped[str | None] = mapped_column(String(66), nullable=True)
    settled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)

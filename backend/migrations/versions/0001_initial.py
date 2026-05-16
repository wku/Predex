"""initial schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-05-12
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "markets",
        sa.Column("market_id", sa.String(64), primary_key=True),
        sa.Column("condition_id", sa.String(66), nullable=False),
        sa.Column("question", sa.Text, nullable=False),
        sa.Column("creator", sa.String(42), nullable=False),
        sa.Column("yes_token_id", sa.String(66), nullable=False),
        sa.Column("no_token_id", sa.String(66), nullable=False),
        sa.Column("yes_price", sa.BigInteger, nullable=False, server_default="500000"),
        sa.Column("no_price", sa.BigInteger, nullable=False, server_default="500000"),
        sa.Column("volume_24h", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("created_at", sa.BigInteger, nullable=False),
        sa.Column("resolved", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("outcome", sa.Integer, nullable=True),
    )
    op.create_index("ix_markets_condition_id", "markets", ["condition_id"])

    op.create_table(
        "orders",
        sa.Column("order_id", sa.String(64), primary_key=True),
        sa.Column("order_hash", sa.String(66), nullable=False, unique=True),
        sa.Column("maker", sa.String(42), nullable=False),
        sa.Column("market_id", sa.String(64), nullable=False),
        sa.Column("condition_id", sa.String(66), nullable=False),
        sa.Column("token_id", sa.String(66), nullable=False),
        sa.Column("outcome", sa.Integer, nullable=False),
        sa.Column("side", sa.Integer, nullable=False),
        sa.Column("price", sa.BigInteger, nullable=False),
        sa.Column("size", sa.BigInteger, nullable=False),
        sa.Column("filled_size", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("remaining_size", sa.BigInteger, nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="OPEN"),
        sa.Column("salt", sa.BigInteger, nullable=False),
        sa.Column("maker_amount", sa.BigInteger, nullable=False),
        sa.Column("taker_amount", sa.BigInteger, nullable=False),
        sa.Column("expiration", sa.BigInteger, nullable=False),
        sa.Column("nonce", sa.BigInteger, nullable=False),
        sa.Column("signature", sa.String(132), nullable=False),
        sa.Column("created_at", sa.BigInteger, nullable=False),
        sa.Column("updated_at", sa.BigInteger, nullable=False),
    )
    op.create_index("ix_orders_order_hash", "orders", ["order_hash"], unique=True)
    op.create_index("ix_orders_maker", "orders", ["maker"])
    op.create_index("ix_orders_market_id", "orders", ["market_id"])
    op.create_index("ix_orders_token_id", "orders", ["token_id"])
    op.create_index("ix_orders_book", "orders", ["token_id", "side", "price", "status"])
    op.create_index("ix_orders_maker_status", "orders", ["maker", "status"])

    op.create_table(
        "trades",
        sa.Column("trade_id", sa.String(64), primary_key=True),
        sa.Column("market_id", sa.String(64), nullable=False),
        sa.Column("condition_id", sa.String(66), nullable=False),
        sa.Column("maker", sa.String(42), nullable=False),
        sa.Column("taker", sa.String(42), nullable=False),
        sa.Column("maker_order_id", sa.String(64), nullable=False),
        sa.Column("taker_order_id", sa.String(64), nullable=False),
        sa.Column("token_id", sa.String(66), nullable=False),
        sa.Column("price", sa.BigInteger, nullable=False),
        sa.Column("size", sa.BigInteger, nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("timestamp", sa.BigInteger, nullable=False),
        sa.Column("tx_hash", sa.String(66), nullable=True),
        sa.Column("settled", sa.Boolean, nullable=False, server_default=sa.text("false")),
    )
    op.create_index("ix_trades_market_id", "trades", ["market_id"])
    op.create_index("ix_trades_maker", "trades", ["maker"])
    op.create_index("ix_trades_taker", "trades", ["taker"])
    op.create_index("ix_trades_timestamp", "trades", ["timestamp"])
    op.create_index("ix_trades_settled", "trades", ["settled"])


def downgrade() -> None:
    op.drop_table("trades")
    op.drop_table("orders")
    op.drop_table("markets")

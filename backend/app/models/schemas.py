"""msgspec структуры для API и внутреннего обмена.

USDC имеет 6 знаков. Все amount — целые в наименьших единицах (1 USDC = 1_000_000).
Цены в micro-USDC за токен (1.0 USDC = PRICE_SCALE = 1_000_000).
"""
from __future__ import annotations

from enum import IntEnum, StrEnum

import msgspec

PRICE_SCALE = 1_000_000


class Side(IntEnum):
    BUY = 0
    SELL = 1


class OrderStatus(StrEnum):
    OPEN = "OPEN"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


class OrderType(StrEnum):
    """Тип ордера определяет поведение при размещении.

    GTC       — Good-Til-Cancelled. Лимитный, висит до отмены/expiration
    GTD       — Good-Til-Date. Лимитный с явным expiration (то же что GTC, разница в UX)
    MARKET    — кроссит стакан до полного fill или конца ликвидности (как IOC по цене best)
    FOK       — Fill-Or-Kill. Должен исполниться полностью при размещении, иначе reject
    IOC       — Immediate-Or-Cancel. Исполняется сколько может сейчас, остаток отменяется
    POST_ONLY — должен быть maker. Если кроссит спред — reject
    """

    LIMIT = "LIMIT"           # alias к GTC, для backward compatibility
    GTC = "GTC"
    GTD = "GTD"
    MARKET = "MARKET"
    FOK = "FOK"
    IOC = "IOC"
    POST_ONLY = "POST_ONLY"


class TradeKind(StrEnum):
    NORMAL = "NORMAL"
    MINT = "MINT"
    MERGE = "MERGE"


class Outcome(IntEnum):
    YES = 0
    NO = 1


# ============================================================
# Signed order — то что клиент подписывает EIP-712 и шлёт
# ============================================================


class SignedOrder(msgspec.Struct, frozen=True, kw_only=True):
    salt: int
    maker: str                  # 0x address
    token_id: str               # 0x-hex bytes32 = positionId
    maker_amount: int
    taker_amount: int
    side: Side
    expiration: int             # unix seconds
    nonce: int
    signature: str              # 0x + 130 hex chars


class OrderRecord(msgspec.Struct, kw_only=True):
    order_id: str
    order_hash: str
    maker: str
    market_id: str
    condition_id: str
    token_id: str
    outcome: int
    side: Side
    price: int                  # micro-USDC per token
    size: int                   # tokens (raw, 6 знаков)
    filled_size: int
    remaining_size: int
    status: OrderStatus
    salt: int
    maker_amount: int
    taker_amount: int
    expiration: int
    nonce: int
    signature: str
    created_at: int             # ms
    updated_at: int


# ============================================================
# Trade
# ============================================================


class TradeRecord(msgspec.Struct, kw_only=True):
    trade_id: str
    market_id: str
    condition_id: str
    maker: str
    taker: str
    maker_order_id: str
    taker_order_id: str
    token_id: str
    price: int
    size: int
    kind: TradeKind
    timestamp: int
    tx_hash: str | None = None
    settled: bool = False


# ============================================================
# Market
# ============================================================


class MarketRecord(msgspec.Struct, kw_only=True):
    market_id: str
    condition_id: str
    question: str
    creator: str
    yes_token_id: str
    no_token_id: str
    yes_price: int
    no_price: int
    volume_24h: int
    created_at: int
    resolved: bool
    outcome: int | None = None


# ============================================================
# API contracts
# ============================================================


class PlaceOrderRequest(msgspec.Struct, kw_only=True):
    market_id: str
    outcome: int
    signed_order: SignedOrder


class SmartOrderRequest(msgspec.Struct, kw_only=True):
    """Smart router: размещение через outcome+side, без ручного расчёта tokenId/amounts."""

    market_id: str
    outcome: int
    side: Side
    order_type: OrderType
    size: int                    # tokens
    price: int | None = None     # для LIMIT, в micro-USDC
    max_slippage_bps: int | None = None  # для MARKET
    signed_order: SignedOrder


class CancelOrderRequest(msgspec.Struct, kw_only=True):
    """Cancel запрос с EIP-712 подписью.

    Maker подписывает OrderCancel(orderId, maker, timestamp). Бэкенд проверяет
    подпись и timestamp не старше MAX_CANCEL_AGE_SEC.
    """

    order_id: str
    maker: str
    timestamp: int             # unix seconds
    signature: str             # 0x + 130 hex chars


class OrderbookLevel(msgspec.Struct, frozen=True):
    price: int
    size: int
    order_count: int


class OrderbookSnapshot(msgspec.Struct, kw_only=True):
    market_id: str
    token_id: str
    bids: list[OrderbookLevel]
    asks: list[OrderbookLevel]
    last_updated: int


class CreateMarketRequest(msgspec.Struct, kw_only=True):
    question: str
    question_id: str             # 0x bytes32


class ResolveMarketRequest(msgspec.Struct, kw_only=True):
    market_id: str
    outcome: int                 # 0 = YES wins, 1 = NO wins


class ExecutionLevel(msgspec.Struct, frozen=True):
    price: int
    size: int
    cumulative_size: int
    cost: int                    # tokens * price / PRICE_SCALE = USDC


class ExecutionPlan(msgspec.Struct, kw_only=True):
    order_type: OrderType
    total_size: int
    levels: list[ExecutionLevel]
    average_price: int
    total_cost: int
    slippage_bps: int
    worst_price: int
    best_price: int
    feasible: bool
    reason: str | None = None


class PortfolioPosition(msgspec.Struct, kw_only=True):
    market_id: str
    condition_id: str
    question: str
    yes_token_id: str
    no_token_id: str
    yes_balance: int
    no_balance: int
    yes_price: int
    no_price: int
    resolved: bool = False
    outcome: int | None = None


class PortfolioResponse(msgspec.Struct, kw_only=True):
    address: str
    positions: list[PortfolioPosition]
    usdc_balance: int
    open_orders_count: int


class HealthResponse(msgspec.Struct, frozen=True):
    status: str
    order_count: int
    matching_engine_running: bool
    block_monitor_running: bool
    current_block: int

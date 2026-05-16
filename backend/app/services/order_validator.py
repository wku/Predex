"""Валидация advanced order types при размещении.

Логика для каждого типа выполняется ДО создания записи в БД. Если ордер не проходит
проверку (FOK не может заполниться полностью, POST_ONLY кроссит спред) — placement
завершается с ошибкой без записи в orderbook.

GTC/GTD/LIMIT — никаких проверок (по умолчанию).
MARKET/FOK/IOC — нужна предварительная симуляция через Smart Router.
POST_ONLY — нужна проверка best ask/bid против цены ордера.
"""
from __future__ import annotations

from dataclasses import dataclass

import structlog

from app.models.schemas import (
    PRICE_SCALE,
    ExecutionPlan,
    OrderType,
    Side,
    SignedOrder,
)
from app.services.order_manager import OrderManager
from app.services.smart_router import SmartRouter

log = structlog.get_logger()


@dataclass
class ValidationResult:
    ok: bool
    reason: str | None = None
    fillable_size: int = 0   # сколько может заполниться сразу (для IOC)
    plan: ExecutionPlan | None = None


class OrderValidator:
    """Проверяет advanced order types перед размещением."""

    def __init__(self, order_manager: OrderManager) -> None:
        self.om = order_manager
        self.router = SmartRouter(order_manager)

    async def validate(
        self,
        *,
        order_type: OrderType,
        market_id: str,
        outcome: int,
        side: Side,
        size: int,
        limit_price: int,
        signed_order: SignedOrder,
    ) -> ValidationResult:
        """Главная точка входа. Возвращает результат проверки.

        Если ok=True, ордер можно размещать. Для IOC fillable_size может быть < size
        (тогда reminder будет cancelled сразу после placement).
        """
        # GTC, GTD, LIMIT — без дополнительной проверки
        if order_type in (OrderType.GTC, OrderType.GTD, OrderType.LIMIT):
            return ValidationResult(ok=True, fillable_size=size)

        # POST_ONLY — проверяем что ордер не кроссит спред
        if order_type == OrderType.POST_ONLY:
            return await self._validate_post_only(
                market_id=market_id,
                outcome=outcome,
                side=side,
                limit_price=limit_price,
            )

        # MARKET, FOK, IOC — нужен execution plan
        plan = await self.router.plan_execution(
            market_id=market_id,
            outcome=outcome,
            side=side,
            order_type=OrderType.MARKET if order_type == OrderType.MARKET else OrderType.LIMIT,
            size=size,
            limit_price=limit_price if order_type != OrderType.MARKET else None,
            max_slippage_bps=None,
        )

        cumulative = sum(level.size for level in plan.levels)

        if order_type == OrderType.FOK:
            # FOK: должно заполниться полностью
            if cumulative < size:
                return ValidationResult(
                    ok=False,
                    reason=f"FOK cannot fill full size. Only {cumulative} of {size} available",
                    plan=plan,
                )
            return ValidationResult(ok=True, fillable_size=size, plan=plan)

        if order_type == OrderType.IOC:
            # IOC: исполняется сколько может, остаток отменяется
            # Если ничего не заполнится — отказ
            if cumulative == 0:
                return ValidationResult(
                    ok=False,
                    reason="IOC: no liquidity to fill any portion",
                    plan=plan,
                )
            return ValidationResult(ok=True, fillable_size=cumulative, plan=plan)

        if order_type == OrderType.MARKET:
            # MARKET: должен заполниться полностью, иначе reject
            if not plan.feasible:
                return ValidationResult(
                    ok=False,
                    reason=plan.reason or "Market order infeasible",
                    plan=plan,
                )
            return ValidationResult(ok=True, fillable_size=size, plan=plan)

        return ValidationResult(ok=False, reason=f"Unknown order type {order_type}")

    async def _validate_post_only(
        self,
        *,
        market_id: str,
        outcome: int,
        side: Side,
        limit_price: int,
    ) -> ValidationResult:
        """POST_ONLY: ордер не должен кроссить лучшую противоположную котировку."""
        market = await self.om.get_market(market_id)
        if market is None:
            return ValidationResult(ok=False, reason="Market not found")

        token_id = market.yes_token_id if outcome == 0 else market.no_token_id
        opp_side = Side.SELL if side == Side.BUY else Side.BUY
        opp_orders = await self.om.get_orders_for_token(token_id, opp_side, limit=5)

        if not opp_orders:
            # Противоположная сторона пустая — можно размещать
            return ValidationResult(ok=True)

        best_opp = opp_orders[0].price

        if side == Side.BUY and limit_price >= best_opp:
            return ValidationResult(
                ok=False,
                reason=(
                    f"POST_ONLY rejected: BUY price {limit_price} crosses best ask {best_opp}"
                ),
            )
        if side == Side.SELL and limit_price <= best_opp:
            return ValidationResult(
                ok=False,
                reason=(
                    f"POST_ONLY rejected: SELL price {limit_price} crosses best bid {best_opp}"
                ),
            )

        return ValidationResult(ok=True)

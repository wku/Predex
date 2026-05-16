"""Smart Router — план исполнения для MARKET/LIMIT ордеров.

Портирован из server/src/services/smartRouter.ts. Симулирует как ордер заполнится
по уровням orderbook, считает среднюю цену, slippage, feasibility.

Используется для preview перед размещением, а также для market-orders которые
должны бить через несколько уровней.
"""
from __future__ import annotations

import structlog

from app.models.schemas import (
    PRICE_SCALE,
    ExecutionLevel,
    ExecutionPlan,
    OrderType,
    OrderbookLevel,
    Side,
)
from app.services.order_manager import OrderManager

log = structlog.get_logger()


class SmartRouter:
    def __init__(self, order_manager: OrderManager) -> None:
        self.om = order_manager

    async def plan_execution(
        self,
        *,
        market_id: str,
        outcome: int,
        side: Side,
        order_type: OrderType,
        size: int,
        limit_price: int | None = None,
        max_slippage_bps: int | None = None,
    ) -> ExecutionPlan:
        market = await self.om.get_market(market_id)
        if market is None:
            return _infeasible(order_type, size, "Market not found")

        token_id = market.yes_token_id if outcome == 0 else market.no_token_id

        # Для BUY мы матчимся против asks, для SELL — против bids
        opp_side = Side.SELL if side == Side.BUY else Side.BUY
        raw_orders = await self.om.get_orders_for_token(token_id, opp_side, limit=200)

        # Агрегируем в уровни цен
        levels_dict: dict[int, int] = {}
        for o in raw_orders:
            if o.remaining_size > 0:
                levels_dict[o.price] = levels_dict.get(o.price, 0) + o.remaining_size

        # BUY: сортируем asks по возрастанию (лучшая = низкая)
        # SELL: сортируем bids по убыванию (лучшая = высокая)
        sorted_levels = sorted(
            levels_dict.items(),
            key=lambda x: x[0] if side == Side.BUY else -x[0],
        )

        if not sorted_levels:
            return _infeasible(
                order_type, size,
                f"No {'sellers' if side == Side.BUY else 'buyers'} available",
            )

        best_price = sorted_levels[0][0]

        execution_levels: list[ExecutionLevel] = []
        remaining = size
        cumulative = 0
        total_cost = 0

        for price, level_size in sorted_levels:
            if remaining <= 0:
                break

            # Limit price check
            if order_type == OrderType.LIMIT and limit_price is not None:
                if side == Side.BUY and price > limit_price:
                    break
                if side == Side.SELL and price < limit_price:
                    break

            take = min(remaining, level_size)
            cumulative += take
            cost = (take * price) // PRICE_SCALE  # USDC = tokens * price / scale
            total_cost += cost

            execution_levels.append(
                ExecutionLevel(
                    price=price,
                    size=take,
                    cumulative_size=cumulative,
                    cost=cost,
                )
            )
            remaining -= take

        feasible = remaining <= 0
        actual_size = cumulative
        avg_price = (total_cost * PRICE_SCALE) // actual_size if actual_size > 0 else 0
        worst_price = execution_levels[-1].price if execution_levels else best_price

        slippage_bps = (
            abs(avg_price - best_price) * 10_000 // best_price
            if best_price > 0
            else 0
        )

        # Slippage check для MARKET
        if (
            order_type == OrderType.MARKET
            and max_slippage_bps is not None
            and slippage_bps > max_slippage_bps
        ):
            return ExecutionPlan(
                order_type=order_type,
                total_size=size,
                levels=execution_levels,
                average_price=avg_price,
                total_cost=total_cost,
                slippage_bps=slippage_bps,
                worst_price=worst_price,
                best_price=best_price,
                feasible=False,
                reason=f"Slippage {slippage_bps} bps > max {max_slippage_bps} bps",
            )

        return ExecutionPlan(
            order_type=order_type,
            total_size=size,
            levels=execution_levels,
            average_price=avg_price,
            total_cost=total_cost,
            slippage_bps=slippage_bps,
            worst_price=worst_price,
            best_price=best_price,
            feasible=feasible,
            reason=(
                None
                if feasible
                else f"Insufficient liquidity. Only {actual_size} of {size} available"
            ),
        )


def _infeasible(order_type: OrderType, size: int, reason: str) -> ExecutionPlan:
    return ExecutionPlan(
        order_type=order_type,
        total_size=size,
        levels=[],
        average_price=0,
        total_cost=0,
        slippage_bps=0,
        worst_price=0,
        best_price=0,
        feasible=False,
        reason=reason,
    )

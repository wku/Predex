"""Matching Engine.

Запускается фоном (asyncio task) каждые matching_interval_ms.
Для каждого активного market и каждого token (YES, NO) фетчит ордера из Redis,
сортирует price-time priority и матчит пересекающиеся.

Три режима settlement:
- NORMAL: BUY против SELL одного token_id
- MINT:   BUY YES + BUY NO одного condition (sum цен >= PRICE_SCALE, излишек ≤ TOL)
- MERGE:  SELL YES + SELL NO (sum цен <= PRICE_SCALE, недостача ≤ TOL)

TOLERANCE_PRICE — допуск на расхождение суммы цен от PRICE_SCALE.
Должен соответствовать контрактному TOLERANCE_WEI с учётом масштабирования.
"""
from __future__ import annotations

import asyncio
import secrets
import time

import structlog

from app.models.schemas import (
    PRICE_SCALE,
    MarketRecord,
    OrderRecord,
    OrderStatus,
    Side,
    TradeKind,
    TradeRecord,
)
from app.services.balance_reservation import BalanceReservation
from app.services.order_manager import OrderManager
from app.services.settlement import SettlementService
from app.utils.pricing import PriceUpdate, derive_yes_no_prices

log = structlog.get_logger()


# Допуск на сумму цен в MINT/MERGE. Соответствует TOLERANCE_WEI в контракте,
# масштабированному на PRICE_SCALE/min_fill. Для безопасности берём с запасом.
# Контракт допускает sum(payments) - fillAmount <= 4 wei. На самом маленьком
# fillAmount = 1 token это эквивалент 4 ppm = 4 единицы price (т.к. price scale 1e6).
TOLERANCE_PRICE = 4


class MatchingEngine:
    def __init__(
        self,
        order_manager: OrderManager,
        settlement: SettlementService,
        reservation: BalanceReservation,
        interval_ms: int = 100,
    ) -> None:
        self.om = order_manager
        self.settlement = settlement
        self.reservation = reservation
        self.interval_ms = interval_ms
        self._task: asyncio.Task | None = None
        self._running = False
        self._matching = False

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        log.info("matching_engine.started", interval_ms=self.interval_ms)

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def is_running(self) -> bool:
        return self._running

    async def _loop(self) -> None:
        while self._running:
            if not self._matching:
                self._matching = True
                try:
                    await self._match_cycle()
                except Exception as e:
                    log.error("matching_engine.cycle_error", error=str(e), exc_info=True)
                finally:
                    self._matching = False
            await asyncio.sleep(self.interval_ms / 1000)

    async def _match_cycle(self) -> None:
        markets = await self.om.list_markets(resolved=False)
        await asyncio.gather(
            *[self._match_market(m) for m in markets],
            return_exceptions=True,
        )
        await self._process_ioc_markers()

    async def _process_ioc_markers(self) -> None:
        try:
            keys = await self.om.redis.keys("ioc_marker:*")
            for key in keys:
                order_id = (
                    key.split(":", 1)[1]
                    if isinstance(key, str)
                    else key.decode().split(":", 1)[1]
                )
                order = await self.om.get_order(order_id)
                if order is None:
                    await self.om.redis.delete(key)
                    continue
                if order.status.value in ("OPEN", "PARTIALLY_FILLED"):
                    await self.om.cancel_order(order_id, order.maker)
                await self.om.redis.delete(key)
        except Exception as e:
            log.warning("ioc.cleanup_failed", error=str(e))

    async def _match_market(self, market: MarketRecord) -> None:
        await self._match_normal(market, market.yes_token_id)
        await self._match_normal(market, market.no_token_id)
        await self._match_mint(market)
        await self._match_merge(market)

    # ============================================================
    # NORMAL
    # ============================================================

    async def _match_normal(self, market: MarketRecord, token_id: str) -> None:
        bids = await self.om.get_orders_for_token(token_id, Side.BUY, limit=100)
        asks = await self.om.get_orders_for_token(token_id, Side.SELL, limit=100)

        bid_i = 0
        ask_i = 0
        last_trade_price: int | None = None

        while bid_i < len(bids) and ask_i < len(asks):
            bid = bids[bid_i]
            ask = asks[ask_i]

            if bid.remaining_size == 0 or bid.status not in (
                OrderStatus.OPEN,
                OrderStatus.PARTIALLY_FILLED,
            ):
                bid_i += 1
                continue
            if ask.remaining_size == 0 or ask.status not in (
                OrderStatus.OPEN,
                OrderStatus.PARTIALLY_FILLED,
            ):
                ask_i += 1
                continue

            if bid.price < ask.price:
                break

            match_size = min(bid.remaining_size, ask.remaining_size)
            if ask.created_at < bid.created_at:
                maker, taker = ask, bid
            else:
                maker, taker = bid, ask
            match_price = maker.price

            trade = self._create_trade(
                market=market,
                token_id=token_id,
                maker=maker,
                taker=taker,
                price=match_price,
                size=match_size,
                kind=TradeKind.NORMAL,
            )

            updated_bid = await self.om.update_order_fill(bid.order_id, match_size)
            updated_ask = await self.om.update_order_fill(ask.order_id, match_size)

            # Освобождаем резерв на исполненную часть (для bid — USDC, для ask — tokens)
            await self.reservation.release_on_fill(bid, match_size, match_price)
            await self.reservation.release_on_fill(ask, match_size, match_price)

            settle_maker = updated_ask if maker.side == Side.SELL else updated_bid
            settle_taker = updated_bid if maker.side == Side.SELL else updated_ask

            if settle_maker is not None and settle_taker is not None:
                await self.settlement.submit_normal(trade, settle_maker, settle_taker)
                await self.om.events.publish_trade(trade)

            volume_usdc = (match_size * match_price) // PRICE_SCALE
            await self.om.add_volume(market.market_id, volume_usdc)

            last_trade_price = match_price
            log.info(
                "trade.matched.normal",
                trade_id=trade.trade_id,
                size=match_size,
                price=match_price,
            )

            bid.remaining_size -= match_size
            ask.remaining_size -= match_size
            if bid.remaining_size == 0:
                bid_i += 1
            if ask.remaining_size == 0:
                ask_i += 1

        await self._refresh_market_price(market, token_id, bids, asks, last_trade_price)

    # ============================================================
    # MINT: BUY YES + BUY NO
    # ============================================================

    async def _match_mint(self, market: MarketRecord) -> None:
        yes_bids = await self.om.get_orders_for_token(market.yes_token_id, Side.BUY, limit=30)
        no_bids = await self.om.get_orders_for_token(market.no_token_id, Side.BUY, limit=30)

        for yes_buyer in yes_bids:
            if yes_buyer.remaining_size == 0 or yes_buyer.status not in (
                OrderStatus.OPEN,
                OrderStatus.PARTIALLY_FILLED,
            ):
                continue
            for no_buyer in no_bids:
                if no_buyer.remaining_size == 0 or no_buyer.status not in (
                    OrderStatus.OPEN,
                    OrderStatus.PARTIALLY_FILLED,
                ):
                    continue
                if yes_buyer.maker.lower() == no_buyer.maker.lower():
                    continue

                # Вариант D: sum >= PRICE_SCALE, излишек ≤ TOLERANCE
                price_sum = yes_buyer.price + no_buyer.price
                if price_sum < PRICE_SCALE:
                    continue
                if price_sum - PRICE_SCALE > TOLERANCE_PRICE:
                    continue

                match_size = min(yes_buyer.remaining_size, no_buyer.remaining_size)

                trade = self._create_trade(
                    market=market,
                    token_id=market.yes_token_id,
                    maker=yes_buyer,
                    taker=no_buyer,
                    price=yes_buyer.price,
                    size=match_size,
                    kind=TradeKind.MINT,
                )

                updated_yes = await self.om.update_order_fill(yes_buyer.order_id, match_size)
                updated_no = await self.om.update_order_fill(no_buyer.order_id, match_size)

                await self.reservation.release_on_fill(yes_buyer, match_size, yes_buyer.price)
                await self.reservation.release_on_fill(no_buyer, match_size, no_buyer.price)

                if updated_yes is not None and updated_no is not None:
                    await self.settlement.submit_mint(
                        trade, updated_yes, updated_no, market.condition_id
                    )
                    await self.om.events.publish_trade(trade)

                await self.om.add_volume(market.market_id, match_size)
                log.info(
                    "trade.matched.mint",
                    trade_id=trade.trade_id,
                    size=match_size,
                    yes_price=yes_buyer.price,
                    no_price=no_buyer.price,
                    price_sum=price_sum,
                )

                yes_buyer.remaining_size -= match_size
                no_buyer.remaining_size -= match_size
                if yes_buyer.remaining_size == 0:
                    break

    # ============================================================
    # MERGE: SELL YES + SELL NO
    # ============================================================

    async def _match_merge(self, market: MarketRecord) -> None:
        yes_asks = await self.om.get_orders_for_token(market.yes_token_id, Side.SELL, limit=30)
        no_asks = await self.om.get_orders_for_token(market.no_token_id, Side.SELL, limit=30)

        for yes_seller in yes_asks:
            if yes_seller.remaining_size == 0 or yes_seller.status not in (
                OrderStatus.OPEN,
                OrderStatus.PARTIALLY_FILLED,
            ):
                continue
            for no_seller in no_asks:
                if no_seller.remaining_size == 0 or no_seller.status not in (
                    OrderStatus.OPEN,
                    OrderStatus.PARTIALLY_FILLED,
                ):
                    continue
                if yes_seller.maker.lower() == no_seller.maker.lower():
                    continue

                # Вариант D зеркальный: sum <= PRICE_SCALE, недостача ≤ TOLERANCE
                price_sum = yes_seller.price + no_seller.price
                if price_sum > PRICE_SCALE:
                    continue
                if PRICE_SCALE - price_sum > TOLERANCE_PRICE:
                    continue

                match_size = min(yes_seller.remaining_size, no_seller.remaining_size)

                trade = self._create_trade(
                    market=market,
                    token_id=market.yes_token_id,
                    maker=yes_seller,
                    taker=no_seller,
                    price=yes_seller.price,
                    size=match_size,
                    kind=TradeKind.MERGE,
                )

                updated_yes = await self.om.update_order_fill(yes_seller.order_id, match_size)
                updated_no = await self.om.update_order_fill(no_seller.order_id, match_size)

                await self.reservation.release_on_fill(yes_seller, match_size, yes_seller.price)
                await self.reservation.release_on_fill(no_seller, match_size, no_seller.price)

                if updated_yes is not None and updated_no is not None:
                    await self.settlement.submit_merge(
                        trade, updated_yes, updated_no, market.condition_id
                    )
                    await self.om.events.publish_trade(trade)

                await self.om.add_volume(market.market_id, match_size)
                log.info(
                    "trade.matched.merge",
                    trade_id=trade.trade_id,
                    size=match_size,
                    yes_price=yes_seller.price,
                    no_price=no_seller.price,
                    price_sum=price_sum,
                )

                yes_seller.remaining_size -= match_size
                no_seller.remaining_size -= match_size
                if yes_seller.remaining_size == 0:
                    break

    # ============================================================
    # Helpers
    # ============================================================

    def _create_trade(
        self,
        *,
        market: MarketRecord,
        token_id: str,
        maker: OrderRecord,
        taker: OrderRecord,
        price: int,
        size: int,
        kind: TradeKind,
    ) -> TradeRecord:
        return TradeRecord(
            trade_id=f"trd_{int(time.time() * 1000)}_{secrets.token_hex(8)}",
            market_id=market.market_id,
            condition_id=market.condition_id,
            maker=maker.maker,
            taker=taker.maker,
            maker_order_id=maker.order_id,
            taker_order_id=taker.order_id,
            token_id=token_id,
            price=price,
            size=size,
            kind=kind,
            timestamp=int(time.time() * 1000),
        )

    async def _refresh_market_price(
        self,
        market: MarketRecord,
        token_id: str,
        bids: list[OrderRecord],
        asks: list[OrderRecord],
        last_trade_price: int | None,
    ) -> None:
        best_bid = next((o.price for o in bids if o.remaining_size > 0), None)
        best_ask = next((o.price for o in asks if o.remaining_size > 0), None)
        if best_bid is None and best_ask is None and last_trade_price is None:
            return

        effective_last = last_trade_price
        current_yes = (
            market.yes_price
            if token_id == market.yes_token_id
            else PRICE_SCALE - market.yes_price
        )

        yes_or_no, _ = derive_yes_no_prices(
            PriceUpdate(
                best_bid=best_bid,
                best_ask=best_ask,
                last_trade_price=effective_last,
                current_yes_price=current_yes,
            )
        )

        if token_id == market.yes_token_id:
            yes_price = yes_or_no
        else:
            yes_price = max(0, PRICE_SCALE - yes_or_no)
        no_price = max(0, PRICE_SCALE - yes_price)

        await self.om.update_market_prices(market.market_id, yes_price, no_price)

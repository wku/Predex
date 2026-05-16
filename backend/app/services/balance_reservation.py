"""Virtual balance reservation.

Проблема: backend проверяет balance/allowance на момент placement, но не
учитывает что у maker могут уже висеть другие открытые ордера, и суммарная
экспозиция превышает его реальные средства. При settlement один из ордеров
revert-нётся на InsufficientBalance/allowance, что плохо для UX и tracking.

Решение: трекаем в Redis сколько у каждого maker зарезервировано по
открытым ордерам отдельно для USDC (BUY стороной) и для tokens (SELL стороной,
ключ = positionId). При placement проверяем real_balance - reserved >= required,
при cancel/fill/expire освобождаем.

Ключи Redis:
    reserve:usdc:{maker_lower}                  → int (USDC wei зарезервировано)
    reserve:token:{maker_lower}:{token_id}      → int (tokens зарезервировано)
    reserve:by_order:{order_id}                 → JSON {kind, amount, token_id?}

reserve:by_order нужен чтобы при cancel/fill знать сколько освободить — мы
зафиксировали резерв при placement и снимаем по записи.

Принцип fail-safe: если резерв не нашли при release — логируем warning и
работаем дальше (резерв либо никогда не ставился из-за гонки, либо уже снят).
Лучше под-резерв чем пере-резерв.
"""
from __future__ import annotations

import json

import structlog
from redis.asyncio import Redis

from app.models.schemas import OrderRecord, PRICE_SCALE, Side

log = structlog.get_logger()


class BalanceReservation:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    @staticmethod
    def _usdc_key(maker: str) -> str:
        return f"reserve:usdc:{maker.lower()}"

    @staticmethod
    def _token_key(maker: str, token_id: str) -> str:
        return f"reserve:token:{maker.lower()}:{token_id.lower()}"

    @staticmethod
    def _by_order_key(order_id: str) -> str:
        return f"reserve:by_order:{order_id}"

    # ============================================================
    # Read
    # ============================================================

    async def get_reserved_usdc(self, maker: str) -> int:
        raw = await self.redis.get(self._usdc_key(maker))
        return int(raw) if raw else 0

    async def get_reserved_tokens(self, maker: str, token_id: str) -> int:
        raw = await self.redis.get(self._token_key(maker, token_id))
        return int(raw) if raw else 0

    # ============================================================
    # Reserve on placement
    # ============================================================

    async def reserve_for_order(self, signed_order_maker: str, side: Side, token_id: str,
                                maker_amount: int, order_id: str) -> None:
        """Резервирует ресурсы под новый ордер.

        BUY: резервируем makerAmount USDC.
        SELL: резервируем makerAmount tokens.
        """
        if side == Side.BUY:
            kind = "usdc"
            key = self._usdc_key(signed_order_maker)
            amount = maker_amount
            extra: dict = {}
        else:
            kind = "token"
            key = self._token_key(signed_order_maker, token_id)
            amount = maker_amount
            extra = {"token_id": token_id}

        pipe = self.redis.pipeline()
        pipe.incrby(key, amount)
        pipe.set(
            self._by_order_key(order_id),
            json.dumps({"kind": kind, "amount": amount, "maker": signed_order_maker.lower(), **extra}),
        )
        await pipe.execute()
        log.debug("reservation.added", order_id=order_id, kind=kind, amount=amount)

    # ============================================================
    # Release
    # ============================================================

    async def release_on_fill(self, order: OrderRecord, fill_size_tokens: int, fill_price: int) -> None:
        """Освобождает часть резерва пропорционально исполненному объёму.

        BUY: освобождаем usdc_released = fill_size * price / PRICE_SCALE (с тем же
             округлением что использует контракт settlement).
        SELL: освобождаем fill_size_tokens.
        """
        if fill_size_tokens == 0:
            return

        if order.side == Side.BUY:
            usdc_released = (fill_size_tokens * fill_price) // PRICE_SCALE
            await self._release_usdc(order.maker, usdc_released)
            await self._decrement_by_order(order.order_id, usdc_released)
        else:
            await self._release_tokens(order.maker, order.token_id, fill_size_tokens)
            await self._decrement_by_order(order.order_id, fill_size_tokens)

    async def release_full(self, order_id: str) -> None:
        """Снимает весь оставшийся резерв (cancel / expire)."""
        raw = await self.redis.get(self._by_order_key(order_id))
        if raw is None:
            return
        try:
            data = json.loads(raw)
        except Exception:
            log.warning("reservation.release_full.parse_failed", order_id=order_id)
            await self.redis.delete(self._by_order_key(order_id))
            return

        kind = data.get("kind")
        amount = int(data.get("amount", 0))
        maker = data.get("maker")
        if amount <= 0 or not maker:
            await self.redis.delete(self._by_order_key(order_id))
            return

        if kind == "usdc":
            await self._release_usdc(maker, amount)
        elif kind == "token":
            token_id = data.get("token_id")
            if token_id:
                await self._release_tokens(maker, token_id, amount)
        await self.redis.delete(self._by_order_key(order_id))
        log.debug("reservation.released_full", order_id=order_id, kind=kind, amount=amount)

    async def _release_usdc(self, maker: str, amount: int) -> None:
        if amount <= 0:
            return
        new_val = await self.redis.decrby(self._usdc_key(maker), amount)
        if new_val < 0:
            # Защита от уйти в минус из-за дублирующих вызовов
            await self.redis.set(self._usdc_key(maker), 0)
            log.warning("reservation.usdc.underflow", maker=maker, attempted=amount)

    async def _release_tokens(self, maker: str, token_id: str, amount: int) -> None:
        if amount <= 0:
            return
        new_val = await self.redis.decrby(self._token_key(maker, token_id), amount)
        if new_val < 0:
            await self.redis.set(self._token_key(maker, token_id), 0)
            log.warning(
                "reservation.tokens.underflow",
                maker=maker,
                token_id=token_id,
                attempted=amount,
            )

    async def _decrement_by_order(self, order_id: str, amount: int) -> None:
        """Уменьшаем учётный счётчик резерва конкретного ордера."""
        raw = await self.redis.get(self._by_order_key(order_id))
        if raw is None:
            return
        try:
            data = json.loads(raw)
        except Exception:
            return
        new_amount = max(0, int(data.get("amount", 0)) - amount)
        if new_amount == 0:
            await self.redis.delete(self._by_order_key(order_id))
        else:
            data["amount"] = new_amount
            await self.redis.set(self._by_order_key(order_id), json.dumps(data))

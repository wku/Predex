"""Orders endpoints. Включая smart-orders с preview.

Изменения:
- Virtual balance reservation: при placement учитываем суммарный резерв по
  всем открытым ордерам maker'а, отклоняем если real_balance - reserved < required.
- При cancel освобождаем резерв.
- Проверка деления на ноль в _derive_price.
- Минимальный запас expiration: ордер должен жить хотя бы 30 секунд.
"""
from __future__ import annotations

import structlog
from litestar import Controller, Response, delete, get, post
from litestar.di import Provide
from litestar.exceptions import HTTPException, NotFoundException
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_session
from app.db.redis_client import redis_dependency
from app.models.schemas import (
    PRICE_SCALE,
    CancelOrderRequest,
    ExecutionPlan,
    OrderRecord,
    OrderType,
    PlaceOrderRequest,
    Side,
    SmartOrderRequest,
)
from app.services.balance_reservation import BalanceReservation
from app.services.order_manager import OrderManager
from app.services.order_validator import OrderValidator
from app.services.smart_router import SmartRouter
from app.services.web3_client import get_web3_client
from app.utils.eip712 import hash_order, verify_order_signature

log = structlog.get_logger()

# Минимальное время жизни нового ордера, чтобы matching engine успел его
# хотя бы раз обработать без риска expiry в settlement.
MIN_EXPIRATION_BUFFER_SEC = 30


async def om_dep(redis: Redis, session: AsyncSession) -> OrderManager:
    return OrderManager(redis, session)


async def reservation_dep(redis: Redis) -> BalanceReservation:
    return BalanceReservation(redis)


def _derive_price(signed_order, market) -> int:
    """Из maker_amount/taker_amount вычислить price в micro-USDC.

    Защита от деления на ноль — возвращаем -1 чтобы вызвавший отдал 400.
    """
    if signed_order.side == Side.BUY:
        if signed_order.taker_amount == 0:
            return -1
        return (signed_order.maker_amount * PRICE_SCALE) // signed_order.taker_amount
    if signed_order.maker_amount == 0:
        return -1
    return (signed_order.taker_amount * PRICE_SCALE) // signed_order.maker_amount


def _expected_token_id(market, outcome: int) -> str:
    return market.yes_token_id if outcome == 0 else market.no_token_id


async def _validate_and_place(
    om: OrderManager,
    reservation: BalanceReservation,
    request: PlaceOrderRequest,
) -> OrderRecord:
    market = await om.get_market(request.market_id)
    if market is None:
        raise NotFoundException(f"Market {request.market_id} not found")
    if market.resolved:
        raise HTTPException(status_code=400, detail="Market resolved")

    so = request.signed_order

    # 1. Подпись
    if not verify_order_signature(so):
        try:
            from app.utils.eip712 import recover_signer
            order_hash_dbg = hash_order(so)
            try:
                recovered = recover_signer(so)
            except Exception as e:
                recovered = f"<recovery failed: {e}>"
            log.warning(
                "order.invalid_signature",
                maker=so.maker,
                recovered=recovered,
                order_hash=order_hash_dbg,
                salt=so.salt,
                token_id=so.token_id,
                side=int(so.side),
            )
        except Exception:
            pass
        raise HTTPException(status_code=400, detail="Invalid signature")

    # 2. tokenId совпадает с outcome
    expected = _expected_token_id(market, request.outcome)
    if so.token_id.lower() != expected.lower():
        raise HTTPException(status_code=400, detail="tokenId mismatch with outcome/market")

    # 3. Expiration с минимальным буфером
    import time
    now_sec = int(time.time())
    if so.expiration <= now_sec + MIN_EXPIRATION_BUFFER_SEC:
        raise HTTPException(
            status_code=400,
            detail=f"Expiration must be at least {MIN_EXPIRATION_BUFFER_SEC}s in the future",
        )

    # 4. Onchain nonce, cancellation
    web3 = get_web3_client()
    current_nonce = await web3.get_nonce_on_chain(so.maker)
    if so.nonce != current_nonce:
        raise HTTPException(status_code=400, detail=f"Stale nonce. Expected {current_nonce}")

    order_hash = hash_order(so)
    if await web3.is_cancelled(order_hash):
        raise HTTPException(status_code=400, detail="Order cancelled on-chain")

    # 5. Balance / allowance с учётом virtual reservation
    if so.side == Side.BUY:
        usdc_bal = await web3.get_usdc_balance(so.maker)
        usdc_alw = await web3.get_usdc_allowance(so.maker, web3.exchange.address)
        reserved = await reservation.get_reserved_usdc(so.maker)
        available = usdc_bal - reserved
        if usdc_bal < so.maker_amount:
            raise HTTPException(status_code=400, detail="Insufficient USDC balance")
        if usdc_alw < so.maker_amount:
            raise HTTPException(status_code=400, detail="USDC allowance too low")
        if available < so.maker_amount:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"USDC available {available} (balance {usdc_bal} - reserved {reserved}) "
                    f"< required {so.maker_amount}"
                ),
            )
    else:
        pos_bal = await web3.get_position_balance(so.maker, so.token_id)
        reserved = await reservation.get_reserved_tokens(so.maker, so.token_id)
        available = pos_bal - reserved
        if pos_bal < so.maker_amount:
            raise HTTPException(status_code=400, detail="Insufficient position balance")
        if available < so.maker_amount:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Position available {available} (balance {pos_bal} - reserved {reserved}) "
                    f"< required {so.maker_amount}"
                ),
            )

    # 6. Price
    price = _derive_price(so, market)
    if price < 0 or price > PRICE_SCALE:
        raise HTTPException(status_code=400, detail=f"Invalid price {price}")

    record = await om.create_order(
        signed=so,
        order_hash=order_hash,
        market_id=request.market_id,
        condition_id=market.condition_id,
        outcome=request.outcome,
        price=price,
    )

    # Резервируем после успешного create
    await reservation.reserve_for_order(
        signed_order_maker=so.maker,
        side=so.side,
        token_id=so.token_id,
        maker_amount=so.maker_amount,
        order_id=record.order_id,
    )

    log.info("order.placed", order_id=record.order_id, side=int(record.side), price=price)
    return record


class OrdersController(Controller):
    path = "/api/orders"
    dependencies = {
        "redis": Provide(redis_dependency),
        "session": Provide(get_session),
        "om": Provide(om_dep),
        "reservation": Provide(reservation_dep),
    }

    @post("/")
    async def place_order(
        self,
        data: PlaceOrderRequest,
        om: OrderManager,
        reservation: BalanceReservation,
    ) -> OrderRecord:
        return await _validate_and_place(om, reservation, data)

    @get("/{order_id:str}")
    async def get_order(self, order_id: str, om: OrderManager) -> OrderRecord:
        order = await om.get_order(order_id)
        if order is None:
            raise NotFoundException(f"Order {order_id} not found")
        return order

    @get("/maker/{address:str}")
    async def list_user_orders(self, address: str, om: OrderManager) -> list[OrderRecord]:
        return await om.get_user_orders(address)

    @delete("/{order_id:str}", status_code=200)
    async def cancel_order(
        self,
        order_id: str,
        data: CancelOrderRequest,
        om: OrderManager,
        reservation: BalanceReservation,
    ) -> Response:
        from app.utils.eip712_cancel import CancellationRequest, verify_cancellation
        import time

        if data.order_id != order_id:
            raise HTTPException(
                status_code=400,
                detail=f"order_id mismatch: URL={order_id}, body={data.order_id}",
            )

        req = CancellationRequest(
            order_id=data.order_id,
            maker=data.maker,
            timestamp=data.timestamp,
            signature=data.signature,
        )
        ok, reason = verify_cancellation(req, int(time.time()))
        if not ok:
            raise HTTPException(status_code=400, detail=reason or "Invalid cancellation")

        cancelled = await om.cancel_order(order_id, data.maker)
        if not cancelled:
            raise HTTPException(
                status_code=403,
                detail="Cannot cancel: order not found, not yours, or already closed",
            )

        # Освобождаем зарезервированные средства/токены
        await reservation.release_full(order_id)
        return Response(content={"cancelled": True, "order_id": order_id})


class SmartOrdersController(Controller):
    path = "/api/smart-orders"
    dependencies = {
        "redis": Provide(redis_dependency),
        "session": Provide(get_session),
        "om": Provide(om_dep),
        "reservation": Provide(reservation_dep),
    }

    @post("/preview")
    async def preview(self, data: SmartOrderRequest, om: OrderManager) -> ExecutionPlan:
        router = SmartRouter(om)
        return await router.plan_execution(
            market_id=data.market_id,
            outcome=data.outcome,
            side=data.side,
            order_type=data.order_type,
            size=data.size,
            limit_price=data.price,
            max_slippage_bps=data.max_slippage_bps,
        )

    @post("/")
    async def place_smart_order(
        self,
        data: SmartOrderRequest,
        om: OrderManager,
        reservation: BalanceReservation,
    ) -> OrderRecord:
        market = await om.get_market(data.market_id)
        if market is None:
            raise HTTPException(status_code=404, detail=f"Market {data.market_id} not found")

        derived_price = _derive_price(data.signed_order, market)
        if derived_price < 0:
            raise HTTPException(status_code=400, detail="Order has zero maker/taker amount")

        if data.price is not None and data.price != derived_price:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Price in request ({data.price}) doesn't match signed order ({derived_price})"
                ),
            )

        validator = OrderValidator(om)
        result = await validator.validate(
            order_type=data.order_type,
            market_id=data.market_id,
            outcome=data.outcome,
            side=data.side,
            size=data.size,
            limit_price=derived_price,
            signed_order=data.signed_order,
        )
        if not result.ok:
            raise HTTPException(status_code=400, detail=result.reason or "Order rejected")

        record = await _validate_and_place(
            om,
            reservation,
            PlaceOrderRequest(
                market_id=data.market_id,
                outcome=data.outcome,
                signed_order=data.signed_order,
            ),
        )

        if data.order_type == OrderType.IOC:
            await om.redis.set(
                f"ioc_marker:{record.order_id}",
                str(result.fillable_size),
                ex=60,
            )
            log.info("ioc.marked", order_id=record.order_id, fillable=result.fillable_size)

        log.info(
            "smart_order.placed",
            order_id=record.order_id,
            order_type=data.order_type.value,
            fillable=result.fillable_size,
        )
        return record

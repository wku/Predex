"""WebSocket endpoints.

Эндпойнты
    /ws/market/{market_id}/{outcome}  — публичный фид обновлений стакана и трейдов
    /ws/user/{address}                — приватный фид событий конкретного пользователя

Подключение
    const ws = new WebSocket("ws://localhost:8000/ws/market/mkt_xxx/0")
    ws.onmessage = (e) => console.log(JSON.parse(e.data))

Heartbeat
    Клиент должен слать "ping" каждые 30 секунд, иначе соединение закроется через 60s.
    Сервер отвечает "pong". См. ServiceHeartbeat для market makers — это отдельный механизм
    auto-cancel ордеров при потере соединения.

Формат сообщений
    {"type": "order.new"|"order.update"|"order.cancel"|"trade.new"|"orderbook.snapshot", "data": {...}}
"""
from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager

import structlog
from litestar import WebSocket, websocket
from litestar.exceptions import WebSocketDisconnect
from redis.asyncio import Redis

from app.db.redis_client import get_redis
from app.services.heartbeat_manager import HeartbeatManager

log = structlog.get_logger()


CLIENT_TIMEOUT_SEC = 60  # отключаемся если нет активности от клиента


@asynccontextmanager
async def _redis_subscribe(redis: Redis, channel: str):
    """Контекст-менеджер: подписаться на канал и автоматически отписаться."""
    pubsub = redis.pubsub()
    await pubsub.subscribe(channel)
    try:
        yield pubsub
    finally:
        try:
            await pubsub.unsubscribe(channel)
            await pubsub.aclose()
        except Exception:
            pass


async def _ws_relay(socket: WebSocket, pubsub, last_activity: dict) -> None:
    """Фоновая корутина: получает сообщения из pubsub и шлёт в WS."""
    while True:
        try:
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if msg is None:
                # Проверка таймаута клиента
                if time.time() - last_activity["t"] > CLIENT_TIMEOUT_SEC:
                    log.info("ws.timeout", channel=pubsub.channels)
                    await socket.close()
                    return
                continue
            data = msg["data"]
            if isinstance(data, bytes):
                data = data.decode()
            await socket.send_text(data)
        except asyncio.CancelledError:
            return
        except Exception as e:
            log.warning("ws.relay_error", error=str(e))
            return


async def _ws_recv(socket: WebSocket, last_activity: dict, heartbeat: HeartbeatManager | None = None,
                   address: str | None = None) -> None:
    """Получает сообщения от клиента (ping, heartbeat) и обновляет активность."""
    while True:
        try:
            text = await socket.receive_text()
            last_activity["t"] = time.time()
            stripped = text.strip().lower()
            if stripped == "ping":
                await socket.send_text("pong")
            elif stripped == "heartbeat" and heartbeat is not None and address is not None:
                # Market maker heartbeat — продлевает срок auto-cancel
                await heartbeat.beat(address)
                await socket.send_text("hb-ack")
        except WebSocketDisconnect:
            return
        except asyncio.CancelledError:
            return
        except Exception as e:
            log.warning("ws.recv_error", error=str(e))
            return


@websocket("/ws/market/{market_id:str}/{outcome:int}")
async def market_feed(socket: WebSocket, market_id: str, outcome: int) -> None:
    """Публичный фид стакана и трейдов для одного outcome."""
    await socket.accept()

    redis = get_redis()
    last_activity = {"t": time.time()}

    book_channel = f"pub:orderbook:{market_id}:{outcome}"
    trades_channel = f"pub:trades:{market_id}"

    pubsub = redis.pubsub()
    await pubsub.subscribe(book_channel, trades_channel)

    relay_task = asyncio.create_task(_ws_relay(socket, pubsub, last_activity))
    recv_task = asyncio.create_task(_ws_recv(socket, last_activity))

    try:
        done, pending = await asyncio.wait(
            [relay_task, recv_task],
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in pending:
            t.cancel()
    finally:
        try:
            await pubsub.unsubscribe(book_channel, trades_channel)
            await pubsub.aclose()
        except Exception:
            pass


@websocket("/ws/user/{address:str}")
async def user_feed(socket: WebSocket, address: str) -> None:
    """Приватный фид событий для конкретного пользователя.

    Включает поддержку heartbeat для market makers — клиент должен слать
    'heartbeat' каждые N секунд (см. HeartbeatManager.timeout_sec), иначе все его
    активные ордера будут отменены.
    """
    await socket.accept()
    addr_lower = address.lower()

    redis = get_redis()
    last_activity = {"t": time.time()}

    heartbeat = HeartbeatManager(redis)
    await heartbeat.register(addr_lower)

    channel = f"pub:user:{addr_lower}"
    pubsub = redis.pubsub()
    await pubsub.subscribe(channel)

    relay_task = asyncio.create_task(_ws_relay(socket, pubsub, last_activity))
    recv_task = asyncio.create_task(_ws_recv(socket, last_activity, heartbeat, addr_lower))

    try:
        done, pending = await asyncio.wait(
            [relay_task, recv_task],
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in pending:
            t.cancel()
    finally:
        try:
            await pubsub.unsubscribe(channel)
            await pubsub.aclose()
        except Exception:
            pass
        await heartbeat.unregister(addr_lower)

"""EIP-712 для cancellation request.

Используется чтобы предотвратить подделку cancel-запросов: maker подписывает
структуру OrderCancel со своего ключа, бэкенд проверяет подпись прежде чем
снимать ордер с книги.

Это off-chain механизм — мы только удаляем ордер из orderbook бэкенда. On-chain
cancel идёт через `CTFExchange.cancelOrder` отдельной транзакцией (вызывается
маker'ом самостоятельно если хочет инвалидировать ордер на блокчейне).

Domain тот же что у Order — пользователь использует один EIP-712 setup для обоих.
"""
from __future__ import annotations

import msgspec
from eth_account import Account
from eth_account.messages import _hash_eip191_message, encode_typed_data
from eth_utils import to_checksum_address

from app.core.config import get_settings


_CANCEL_TYPES = {
    "EIP712Domain": [
        {"name": "name", "type": "string"},
        {"name": "version", "type": "string"},
        {"name": "chainId", "type": "uint256"},
        {"name": "verifyingContract", "type": "address"},
    ],
    "OrderCancel": [
        {"name": "orderId", "type": "string"},
        {"name": "maker", "type": "address"},
        {"name": "timestamp", "type": "uint256"},
    ],
}


# Максимальный возраст cancellation request — 5 минут
MAX_CANCEL_AGE_SEC = 300


class CancellationRequest(msgspec.Struct, frozen=True, kw_only=True):
    order_id: str
    maker: str
    timestamp: int             # unix seconds
    signature: str             # 0x + 130 hex


def _domain() -> dict:
    s = get_settings()
    return {
        "name": "CTFExchange",
        "version": "1",
        "chainId": s.chain_id,
        "verifyingContract": to_checksum_address(s.exchange_address),
    }


def _message(req: CancellationRequest) -> dict:
    return {
        "orderId": req.order_id,
        "maker": to_checksum_address(req.maker),
        "timestamp": req.timestamp,
    }


def verify_cancellation(req: CancellationRequest, current_ts: int) -> tuple[bool, str | None]:
    """Проверяет подпись и не истёк ли запрос.

    Возвращает (ok, reason). reason заполнен при отказе.
    """
    if abs(current_ts - req.timestamp) > MAX_CANCEL_AGE_SEC:
        return False, f"Cancellation request expired (age > {MAX_CANCEL_AGE_SEC}s)"

    try:
        full_message = {
            "types": _CANCEL_TYPES,
            "primaryType": "OrderCancel",
            "domain": _domain(),
            "message": _message(req),
        }
        msg = encode_typed_data(full_message=full_message)
        recovered = Account.recover_message(msg, signature=req.signature)
    except Exception as e:
        return False, f"Signature recovery failed: {e}"

    if to_checksum_address(recovered).lower() != to_checksum_address(req.maker).lower():
        return False, "Signature does not match maker"

    return True, None


def cancel_digest(req: CancellationRequest) -> str:
    """Возвращает финальный EIP-712 digest для отладки/логов."""
    full_message = {
        "types": _CANCEL_TYPES,
        "primaryType": "OrderCancel",
        "domain": _domain(),
        "message": _message(req),
    }
    msg = encode_typed_data(full_message=full_message)
    return "0x" + _hash_eip191_message(msg).hex()

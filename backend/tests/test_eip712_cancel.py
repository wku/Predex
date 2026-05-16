"""Тесты EIP-712 cancellation."""
from __future__ import annotations

import os
import time

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test")
os.environ.setdefault("REDIS_URL", "redis://localhost")
os.environ.setdefault("WEB3_RPC_URL", "http://localhost")
os.environ.setdefault("CHAIN_ID", "31337")
os.environ.setdefault("CTF_ADDRESS", "0x0000000000000000000000000000000000000001")
os.environ.setdefault("EXCHANGE_ADDRESS", "0x5FbDB2315678afecb367f032d93F642f64180aa3")
os.environ.setdefault("USDC_ADDRESS", "0x0000000000000000000000000000000000000003")
os.environ.setdefault(
    "OPERATOR_PRIVATE_KEY",
    "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80",
)
os.environ.setdefault(
    "ADMIN_PRIVATE_KEY",
    "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d",
)

from eth_account import Account  # noqa: E402
from eth_account.messages import encode_typed_data  # noqa: E402

from app.utils.eip712_cancel import (  # noqa: E402
    CancellationRequest,
    MAX_CANCEL_AGE_SEC,
    verify_cancellation,
)


_TYPES = {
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


def _sign_cancel(pk: str, order_id: str, maker: str, timestamp: int) -> str:
    acct = Account.from_key(pk)
    full_message = {
        "types": _TYPES,
        "primaryType": "OrderCancel",
        "domain": {
            "name": "CTFExchange",
            "version": "1",
            "chainId": 31337,
            "verifyingContract": os.environ["EXCHANGE_ADDRESS"],
        },
        "message": {
            "orderId": order_id,
            "maker": maker,
            "timestamp": timestamp,
        },
    }
    encoded = encode_typed_data(full_message=full_message)
    signed = acct.sign_message(encoded)
    return "0x" + signed.signature.hex()


def test_valid_cancellation_accepted() -> None:
    pk = "0x" + "11" * 32
    acct = Account.from_key(pk)
    ts = int(time.time())
    sig = _sign_cancel(pk, "ord_test_1", acct.address, ts)

    req = CancellationRequest(
        order_id="ord_test_1",
        maker=acct.address,
        timestamp=ts,
        signature=sig,
    )
    ok, reason = verify_cancellation(req, ts)
    assert ok, f"Should be valid: {reason}"


def test_wrong_signer_rejected() -> None:
    pk = "0x" + "11" * 32
    other_pk = "0x" + "22" * 32
    real_acct = Account.from_key(pk)
    ts = int(time.time())
    # Подписываем не тем ключом
    sig = _sign_cancel(other_pk, "ord_test_1", real_acct.address, ts)

    req = CancellationRequest(
        order_id="ord_test_1",
        maker=real_acct.address,
        timestamp=ts,
        signature=sig,
    )
    ok, reason = verify_cancellation(req, ts)
    assert not ok
    assert "does not match" in (reason or "")


def test_expired_request_rejected() -> None:
    pk = "0x" + "11" * 32
    acct = Account.from_key(pk)
    old_ts = int(time.time()) - MAX_CANCEL_AGE_SEC - 10
    sig = _sign_cancel(pk, "ord_test_1", acct.address, old_ts)

    req = CancellationRequest(
        order_id="ord_test_1",
        maker=acct.address,
        timestamp=old_ts,
        signature=sig,
    )
    ok, reason = verify_cancellation(req, int(time.time()))
    assert not ok
    assert "expired" in (reason or "")


def test_future_request_rejected() -> None:
    """Слишком будущий timestamp тоже отклоняется (replay protection)."""
    pk = "0x" + "11" * 32
    acct = Account.from_key(pk)
    future_ts = int(time.time()) + MAX_CANCEL_AGE_SEC + 10
    sig = _sign_cancel(pk, "ord_test_1", acct.address, future_ts)

    req = CancellationRequest(
        order_id="ord_test_1",
        maker=acct.address,
        timestamp=future_ts,
        signature=sig,
    )
    ok, reason = verify_cancellation(req, int(time.time()))
    assert not ok


def test_modified_order_id_rejected() -> None:
    """Если кто-то меняет order_id в подписанном request — должна провалиться проверка."""
    pk = "0x" + "11" * 32
    acct = Account.from_key(pk)
    ts = int(time.time())
    sig = _sign_cancel(pk, "ord_real", acct.address, ts)

    req = CancellationRequest(
        order_id="ord_fake",  # подменили
        maker=acct.address,
        timestamp=ts,
        signature=sig,
    )
    ok, reason = verify_cancellation(req, ts)
    assert not ok

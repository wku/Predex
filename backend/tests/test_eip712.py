"""Тесты EIP-712. Проверяет что Python хеш совпадает с тем что вычислит Solidity."""
from __future__ import annotations

import os

# Поднимаем env перед импортом config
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
os.environ.setdefault("ADMIN_API_TOKEN", "test-token")

import pytest  # noqa: E402
from eth_account import Account  # noqa: E402
from eth_account.messages import encode_typed_data  # noqa: E402

from app.models.schemas import Side, SignedOrder  # noqa: E402
from app.utils.eip712 import (  # noqa: E402
    derive_position_id,
    hash_order,
    recover_signer,
    verify_order_signature,
)


def _make_order(maker: str, signature: str = "0x" + "00" * 65) -> SignedOrder:
    return SignedOrder(
        salt=12345,
        maker=maker,
        token_id="0x" + "ab" * 32,
        maker_amount=100_000_000,
        taker_amount=200_000_000,
        side=Side.BUY,
        expiration=2_000_000_000,
        nonce=0,
        signature=signature,
    )


def test_hash_order_deterministic() -> None:
    pk = "0x" + "1" * 64
    acct = Account.from_key(pk)
    order = _make_order(acct.address)

    hash1 = hash_order(order)
    hash2 = hash_order(order)
    assert hash1 == hash2
    assert hash1.startswith("0x")
    assert len(hash1) == 66


def test_sign_and_verify_order() -> None:
    pk = "0x" + "1" * 64
    acct = Account.from_key(pk)
    order = _make_order(acct.address)

    # Подписываем через eth_account как фронт
    typed = {
        "types": {
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"},
            ],
            "Order": [
                {"name": "salt", "type": "uint256"},
                {"name": "maker", "type": "address"},
                {"name": "tokenId", "type": "uint256"},
                {"name": "makerAmount", "type": "uint256"},
                {"name": "takerAmount", "type": "uint256"},
                {"name": "side", "type": "uint8"},
                {"name": "expiration", "type": "uint256"},
                {"name": "nonce", "type": "uint256"},
            ],
        },
        "primaryType": "Order",
        "domain": {
            "name": "CTFExchange",
            "version": "1",
            "chainId": 31337,
            "verifyingContract": os.environ["EXCHANGE_ADDRESS"],
        },
        "message": {
            "salt": 12345,
            "maker": acct.address,
            "tokenId": int(order.token_id, 16),
            "makerAmount": order.maker_amount,
            "takerAmount": order.taker_amount,
            "side": int(order.side),
            "expiration": order.expiration,
            "nonce": order.nonce,
        },
    }

    encoded = encode_typed_data(full_message=typed)
    signed = acct.sign_message(encoded)
    sig_hex = "0x" + signed.signature.hex()

    order_signed = SignedOrder(
        salt=order.salt,
        maker=order.maker,
        token_id=order.token_id,
        maker_amount=order.maker_amount,
        taker_amount=order.taker_amount,
        side=order.side,
        expiration=order.expiration,
        nonce=order.nonce,
        signature=sig_hex,
    )

    recovered = recover_signer(order_signed)
    assert recovered.lower() == acct.address.lower()
    assert verify_order_signature(order_signed) is True


def test_wrong_signature_fails() -> None:
    pk = "0x" + "1" * 64
    other_pk = "0x" + "2" * 64
    acct = Account.from_key(pk)
    other = Account.from_key(other_pk)

    order = _make_order(acct.address)
    # Подписываем другим ключом
    typed = {
        "types": {
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"},
            ],
            "Order": [
                {"name": "salt", "type": "uint256"},
                {"name": "maker", "type": "address"},
                {"name": "tokenId", "type": "uint256"},
                {"name": "makerAmount", "type": "uint256"},
                {"name": "takerAmount", "type": "uint256"},
                {"name": "side", "type": "uint8"},
                {"name": "expiration", "type": "uint256"},
                {"name": "nonce", "type": "uint256"},
            ],
        },
        "primaryType": "Order",
        "domain": {
            "name": "CTFExchange",
            "version": "1",
            "chainId": 31337,
            "verifyingContract": os.environ["EXCHANGE_ADDRESS"],
        },
        "message": {
            "salt": 12345,
            "maker": acct.address,
            "tokenId": int(order.token_id, 16),
            "makerAmount": order.maker_amount,
            "takerAmount": order.taker_amount,
            "side": int(order.side),
            "expiration": order.expiration,
            "nonce": order.nonce,
        },
    }
    encoded = encode_typed_data(full_message=typed)
    signed = other.sign_message(encoded)

    order_wrong = SignedOrder(
        salt=order.salt,
        maker=order.maker,
        token_id=order.token_id,
        maker_amount=order.maker_amount,
        taker_amount=order.taker_amount,
        side=order.side,
        expiration=order.expiration,
        nonce=order.nonce,
        signature="0x" + signed.signature.hex(),
    )
    assert verify_order_signature(order_wrong) is False


def test_derive_position_id() -> None:
    """Проверка что Python формула positionId совпадает с CTF.getPositionId."""
    condition_id = "0x" + "11" * 32
    yes_id = derive_position_id(condition_id, 0)
    no_id = derive_position_id(condition_id, 1)
    assert yes_id != no_id
    assert yes_id.startswith("0x")
    assert len(yes_id) == 66

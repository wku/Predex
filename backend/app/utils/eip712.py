"""EIP-712 хеширование и верификация Order структуры.

ВАЖНО: должно ТОЧНО соответствовать ORDER_TYPEHASH и hashOrder() в CTFExchange.sol.

Финальный digest = keccak256(0x1901 || domainSeparator || hashStruct(Order)).
eth_account.encode_typed_data возвращает SignableMessage где
    header = domain separator
    body = hashStruct (без 0x1901 префикса)
Для финального digest используем _hash_eip191_message.
"""
from __future__ import annotations

from eth_abi import encode as abi_encode
from eth_account import Account
from eth_account.messages import _hash_eip191_message, encode_typed_data
from eth_utils import keccak, to_checksum_address

from app.core.config import get_settings
from app.models.schemas import SignedOrder


_DOMAIN_NAME = "CTFExchange"
_DOMAIN_VERSION = "1"


_TYPED_DATA_TYPES = {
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
}


def _domain() -> dict:
    s = get_settings()
    return {
        "name": _DOMAIN_NAME,
        "version": _DOMAIN_VERSION,
        "chainId": s.chain_id,
        "verifyingContract": to_checksum_address(s.exchange_address),
    }


def _token_id_to_int(token_id: str | int) -> int:
    if isinstance(token_id, int):
        return token_id
    return int(token_id, 16) if token_id.startswith("0x") else int(token_id)


def _order_message(order: SignedOrder) -> dict:
    return {
        "salt": order.salt,
        "maker": to_checksum_address(order.maker),
        "tokenId": _token_id_to_int(order.token_id),
        "makerAmount": order.maker_amount,
        "takerAmount": order.taker_amount,
        "side": int(order.side),
        "expiration": order.expiration,
        "nonce": order.nonce,
    }


def _signable(order: SignedOrder):
    """Возвращает (SignableMessage, финальный 32-byte digest)."""
    full_message = {
        "types": _TYPED_DATA_TYPES,
        "primaryType": "Order",
        "domain": _domain(),
        "message": _order_message(order),
    }
    msg = encode_typed_data(full_message=full_message)
    digest = _hash_eip191_message(msg)
    return msg, digest


def hash_order(order: SignedOrder) -> str:
    """Финальный EIP-712 digest, совпадает с CTFExchange.hashOrder() в Solidity."""
    _, digest = _signable(order)
    return "0x" + digest.hex()


def recover_signer(order: SignedOrder) -> str:
    msg, _ = _signable(order)
    return to_checksum_address(Account.recover_message(msg, signature=order.signature))


def verify_order_signature(order: SignedOrder) -> bool:
    try:
        recovered = recover_signer(order)
        return recovered.lower() == to_checksum_address(order.maker).lower()
    except Exception:
        return False


def derive_position_id(condition_id: str, outcome_index: int) -> str:
    """keccak256(abi.encode(conditionId, outcomeIndex)) — совпадает с CTF.getPositionId."""
    cond_bytes = bytes.fromhex(
        condition_id[2:] if condition_id.startswith("0x") else condition_id
    )
    encoded = abi_encode(["bytes32", "uint8"], [cond_bytes, outcome_index])
    return "0x" + keccak(encoded).hex()

"""Базовый клиент для CTF CLOB API.

Содержит:
- HTTP-клиент для REST endpoints
- EIP-712 подпись ордеров
- web3 чтения (баланс, nonce, position balance)

Используется обоими примерами bot'ов.
"""
from __future__ import annotations

import os
import secrets
import time
from dataclasses import dataclass
from enum import IntEnum

import httpx
import structlog
from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils import to_checksum_address
from web3 import Web3

log = structlog.get_logger()


class Side(IntEnum):
    BUY = 0
    SELL = 1


PRICE_SCALE = 1_000_000


# Должно совпадать с CTFExchange.sol
_ORDER_TYPES = {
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


@dataclass
class Config:
    api_base_url: str
    web3_rpc_url: str
    chain_id: int
    exchange_address: str
    ctf_address: str
    usdc_address: str
    maker_private_key: str
    market_id: str
    spread_bps: int = 200
    order_size: int = 10_000_000
    num_levels: int = 3
    level_step_bps: int = 50
    refresh_interval_sec: int = 10
    order_expiration_sec: int = 300
    target_yes_position: int = 0
    max_inventory: int = 50_000_000

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            api_base_url=os.environ.get("API_BASE_URL", "http://localhost:8000"),
            web3_rpc_url=os.environ["WEB3_RPC_URL"],
            chain_id=int(os.environ["CHAIN_ID"]),
            exchange_address=os.environ["EXCHANGE_ADDRESS"],
            ctf_address=os.environ["CTF_ADDRESS"],
            usdc_address=os.environ["USDC_ADDRESS"],
            maker_private_key=os.environ["MAKER_PRIVATE_KEY"],
            market_id=os.environ["MARKET_ID"],
            spread_bps=int(os.environ.get("SPREAD_BPS", "200")),
            order_size=int(os.environ.get("ORDER_SIZE", "10000000")),
            num_levels=int(os.environ.get("NUM_LEVELS", "3")),
            level_step_bps=int(os.environ.get("LEVEL_STEP_BPS", "50")),
            refresh_interval_sec=int(os.environ.get("REFRESH_INTERVAL_SEC", "10")),
            order_expiration_sec=int(os.environ.get("ORDER_EXPIRATION_SEC", "300")),
            target_yes_position=int(os.environ.get("TARGET_YES_POSITION", "0")),
            max_inventory=int(os.environ.get("MAX_INVENTORY", "50000000")),
        )


class CLOBClient:
    """REST клиент для CTF CLOB API."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.http = httpx.AsyncClient(base_url=config.api_base_url, timeout=15.0)
        self.account = Account.from_key(config.maker_private_key)
        self.w3 = Web3(Web3.HTTPProvider(config.web3_rpc_url))
        self.address = self.account.address

        # Минимальные ABI для чтений
        self._exchange = self.w3.eth.contract(
            address=to_checksum_address(config.exchange_address),
            abi=[
                {
                    "type": "function",
                    "name": "nonces",
                    "inputs": [{"name": "", "type": "address"}],
                    "outputs": [{"name": "", "type": "uint256"}],
                    "stateMutability": "view",
                },
            ],
        )
        self._usdc = self.w3.eth.contract(
            address=to_checksum_address(config.usdc_address),
            abi=[
                {
                    "type": "function",
                    "name": "balanceOf",
                    "inputs": [{"name": "", "type": "address"}],
                    "outputs": [{"name": "", "type": "uint256"}],
                    "stateMutability": "view",
                },
                {
                    "type": "function",
                    "name": "allowance",
                    "inputs": [
                        {"name": "", "type": "address"},
                        {"name": "", "type": "address"},
                    ],
                    "outputs": [{"name": "", "type": "uint256"}],
                    "stateMutability": "view",
                },
            ],
        )
        self._ctf = self.w3.eth.contract(
            address=to_checksum_address(config.ctf_address),
            abi=[
                {
                    "type": "function",
                    "name": "balanceOf",
                    "inputs": [
                        {"name": "", "type": "address"},
                        {"name": "", "type": "bytes32"},
                    ],
                    "outputs": [{"name": "", "type": "uint256"}],
                    "stateMutability": "view",
                },
            ],
        )

    async def close(self) -> None:
        await self.http.aclose()

    # ============================================================
    # On-chain reads
    # ============================================================

    def get_nonce(self) -> int:
        return self._exchange.functions.nonces(self.address).call()

    def get_chain_time(self) -> int:
        """Возвращает block.timestamp последнего блока. Это правильный clock
        для подписи ордеров — `block.timestamp > order.expiration` именно
        этот timestamp использует контракт CTFExchange при проверке. На
        локалке после evm_increaseTime block.timestamp может уходить далеко
        от time.time() и подписи с реальным временем revert'ят OrderExpired."""
        block = self.w3.eth.get_block("latest")
        return int(block["timestamp"])

    def get_usdc_balance(self) -> int:
        return self._usdc.functions.balanceOf(self.address).call()

    def get_usdc_allowance(self) -> int:
        return self._usdc.functions.allowance(
            self.address, to_checksum_address(self.config.exchange_address)
        ).call()

    def get_position_balance(self, position_id: str) -> int:
        return self._ctf.functions.balanceOf(self.address, position_id).call()

    # ============================================================
    # REST API
    # ============================================================

    async def get_market(self, market_id: str) -> dict:
        r = await self.http.get(f"/api/markets/{market_id}")
        r.raise_for_status()
        return r.json()

    async def get_orderbook(self, market_id: str, outcome: int) -> dict:
        r = await self.http.get(f"/api/orderbook/{market_id}/{outcome}")
        r.raise_for_status()
        return r.json()

    async def get_my_orders(self) -> list[dict]:
        r = await self.http.get(f"/api/orders/maker/{self.address}")
        r.raise_for_status()
        return r.json()

    async def place_order(self, market_id: str, outcome: int, signed_order: dict) -> dict:
        r = await self.http.post(
            "/api/orders",
            json={
                "market_id": market_id,
                "outcome": outcome,
                "signed_order": signed_order,
            },
        )
        if r.status_code != 201 and r.status_code != 200:
            log.warning("place_order.failed", status=r.status_code, body=r.text)
            r.raise_for_status()
        return r.json()

    async def cancel_order(self, order_id: str) -> bool:
        import time

        cancel_ts = int(time.time())
        # EIP-712 OrderCancel, синхронно с backend/app/utils/eip712_cancel.py
        cancel_types = {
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
        full_message = {
            "types": cancel_types,
            "primaryType": "OrderCancel",
            "domain": {
                "name": "CTFExchange",
                "version": "1",
                "chainId": self.config.chain_id,
                "verifyingContract": to_checksum_address(self.config.exchange_address),
            },
            "message": {
                "orderId": order_id,
                "maker": self.address,
                "timestamp": cancel_ts,
            },
        }
        signable = encode_typed_data(full_message=full_message)
        sig = self.account.sign_message(signable)

        r = await self.http.request(
            "DELETE",
            f"/api/orders/{order_id}",
            json={
                "order_id": order_id,
                "maker": self.address,
                "timestamp": cancel_ts,
                "signature": "0x" + sig.signature.hex() if not sig.signature.hex().startswith("0x") else sig.signature.hex(),
            },
        )
        return r.status_code == 200

    async def get_portfolio(self) -> dict:
        r = await self.http.get(f"/api/portfolio/{self.address}")
        r.raise_for_status()
        return r.json()

    # ============================================================
    # Order signing
    # ============================================================

    def sign_order(
        self,
        *,
        token_id: str,
        maker_amount: int,
        taker_amount: int,
        side: Side,
        expiration: int,
        nonce: int,
        salt: int | None = None,
    ) -> dict:
        if salt is None:
            # 7 байт = 56 бит, гарантированно помещается в signed int64 (BIGINT в БД)
            # 8 байт (uint64) дают 50% rate переполнения при INSERT в orders.salt
            salt = int.from_bytes(secrets.token_bytes(7), "big")

        token_id_int = int(token_id, 16) if token_id.startswith("0x") else int(token_id)

        full_message = {
            "types": _ORDER_TYPES,
            "primaryType": "Order",
            "domain": {
                "name": "CTFExchange",
                "version": "1",
                "chainId": self.config.chain_id,
                "verifyingContract": to_checksum_address(self.config.exchange_address),
            },
            "message": {
                "salt": salt,
                "maker": self.address,
                "tokenId": token_id_int,
                "makerAmount": maker_amount,
                "takerAmount": taker_amount,
                "side": int(side),
                "expiration": expiration,
                "nonce": nonce,
            },
        }
        encoded = encode_typed_data(full_message=full_message)
        signed = self.account.sign_message(encoded)

        return {
            "salt": salt,
            "maker": self.address,
            "token_id": token_id,
            "maker_amount": maker_amount,
            "taker_amount": taker_amount,
            "side": int(side),
            "expiration": expiration,
            "nonce": nonce,
            "signature": "0x" + signed.signature.hex(),
        }


def quote_to_amounts(side: Side, price: int, size: int) -> tuple[int, int]:
    """Из (side, price, size_tokens) вычислить (maker_amount, taker_amount).

    BUY:  maker_amount = USDC = size * price / SCALE, taker_amount = size (tokens)
    SELL: maker_amount = size (tokens), taker_amount = USDC = size * price / SCALE
    """
    usdc_amount = (size * price) // PRICE_SCALE
    if side == Side.BUY:
        return usdc_amount, size
    return size, usdc_amount


def now_ts() -> int:
    return int(time.time())

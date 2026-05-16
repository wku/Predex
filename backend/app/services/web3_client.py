"""Web3 async client. Все взаимодействия с CTFExchange и ConditionalTokens.

Особенности:
- Nonce manager на operator account: внутренний счётчик + asyncio.Lock, чтобы
  параллельные settlement-tx не получали одинаковый pending nonce от RPC.
- EIP-1559: используем maxFeePerGas/maxPriorityFeePerGas вместо legacy gasPrice.
  Фоллбэк на legacy если сеть не поддерживает baseFee.
- Constructor берёт ConditionalTokens.applyExchange/proposeExchange в учёт:
  при старте проверяет что текущий ctf.exchange() совпадает с известным backend-у
  адресом биржи.
"""
from __future__ import annotations

import asyncio
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

import structlog
from eth_account import Account
from eth_account.signers.local import LocalAccount
from eth_utils import to_checksum_address
from web3 import AsyncWeb3, AsyncHTTPProvider

from app.core.config import get_settings
from app.models.schemas import OrderRecord

log = structlog.get_logger()

ABI_DIR = Path(__file__).parent / "abi"


@lru_cache(maxsize=8)
def _load_abi(name: str) -> list[dict[str, Any]]:
    path = ABI_DIR / f"{name}.json"
    if not path.exists():
        raise FileNotFoundError(
            f"ABI {name} not found at {path}. Запустите: cd ../contracts && npx hardhat export-abi"
        )
    with path.open() as f:
        data = json.load(f)
    return data if isinstance(data, list) else data.get("abi", [])


class _NonceManager:
    """Внутренний нонс-менеджер на адрес. Защищает от race condition при
    параллельной отправке нескольких tx с одного аккаунта.

    Логика: при первом запросе синхронизируется с RPC (pending), далее
    инкрементируется локально. При ошибке отправки (nonce too low/high)
    делает resync.
    """

    def __init__(self, w3: AsyncWeb3, address: str) -> None:
        self.w3 = w3
        self.address = to_checksum_address(address)
        self._lock = asyncio.Lock()
        self._next_nonce: int | None = None

    async def reserve(self) -> int:
        """Возвращает следующий nonce и сразу его инкрементирует."""
        async with self._lock:
            if self._next_nonce is None:
                self._next_nonce = await self.w3.eth.get_transaction_count(self.address, "pending")
            n = self._next_nonce
            self._next_nonce += 1
            return n

    async def resync(self) -> int:
        """Принудительная синхронизация с RPC. Используется при nonce errors."""
        async with self._lock:
            self._next_nonce = await self.w3.eth.get_transaction_count(self.address, "pending")
            log.warning("nonce_manager.resync", address=self.address, nonce=self._next_nonce)
            return self._next_nonce

    async def rollback(self, nonce: int) -> None:
        """Откатить если tx не была отправлена (например ошибка estimate_gas).
        Принимаем nonce обратно только если он был последним выданным.
        """
        async with self._lock:
            if self._next_nonce is not None and self._next_nonce == nonce + 1:
                self._next_nonce = nonce


class Web3Client:
    """Singleton-обёртка над AsyncWeb3."""

    def __init__(self) -> None:
        s = get_settings()
        self.settings = s
        self.w3 = AsyncWeb3(AsyncHTTPProvider(s.web3_rpc_url))
        self.chain_id = s.chain_id

        self.operator: LocalAccount = Account.from_key(s.operator_private_key)
        self.admin: LocalAccount = Account.from_key(s.admin_private_key)

        self.exchange = self.w3.eth.contract(
            address=to_checksum_address(s.exchange_address),
            abi=_load_abi("CTFExchange"),
        )
        self.ctf = self.w3.eth.contract(
            address=to_checksum_address(s.ctf_address),
            abi=_load_abi("ConditionalTokens"),
        )
        self.usdc = self.w3.eth.contract(
            address=to_checksum_address(s.usdc_address),
            abi=_load_abi("MockUSDC"),
        )

        self._nonce_managers: dict[str, _NonceManager] = {
            self.operator.address: _NonceManager(self.w3, self.operator.address),
            self.admin.address: _NonceManager(self.w3, self.admin.address),
        }

    async def verify_exchange_link(self) -> None:
        """Проверка инвариантов на старте: ctf.exchange() должен совпадать с известным
        backend-у адресом биржи. Если admin не вызвал applyExchange — settlement
        для SELL не будет работать (CTF.safeTransferFrom провалится).
        """
        try:
            onchain_exchange = await self.ctf.functions.exchange().call()
            if to_checksum_address(onchain_exchange).lower() != self.exchange.address.lower():
                log.error(
                    "exchange_link.mismatch",
                    expected=self.exchange.address,
                    onchain=onchain_exchange,
                    hint="run ConditionalTokens.proposeExchange + applyExchange",
                )
        except Exception as e:
            log.warning("exchange_link.check_failed", error=str(e))

    # ============================================================
    # Read methods
    # ============================================================

    async def get_block_number(self) -> int:
        return await self.w3.eth.block_number

    async def get_nonce_on_chain(self, address: str) -> int:
        """Bulk-cancel nonce из CTFExchange (НЕ EVM nonce аккаунта)."""
        return await self.exchange.functions.nonces(to_checksum_address(address)).call()

    async def get_filled_amount(self, order_hash: str) -> int:
        return await self.exchange.functions.filledAmount(order_hash).call()

    async def is_cancelled(self, order_hash: str) -> bool:
        return await self.exchange.functions.cancelled(order_hash).call()

    async def get_position_balance(self, owner: str, position_id: str) -> int:
        return await self.ctf.functions.balanceOf(to_checksum_address(owner), position_id).call()

    async def get_usdc_balance(self, owner: str) -> int:
        return await self.usdc.functions.balanceOf(to_checksum_address(owner)).call()

    async def get_usdc_allowance(self, owner: str, spender: str) -> int:
        return await self.usdc.functions.allowance(
            to_checksum_address(owner), to_checksum_address(spender)
        ).call()

    async def is_condition_resolved(self, condition_id: str) -> bool:
        cond = await self.ctf.functions.conditions(condition_id).call()
        return bool(cond[2])

    # ============================================================
    # Tx sending
    # ============================================================

    async def _gas_fees(self) -> dict[str, int]:
        """Возвращает {maxFeePerGas, maxPriorityFeePerGas} (EIP-1559) или {gasPrice} (legacy).

        Стратегия: пробуем взять baseFee из последнего блока. Если он есть — EIP-1559,
        priority = max(eth_maxPriorityFeePerGas, 1 gwei), maxFee = baseFee*2 + priority.
        Иначе legacy gasPrice.
        """
        try:
            latest = await self.w3.eth.get_block("latest")
            base_fee = latest.get("baseFeePerGas")
        except Exception:
            base_fee = None

        if base_fee is None:
            gas_price = await self.w3.eth.gas_price
            return {"gasPrice": int(gas_price)}

        try:
            priority = await self.w3.eth.max_priority_fee
        except Exception:
            priority = 10**9  # 1 gwei

        priority = max(int(priority), 10**9)
        max_fee = int(base_fee) * 2 + priority
        return {"maxFeePerGas": max_fee, "maxPriorityFeePerGas": priority}

    async def _send_tx(self, fn_call, sender: LocalAccount, gas_multiplier: float = 1.2) -> str:
        nm = self._nonce_managers[sender.address]

        # До двух попыток: первая может упасть на nonce mismatch если кэш отстал
        # от on-chain (типично при наличии внешних транзакций — скрипты fund-users,
        # deploy, ручные tx через hardhat console). Вторая попытка идёт уже
        # с свежесинхронизированным nonce.
        for attempt in range(2):
            nonce = await nm.reserve()
            try:
                gas_fees = await self._gas_fees()
                tx: dict[str, Any] = {
                    "from": sender.address,
                    "nonce": nonce,
                    "chainId": self.chain_id,
                    **gas_fees,
                }
                built = await fn_call.build_transaction(tx)
                try:
                    gas_estimate = await self.w3.eth.estimate_gas(built)
                    built["gas"] = int(gas_estimate * gas_multiplier)
                except Exception as e:
                    log.warning("gas_estimate.failed", error=str(e))
                    built["gas"] = 1_500_000

                signed = sender.sign_transaction(built)
                tx_hash = await self.w3.eth.send_raw_transaction(signed.raw_transaction)
                return tx_hash.hex()
            except Exception as e:
                msg = str(e).lower()
                is_nonce_err = "nonce" in msg and ("low" in msg or "high" in msg or "known" in msg)
                if is_nonce_err:
                    await nm.resync()
                    if attempt == 0:
                        log.warning("send_tx.nonce_retry", address=sender.address, error=str(e))
                        continue
                else:
                    await nm.rollback(nonce)
                raise
        # сюда не доходим: либо return, либо raise
        raise RuntimeError("unreachable")

    async def wait_for_receipt(self, tx_hash: str, timeout: int = 120) -> dict:
        receipt = await self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=timeout)
        return dict(receipt)

    # ============================================================
    # Admin: prepareCondition, reportPayout
    # ============================================================

    async def prepare_condition(self, oracle: str, question_id: str) -> str:
        fn = self.ctf.functions.prepareCondition(to_checksum_address(oracle), question_id)
        return await self._send_tx(fn, self.admin)

    async def report_payout(self, condition_id: str, payouts: tuple[int, int]) -> str:
        fn = self.ctf.functions.reportPayout(condition_id, list(payouts))
        return await self._send_tx(fn, self.admin)

    async def parse_condition_id_from_receipt(self, tx_hash: str) -> str | None:
        receipt = await self.wait_for_receipt(tx_hash)
        for log_entry in receipt.get("logs", []):
            try:
                parsed = self.ctf.events.ConditionPrepared().process_log(log_entry)
                return "0x" + parsed["args"]["conditionId"].hex()
            except Exception:
                continue
        return None

    # ============================================================
    # Operator: fill
    # ============================================================

    @staticmethod
    def _order_to_tuple(order: OrderRecord) -> tuple:
        token_id_int = (
            int(order.token_id, 16) if order.token_id.startswith("0x") else int(order.token_id)
        )
        sig_bytes = bytes.fromhex(
            order.signature[2:] if order.signature.startswith("0x") else order.signature
        )
        return (
            order.salt,
            to_checksum_address(order.maker),
            token_id_int,
            order.maker_amount,
            order.taker_amount,
            int(order.side),
            order.expiration,
            order.nonce,
            sig_bytes,
        )

    async def fill_normal(
        self,
        maker_order: OrderRecord,
        taker_order: OrderRecord,
        fill_amount: int,
        maker_fee_bps: int,
        taker_fee_bps: int,
    ) -> str:
        fn = self.exchange.functions.fillOrder(
            self._order_to_tuple(maker_order),
            self._order_to_tuple(taker_order),
            fill_amount,
            maker_fee_bps,
            taker_fee_bps,
        )
        return await self._send_tx(fn, self.operator)

    async def fill_mint(
        self,
        buyer1: OrderRecord,
        buyer2: OrderRecord,
        condition_id: str,
        fill_amount: int,
        fee1_bps: int,
        fee2_bps: int,
    ) -> str:
        fn = self.exchange.functions.fillOrderMint(
            self._order_to_tuple(buyer1),
            self._order_to_tuple(buyer2),
            condition_id,
            fill_amount,
            fee1_bps,
            fee2_bps,
        )
        return await self._send_tx(fn, self.operator)

    async def fill_merge(
        self,
        seller1: OrderRecord,
        seller2: OrderRecord,
        condition_id: str,
        fill_amount: int,
        fee1_bps: int,
        fee2_bps: int,
    ) -> str:
        fn = self.exchange.functions.fillOrderMerge(
            self._order_to_tuple(seller1),
            self._order_to_tuple(seller2),
            condition_id,
            fill_amount,
            fee1_bps,
            fee2_bps,
        )
        return await self._send_tx(fn, self.operator)


_instance: Web3Client | None = None


def get_web3_client() -> Web3Client:
    global _instance
    if _instance is None:
        _instance = Web3Client()
    return _instance


def reset_web3_client() -> None:
    global _instance
    _instance = None

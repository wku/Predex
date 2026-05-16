"""Конфигурация приложения. Чтение из env, валидация через msgspec."""
from __future__ import annotations

import os
from functools import lru_cache

import msgspec
from dotenv import load_dotenv

load_dotenv()


class Settings(msgspec.Struct, frozen=True, kw_only=True):
    # Database
    database_url: str
    # Redis
    redis_url: str
    # Web3
    web3_rpc_url: str
    chain_id: int
    # Contracts
    ctf_address: str
    exchange_address: str
    usdc_address: str
    # Wallets
    operator_private_key: str
    admin_private_key: str
    # Admin API
    admin_api_token: str
    # Matching
    matching_interval_ms: int = 100
    settlement_enabled: bool = True
    # Block monitor
    block_poll_interval_sec: int = 15
    # Server
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"
    # Fees
    maker_fee_bps: int = 0
    taker_fee_bps: int = 50
    # CORS
    cors_allow_origins: str = "*"
    # Storage backend
    order_store_backend: str = "redis"  # redis | postgres
    # Event listener
    event_listener_enabled: bool = True
    event_poll_interval_sec: int = 30
    event_start_block: int | None = None
    # Heartbeat
    heartbeat_enabled: bool = True
    heartbeat_timeout_sec: int = 30
    heartbeat_check_interval_sec: int = 10
    # Rate limit (отключаем на локалке: 3 maker'а + UI забивают лимит за секунды)
    rate_limit_enabled: bool = True


def _env_bool(key: str, default: str = "false") -> bool:
    return os.environ.get(key, default).lower() in ("1", "true", "yes")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        database_url=os.environ["DATABASE_URL"],
        redis_url=os.environ["REDIS_URL"],
        web3_rpc_url=os.environ["WEB3_RPC_URL"],
        chain_id=int(os.environ["CHAIN_ID"]),
        ctf_address=os.environ["CTF_ADDRESS"],
        exchange_address=os.environ["EXCHANGE_ADDRESS"],
        usdc_address=os.environ["USDC_ADDRESS"],
        operator_private_key=os.environ["OPERATOR_PRIVATE_KEY"],
        admin_private_key=os.environ["ADMIN_PRIVATE_KEY"],
        admin_api_token=os.environ.get("ADMIN_API_TOKEN", "change-me-in-production"),
        matching_interval_ms=int(os.environ.get("MATCHING_INTERVAL_MS", "100")),
        settlement_enabled=_env_bool("SETTLEMENT_ENABLED", "true"),
        block_poll_interval_sec=int(os.environ.get("BLOCK_POLL_INTERVAL_SEC", "15")),
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8000")),
        log_level=os.environ.get("LOG_LEVEL", "INFO"),
        maker_fee_bps=int(os.environ.get("MAKER_FEE_BPS", "0")),
        taker_fee_bps=int(os.environ.get("TAKER_FEE_BPS", "50")),
        cors_allow_origins=os.environ.get("CORS_ALLOW_ORIGINS", "*"),
        order_store_backend=os.environ.get("ORDER_STORE_BACKEND", "redis"),
        event_listener_enabled=_env_bool("EVENT_LISTENER_ENABLED", "true"),
        event_poll_interval_sec=int(os.environ.get("EVENT_POLL_INTERVAL_SEC", "30")),
        event_start_block=(
            int(os.environ["EVENT_START_BLOCK"])
            if os.environ.get("EVENT_START_BLOCK", "").strip()
            else None
        ),
        heartbeat_enabled=_env_bool("HEARTBEAT_ENABLED", "true"),
        heartbeat_timeout_sec=int(os.environ.get("HEARTBEAT_TIMEOUT_SEC", "30")),
        heartbeat_check_interval_sec=int(os.environ.get("HEARTBEAT_CHECK_INTERVAL_SEC", "10")),
        rate_limit_enabled=_env_bool("RATE_LIMIT_ENABLED", "true"),
    )

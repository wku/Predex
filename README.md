# Predex

EVM CLOB prediction market. Open source full-stack alternative to hosted prediction platforms. Self-hostable, MIT licensed.

[Русская версия](./README.ru.md) · [Workflow](./docs/WORKFLOW.md) · [User Cases](./docs/USER_CASES.md)

Predex is a Polymarket-style binary prediction market built on Arbitrum + native USDC. It ships the full stack - Conditional Tokens contracts, an off-chain CLOB matching engine, REST and WebSocket APIs, and a React trading UI - in one repository. Resolution is operated by an admin role today, with an OracleAdapter on the roadmap.

## Stack

| Layer | Technology |
|---|---|
| Settlement | Arbitrum One / Sepolia, Solidity 0.8.27, OpenZeppelin v5 |
| Collateral | Native USDC (6 decimals) |
| Order signing | EIP-712 + ECDSA |
| Backend | Python 3.13, Litestar, msgspec, SQLAlchemy async, asyncpg, Redis, web3.py 7, uvloop |
| Storage | PostgreSQL plus Redis ZSET orderbook (or Postgres-only mode) |
| Frontend | React 19, Vite, wagmi/viem, RainbowKit |
| Local infra | Hardhat, Docker Compose |

## Comparison with Polymarket

| Aspect | Polymarket | Predex |
|---|---|---|
| Network | Polygon PoS | Arbitrum One / Sepolia |
| Collateral | USDC.e (bridged) | Native USDC |
| Conditional Tokens | Gnosis CTF, multi-outcome | Custom binary YES/NO registry |
| Order book | Off-chain CLOB, on-chain settlement | Off-chain CLOB, on-chain settlement (same model) |
| Order signing | EIP-712 | EIP-712 |
| Settlement modes | NORMAL, MINT, MERGE | NORMAL, MINT, MERGE |
| Resolution | UMA optimistic oracle | Admin `reportPayout`, OracleAdapter on roadmap |
| Frontend | Closed source | Open source React + wagmi |
| Backend | Closed source | Open source Python + Litestar |
| Market making tooling | py-clob-client (read-only flow exposed) | Open source `grid_maker.py`, `inventory_maker.py`, `taker_bot.py` |
| Self-hosting | Not supported | First-class, one command bootstrap |
| License | Proprietary | MIT |

### What Predex shares with Polymarket

- The Conditional Tokens settlement primitive (`splitPosition`, `mergePositions`, `redeemPositions`, `reportPayout`)
- Off-chain CLOB with on-chain matchers and the three-mode settlement (`NORMAL`, `MINT` for `BUY+BUY` with `sum=1`, `MERGE` for `SELL+SELL` with `sum=1`)
- EIP-712 signed orders, per-maker nonces and on-chain `cancelOrder`
- An Operator role that submits matches but cannot move maker funds without a signature

### Where Predex differs

- Arbitrum L2 instead of Polygon - lower fees and L1 finality through Arbitrum's fraud proofs
- Binary YES/NO registry instead of generic Gnosis CTF - smaller surface, simpler audit
- Native USDC instead of bridged USDC.e - no extra hop on deposits and withdrawals
- Admin-driven resolution instead of UMA - faster but less decentralised. Ships an OracleAdapter slot on `ConditionalTokens` for swapping in optimistic resolution later
- Full open source - contracts, backend, frontend, market makers, integration scripts. Anything can be forked
- One-command local bootstrap (hardhat node, contracts, backend, three demo markets, three live grid makers) for fast onboarding

### Predex advantages out of the box

- All standard order types - `LIMIT`, `GTC`, `GTD`, `MARKET`, `FOK`, `IOC`, `POST_ONLY` with strict pre-trade validation
- Smart router with execution preview and slippage cap (`POST /api/smart-orders/preview`)
- WebSocket realtime feed for orderbook, trades, and a private user channel with market-maker heartbeat
- Two interchangeable order stores (Redis ZSET or Postgres-only) selectable via env, no code change
- On-chain event listener that reconciles backend state with the chain after crashes and reorgs
- EIP-712 cancellation signatures (no plain DELETE that the backend would have to trust)
- Sliding-window rate limiting per (endpoint, IP)
- Bearer-token guarded admin API distinct from the on-chain `ADMIN_ROLE`
- 35 Hardhat tests covering the full lifecycle plus pytest suites for EIP-712 compatibility, order validator, and pricing

## Quick start

Requires Node.js 20+, Docker, and uv (`curl -LsSf https://astral.sh/uv/install.sh | sh`).

```bash
./scripts/setup-local.sh
```

The script starts a hardhat node, deploys contracts, brings up Postgres and Redis, runs migrations, starts the backend, creates three demo markets, funds a demo user with 10 000 USDC plus an initial split position, and launches one `grid_maker.py` process per market so order books are live immediately.

In a second terminal start the frontend.

```bash
cd web && npm run dev
# http://localhost:5173
```

Import the demo account into MetaMask (address and key are printed at the end of `setup-local.sh`).

Stop everything.

```bash
./scripts/teardown.sh
```

End-to-end demo (resolve a market, redeem winnings).

```bash
./scripts/resolve-demo.sh YES
# then click Redeem on /portfolio
```

Full local workflow including reorg/recovery scenarios is documented in [`docs/WORKFLOW.md`](./docs/WORKFLOW.md). All available APIs and contract methods are catalogued in [`docs/USER_CASES.md`](./docs/USER_CASES.md).

## Repository layout

```
contracts/        Solidity contracts, Hardhat tests, deploy scripts
backend/          Litestar API, matching engine, settlement, workers
web/              React + wagmi UI
scripts/          One-command local orchestration
examples/         Reference market maker bots
docs/             Workflow and user-case reference
```

## Deploying to Arbitrum

```bash
cd contracts
cp .env.example .env
# fill ARBITRUM_RPC_URL, DEPLOYER_PRIVATE_KEY, ARBISCAN_API_KEY
npm run deploy:arbitrum
npm run verify -- --network arbitrum <CTF_ADDRESS> "<USDC>" "<ADMIN>"
npx hardhat export-abi
```

USDC on Arbitrum One is `0xaf88d065e77c8cC2239327C5EDb3A432268e5831` (native).

After deploy update `backend/.env` and `web/.env` with the new addresses and restart both processes.

## Trust model

- **Maker** - signs every order with their wallet using EIP-712. The private key never leaves the wallet
- **Operator** - hot wallet that submits `fillOrder` / `fillOrderMint` / `fillOrderMerge`. Holds `OPERATOR_ROLE`. Can censor matches but cannot move maker funds without their signature
- **Admin** - holds `ADMIN_ROLE` on `CTFExchange` (pause, fee config) and `DEFAULT_ADMIN_ROLE` plus `ORACLE_ROLE` on `ConditionalTokens` (create markets, report payouts). Backend Bearer `ADMIN_API_TOKEN` guards the corresponding REST endpoints

If the backend goes down, makers can call `CTFExchange.cancelOrder` or `incrementNonce` directly to invalidate their orders. Holders of resolved positions can redeem directly through `ConditionalTokens.redeemPositions`.

## Roadmap

- OracleAdapter contract with optimistic dispute, replacing direct admin `reportPayout`
- Multi-outcome conditions (categorical markets)
- Cross-margining of related conditions
- L2 sequencer fault detection in event listener

## License

MIT. See [LICENSE](./LICENSE).

## Author

Yuri Kachanyuk
- Email - wku@ukr.net
- Telegram - [@trumbler](https://t.me/trumbler)

Bug reports and feature requests via GitHub issues.

# CTF CLOB Contracts (Hardhat)

Solidity-контракты для CTF prediction market на Arbitrum.

## Контракты

- `ConditionalTokens.sol` — реестр YES/NO позиций, USDC collateral
- `CTFExchange.sol` — биржа с EIP-712 ордерами, три режима settlement
- `MockUSDC.sol` — для локального тестирования (6 знаков)

## Сборка и тесты

```bash
npm install
npm run compile
npm run test
```

Опционально с gas-репортом:

```bash
npm run test:gas
```

Coverage:

```bash
npm run coverage
```

## Деплой

```bash
cp .env.example .env
# заполнить ARBITRUM_RPC_URL, DEPLOYER_PRIVATE_KEY, ADMIN_ADDRESS и т.д.

# Локальный node
npm run node              # в одном терминале
npm run deploy:local      # в другом

# Arbitrum Sepolia
npm run deploy:arbitrumSepolia

# Arbitrum One
npm run deploy:arbitrum
```

Адреса сохраняются в `deployments/<network>.json`.

## Экспорт ABI для backend

После `npm run compile`:

```bash
npm run export-abi
# → backend/app/services/abi/ConditionalTokens.json
# → backend/app/services/abi/CTFExchange.json
# → backend/app/services/abi/MockUSDC.json
```

Либо через Hardhat task:

```bash
npx hardhat export-abi
```

## Admin операции

Создать рынок (condition):

```bash
QUESTION="Will BTC hit 200k by 2026?" \
QUESTION_ID="0x0000000000000000000000000000000000000000000000000000000000000001" \
npx hardhat run scripts/create-market.ts --network arbitrumSepolia
```

Зафиксировать payout (резолюция):

```bash
CONDITION_ID="0x..." OUTCOME=0 \
npx hardhat run scripts/report-payout.ts --network arbitrumSepolia
```

(OUTCOME=0 значит YES wins, OUTCOME=1 значит NO wins)

## Verify контрактов

```bash
npm run verify -- --network arbitrumSepolia <CONTRACT_ADDRESS> <CONSTRUCTOR_ARGS>
```

## Trust model

- **Admin (DEFAULT_ADMIN_ROLE)** — может ставить на паузу, менять `feeReceiver` и `maxFeeBps`. Также управляет CTF: создаёт conditions и устанавливает exchange
- **Oracle** (адрес конкретный per-condition) — единственный кто может вызвать `reportPayout` для данного condition
- **Operator (OPERATOR_ROLE)** — вызывает `fillOrder/fillOrderMint/fillOrderMerge`. Может цензурить, но не может красть (нужны EIP-712 подписи maker'ов)
- **Maker** — подписывает ордер EIP-712. Без подписи биржа не может двигать его средства

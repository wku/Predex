# CTF CLOB Web

React + Vite + wagmi/viem + RainbowKit. Минималистичный UI для CTF prediction market.

## Структура

```
src/
├── main.tsx               WagmiProvider + QueryClient + RainbowKit
├── App.tsx                Layout + routing
├── lib/
│   ├── wagmi.ts           wagmi config (hardhat | arbitrum | sepolia)
│   ├── config.ts          адреса контрактов, форматтеры
│   ├── api.ts             REST клиент backend API
│   ├── eip712.ts          типы для подписи Order и OrderCancel
│   └── abi.ts             ERC20, CTF, Exchange ABIs
├── components/
│   ├── Orderbook.tsx      агрегированный bid/ask
│   ├── PlaceOrderForm.tsx размещение ордера с EIP-712 signing
│   └── MyOrders.tsx       мои открытые ордера + cancel через EIP-712
└── pages/
    ├── MarketsPage.tsx    список рынков
    ├── MarketDetailPage.tsx стакан + trading
    ├── PortfolioPage.tsx  позиции + redeem
    └── AdminPage.tsx      create market + resolve
```

## Установка

```bash
npm install
cp .env.example .env
# Заполнить VITE_EXCHANGE_ADDRESS, VITE_CTF_ADDRESS, VITE_USDC_ADDRESS, VITE_ADMIN_TOKEN
npm run dev
# → http://localhost:5173
```

## Основные потоки

### Размещение ордера
1. Пользователь подключает кошелёк через RainbowKit
2. Выбирает рынок и outcome (YES или NO)
3. Если BUY и нет approve на USDC — сначала approve через writeContract
4. Заполняет цену и размер, нажимает Place Order
5. `useSignTypedData` от wagmi подписывает Order структуру EIP-712
6. Подписанный ордер шлётся `POST /api/orders`

### Cancel ордера
1. На странице Market Detail или Portfolio видны открытые ордера
2. Cancel подписывает `OrderCancel(orderId, maker, timestamp)` через EIP-712
3. Шлёт `DELETE /api/orders/{id}` с подписью

### Redeem
1. После того как market resolved, на Portfolio есть кнопки Redeem YES/NO
2. Прямой `writeContract` на `CTF.redeemPositions(conditionId, outcomeIndex)`
3. Winning side получает 1 USDC за токен, losing — 0

### Admin
- Create market — POST /api/markets с Bearer токеном
- Resolve market — POST /api/admin/resolve

## Поддерживаемые сети

`VITE_CHAIN_ID`:
- `31337` — hardhat localhost
- `42161` — Arbitrum One
- `421614` — Arbitrum Sepolia

## Trust model

- Приватный ключ остаётся в кошельке пользователя (MetaMask, RainbowKit etc)
- Все подписи EIP-712 делаются на стороне клиента через wagmi
- Бэкенд получает только подписанные ордера
- Если бэкенд недоступен или скомпрометирован — пользователь может cancel-нуть напрямую через контракт

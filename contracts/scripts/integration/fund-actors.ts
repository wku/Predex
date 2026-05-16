// Готовит акторов интеграционного теста: USDC mint + approvals на Exchange и CTF.
// Пишет integration-actors.json в .local-state/.
//
// Раскладка signers (hardhat default mnemonic):
//   [0] Deployer/admin
//   [1] Operator
//   [2] FeeReceiver (не используем)
//   [3] Demo user из seed-demo (не трогаем)
//   [4] MarketMaker
//   [5..8] User1..User4
//   [9] ExternalReceiver (для финального USDC transfer)

import hre from "hardhat";
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

// __dirname резолвится автоматически в CommonJS-режиме (TypeScript конфиг проекта).
// Hardhat запускает скрипты через ts-node в module=commonjs.
// Путь: contracts/scripts/integration/foo.ts → корень = ../../..
const STATE_DIR = resolve(__dirname, "..", "..", "..", ".local-state");
const DEPLOY_FILE = resolve(__dirname, "..", "..", "deployments", "localhost.json");

interface DeployState {
  contracts: {
    ConditionalTokens: string;
    CTFExchange: string;
    USDC: string;
  };
}

interface Actor {
  role: string;
  index: number;
  address: string;
  privateKey: string;
  market_id?: string;
}

async function main() {
  const ethers = (hre as any).ethers;
  const deploy: DeployState = JSON.parse(readFileSync(DEPLOY_FILE, "utf8"));

  const signers = await ethers.getSigners();
  // Hardhat default: 20 аккаунтов. Нам нужно индексы 4..9.
  const accounts = (hre as any).network.config.accounts as { mnemonic?: string };
  // privateKeys через HDNode — hardhat не отдаёт их через signer напрямую
  const { Mnemonic, HDNodeWallet } = ethers;
  const mnemonic = Mnemonic.fromPhrase(
    (accounts.mnemonic as string) || "test test test test test test test test test test test junk"
  );

  function pkFor(index: number): string {
    const path = `m/44'/60'/0'/0/${index}`;
    const w = HDNodeWallet.fromMnemonic(mnemonic, path);
    return w.privateKey;
  }

  const usdc = await ethers.getContractAt("MockUSDC", deploy.contracts.USDC);
  // CTF + Exchange нужны для approveForAll/approve
  const ctf = await ethers.getContractAt("ConditionalTokens", deploy.contracts.ConditionalTokens);

  // FeeReceiver задан в deploy скрипте как signer[0]. Это адрес куда контракт
  // CTFExchange направляет taker fee. Учитываем его в snapshot чтобы P&L
  // платформы был виден.
  const feeReceiverAddr = (deploy as any).config?.feeReceiver as string | undefined;

  // Загружаем рынки для split + распределения makers
  const marketsPath = resolve(STATE_DIR, "demo-markets.json");
  const markets = JSON.parse(readFileSync(marketsPath, "utf8")) as Array<{
    market_id: string;
    condition_id: string;
  }>;
  const N = markets.length;

  // Раскладка signers:
  //   [0..2]    Deployer / Operator / FeeReceiver (используется deploy скриптом)
  //   [3]       зарезервирован (старый demo user если INTEGRATION_MODE=0)
  //   [4..4+N-1]    MarketMaker_i (по одному на каждый рынок)
  //   [4+N..4+N+3]  User1..User4
  //   [4+N+4]       ExternalReceiver
  const roles: Array<{ role: string; index: number; market_id?: string }> = [];
  for (let i = 0; i < N; i++) {
    roles.push({ role: `MarketMaker${i + 1}`, index: 4 + i, market_id: markets[i].market_id });
  }
  for (let i = 0; i < 4; i++) {
    roles.push({ role: `User${i + 1}`, index: 4 + N + i });
  }
  roles.push({ role: "ExternalReceiver", index: 4 + N + 4 });

  // Platform fee receiver. Адрес не из signers (это deployer = signer[0]),
  // поэтому добавляем явно с индексом -1. Не делаем для него mint/approvals.
  const PLATFORM_INDEX = -1;

  const actors: Actor[] = [];

  // Стартовые балансы:
  //   User: 10000 USDC, split на каждом из N рынков по 100 USDC → 100 YES + 100 NO × N
  //   MarketMaker: 10000 USDC, split на своём рынке на 500 USDC → 500 YES + 500 NO
  //     (только на одном рынке, потому что MM привязан к одному рынку)
  const USER_SPLIT_PER_MARKET_USDC = 100n * 10n ** 6n;
  const MM_SPLIT_USDC = 500n * 10n ** 6n;
  const MINT_AMOUNT = 10000n * 10n ** 6n;

  for (const { role, index, market_id } of roles) {
    const signer = signers[index];
    const addr = await signer.getAddress();

    if (role === "ExternalReceiver") {
      actors.push({ role, index, address: addr, privateKey: pkFor(index) });
      console.log(`  ${role.padEnd(18)} ${addr}  (no funding)`);
      continue;
    }

    // 1) Mint USDC
    await (await usdc.mint(addr, MINT_AMOUNT)).wait();

    // 2) Approve USDC → Exchange (max)
    await (await usdc.connect(signer).approve(deploy.contracts.CTFExchange, ethers.MaxUint256)).wait();

    // 3) Approve USDC → CTF (max) для splitPosition
    await (await usdc.connect(signer).approve(deploy.contracts.ConditionalTokens, ethers.MaxUint256)).wait();

    // 4) Approve CTF tokens → Exchange (ERC1155) для торговли позициями
    await (await ctf.connect(signer).setApprovalForAll(deploy.contracts.CTFExchange, true)).wait();

    // 5) Split — даёт YES + NO токены чтобы можно было торговать обеими сторонами
    let splitCount = 0;
    let splitNote = "";
    if (role.startsWith("User")) {
      // Юзер торгует на всех рынках → split на каждом
      for (const m of markets) {
        await (await ctf.connect(signer).splitPosition(m.condition_id, USER_SPLIT_PER_MARKET_USDC)).wait();
        splitCount++;
      }
      splitNote = `, split ×${splitCount} × 100 USDC`;
    } else if (role.startsWith("MarketMaker") && market_id) {
      // MM котирует только свой рынок → один большой split на нём
      const m = markets.find((mm) => mm.market_id === market_id);
      if (m) {
        await (await ctf.connect(signer).splitPosition(m.condition_id, MM_SPLIT_USDC)).wait();
        splitNote = `, split 500 USDC on ${market_id.slice(0, 20)}...`;
      }
    }

    actors.push({ role, index, address: addr, privateKey: pkFor(index), market_id });
    console.log(
      `  ${role.padEnd(18)} ${addr}  funded (10000 USDC${splitNote})`
    );
  }

  // Platform fee receiver — special actor, без mint/approvals.
  // На него контракт CTFExchange шлёт taker fee при каждом fillOrder.
  if (feeReceiverAddr) {
    actors.push({
      role: "Platform",
      index: PLATFORM_INDEX,
      address: feeReceiverAddr,
      privateKey: "", // нет PK — Platform не может торговать или transfer'ить
    });
    console.log(`  ${"Platform".padEnd(18)} ${feeReceiverAddr}  (fee receiver, no funding)`);
  }

  writeFileSync(
    resolve(STATE_DIR, "integration-actors.json"),
    JSON.stringify(actors, null, 2)
  );
  console.log(`  saved → .local-state/integration-actors.json`);
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});

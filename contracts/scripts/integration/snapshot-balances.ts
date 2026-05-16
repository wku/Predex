// Снимок on-chain балансов всех акторов: USDC + YES tokens + NO tokens на каждом рынке.
// Используется до/после торговли и до/после redeem для проверки инвариантов.
//
// Запуск:
//   npx hardhat run --network localhost scripts/integration/snapshot-balances.ts <label>
// где <label> сохраняется в .local-state/snapshot-<label>.json

import hre from "hardhat";
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

const STATE_DIR = resolve(__dirname, "..", "..", "..", ".local-state");
const DEPLOY_FILE = resolve(__dirname, "..", "..", "deployments", "localhost.json");

interface Market {
  market_id: string;
  condition_id: string;
  question: string;
  yes_token_id: string;
  no_token_id: string;
  resolved?: boolean;
  outcome?: number | null;
}

interface Actor {
  role: string;
  address: string;
  privateKey: string;
}

interface ActorBalance {
  role: string;
  address: string;
  usdc: string;
  positions: Array<{ market_id: string; yes: string; no: string }>;
}

async function main() {
  const label = process.env.SNAPSHOT_LABEL;
  if (!label) {
    throw new Error("SNAPSHOT_LABEL env required (e.g. start, traded, final)");
  }

  const ethers = (hre as any).ethers;
  const deploy = JSON.parse(readFileSync(DEPLOY_FILE, "utf8"));
  const markets: Market[] = JSON.parse(
    readFileSync(resolve(STATE_DIR, "demo-markets.json"), "utf8")
  );
  const actors: Actor[] = JSON.parse(
    readFileSync(resolve(STATE_DIR, "integration-actors.json"), "utf8")
  );

  const usdc = await ethers.getContractAt("MockUSDC", deploy.contracts.USDC);
  const ctf = await ethers.getContractAt("ConditionalTokens", deploy.contracts.ConditionalTokens);

  const balances: ActorBalance[] = [];

  for (const actor of actors) {
    const usdcBal: bigint = await usdc.balanceOf(actor.address);
    const positions = [];

    for (const m of markets) {
      // CTF tokenId хранится как 0x-prefixed hex. balanceOf(account, uint256 id).
      const yesBal: bigint = await ctf.balanceOf(actor.address, m.yes_token_id);
      const noBal: bigint = await ctf.balanceOf(actor.address, m.no_token_id);
      positions.push({
        market_id: m.market_id,
        yes: yesBal.toString(),
        no: noBal.toString(),
      });
    }

    balances.push({
      role: actor.role,
      address: actor.address,
      usdc: usdcBal.toString(),
      positions,
    });
  }

  // Также снимаем баланс USDC залочен в CTF и в Exchange (для USDC conservation)
  const ctfUsdc: bigint = await usdc.balanceOf(deploy.contracts.ConditionalTokens);
  const exchangeUsdc: bigint = await usdc.balanceOf(deploy.contracts.CTFExchange);
  const totalSupply: bigint = await usdc.totalSupply();

  const out = {
    label,
    timestamp: Date.now(),
    actors: balances,
    contracts: {
      ctf_usdc_locked: ctfUsdc.toString(),
      exchange_usdc: exchangeUsdc.toString(),
      usdc_total_supply: totalSupply.toString(),
    },
  };

  writeFileSync(
    resolve(STATE_DIR, `snapshot-${label}.json`),
    JSON.stringify(out, null, 2)
  );
  console.log(`  snapshot[${label}] saved`);
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});

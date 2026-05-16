// Финальная фаза: для каждого актора (User1..4, MarketMaker):
//   1) Cancel всех открытых ордеров (через REST API с подписью EIP-712 OrderCancel)
//   2) Для каждого резолвнутого рынка: redeemPositions(conditionId, outcomeIndex)
//   3) Transfer всего USDC баланса на ExternalReceiver
//
// Cancel требует backend подпись — это уже умеет user_trade.py / clob_client.
// Здесь делаем cancel сами (TS) чтобы держать всю логику в одном месте.

import hre from "hardhat";
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

const STATE_DIR = resolve(__dirname, "..", "..", "..", ".local-state");
const DEPLOY_FILE = resolve(__dirname, "..", "..", "deployments", "localhost.json");
const API_BASE = process.env.API_BASE_URL || "http://localhost:8000";

interface Market {
  market_id: string;
  condition_id: string;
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

async function cancelAllOrders(ethers: any, actor: Actor, exchangeAddress: string, chainId: number): Promise<number> {
  const r = await fetch(`${API_BASE}/api/orders/maker/${actor.address}`);
  if (!r.ok) {
    console.warn(`  ${actor.role}: cannot list orders (${r.status})`);
    return 0;
  }
  const orders = await r.json();
  const wallet = new ethers.Wallet(actor.privateKey);

  let cancelled = 0;
  const needRetry: string[] = [];
  for (const o of orders) {
    if (o.status !== "OPEN" && o.status !== "PARTIALLY_FILLED") continue;

    const ts = Math.floor(Date.now() / 1000);
    const domain = { name: "CTFExchange", version: "1", chainId, verifyingContract: exchangeAddress };
    const types = {
      OrderCancel: [
        { name: "orderId", type: "string" },
        { name: "maker", type: "address" },
        { name: "timestamp", type: "uint256" },
      ],
    };
    const message = { orderId: o.order_id, maker: actor.address, timestamp: ts };
    const signature = await wallet.signTypedData(domain, types, message);

    const cancelResp = await fetch(`${API_BASE}/api/orders/${o.order_id}`, {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        order_id: o.order_id,
        maker: actor.address,
        timestamp: ts,
        signature,
      }),
    });
    if (cancelResp.ok) {
      cancelled++;
    } else if (cancelResp.status === 403) {
      // 403 может означать что Redis уже отметил ордер CANCELLED/FILLED,
      // но БД осталась OPEN. Backend cancel_order при следующем вызове
      // синхронизирует БД через reconcile-ветку. Повторяем запрос.
      needRetry.push(o.order_id);
    }
  }

  // Повторный проход для тех что вернули 403. Между первой и второй
  // попыткой backend reconcile сработает.
  for (const orderId of needRetry) {
    const ts = Math.floor(Date.now() / 1000);
    const domain = { name: "CTFExchange", version: "1", chainId, verifyingContract: exchangeAddress };
    const types = {
      OrderCancel: [
        { name: "orderId", type: "string" },
        { name: "maker", type: "address" },
        { name: "timestamp", type: "uint256" },
      ],
    };
    const message = { orderId, maker: actor.address, timestamp: ts };
    const signature = await wallet.signTypedData(domain, types, message);

    const cancelResp = await fetch(`${API_BASE}/api/orders/${orderId}`, {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ order_id: orderId, maker: actor.address, timestamp: ts, signature }),
    });
    if (cancelResp.ok) cancelled++;
  }
  return cancelled;
}

async function main() {
  const ethers = (hre as any).ethers;
  const deploy = JSON.parse(readFileSync(DEPLOY_FILE, "utf8"));
  const markets: Market[] = JSON.parse(
    readFileSync(resolve(STATE_DIR, "demo-markets.json"), "utf8")
  );
  const actors: Actor[] = JSON.parse(
    readFileSync(resolve(STATE_DIR, "integration-actors.json"), "utf8")
  );

  const signers = await ethers.getSigners();
  const usdc = await ethers.getContractAt("MockUSDC", deploy.contracts.USDC);
  const ctf = await ethers.getContractAt("ConditionalTokens", deploy.contracts.ConditionalTokens);

  const chainId = Number((await ethers.provider.getNetwork()).chainId);
  const externalReceiver = actors.find((a) => a.role === "ExternalReceiver")!;
  // Platform не делает redeem и transfer — он passive получает fee от контракта
  const tradingActors = actors.filter(
    (a) => a.role !== "ExternalReceiver" && a.role !== "Platform"
  );

  // Освежаем market data чтобы получить resolved/outcome
  const freshMarkets: Market[] = [];
  for (const m of markets) {
    const r = await fetch(`${API_BASE}/api/markets/${m.market_id}`);
    if (r.ok) freshMarkets.push(await r.json());
    else freshMarkets.push(m);
  }

  const summary: any[] = [];

  for (const actor of tradingActors) {
    // Найти signer по адресу (linear scan по 20 signers — приемлемо)
    let s: any = null;
    for (const cand of signers) {
      if ((await cand.getAddress()).toLowerCase() === actor.address.toLowerCase()) {
        s = cand;
        break;
      }
    }
    if (!s) {
      console.warn(`  ${actor.role}: signer not found, skip`);
      continue;
    }

    // 1) Cancel open orders
    const cancelledCount = await cancelAllOrders(ethers, actor, deploy.contracts.CTFExchange, chainId);

    // 2) Redeem на каждом резолвнутом рынке
    let redeemedMarkets = 0;
    const redeemDetails: any[] = [];
    for (const m of freshMarkets) {
      if (!m.resolved || m.outcome === null || m.outcome === undefined) continue;
      try {
        // redeemPositions(bytes32 conditionId, uint8 outcomeIndex)
        const tx = await ctf.connect(s).redeemPositions(m.condition_id, m.outcome);
        const rcpt = await tx.wait();
        redeemedMarkets++;
        redeemDetails.push({ market_id: m.market_id, outcome: m.outcome, gas: rcpt.gasUsed.toString() });
      } catch (e: any) {
        // Если позиции нет — redeem всё равно проходит и просто ничего не выплатит,
        // либо может бросить если 0 баланс. Игнорируем.
        redeemDetails.push({ market_id: m.market_id, outcome: m.outcome, error: e.shortMessage || e.message });
      }
    }

    // 3) Transfer всего USDC на ExternalReceiver
    const bal: bigint = await usdc.balanceOf(actor.address);
    let transferred = "0";
    if (bal > 0n) {
      const tx = await usdc.connect(s).transfer(externalReceiver.address, bal);
      await tx.wait();
      transferred = bal.toString();
    }

    summary.push({
      role: actor.role,
      address: actor.address,
      orders_cancelled: cancelledCount,
      markets_redeemed: redeemedMarkets,
      redeem_detail: redeemDetails,
      usdc_transferred: transferred,
    });

    console.log(
      `  ${actor.role.padEnd(13)} cancel=${cancelledCount}  redeem=${redeemedMarkets}/${freshMarkets.filter((m) => m.resolved).length}  transfer=${(Number(bal) / 1e6).toFixed(2)} USDC`
    );
  }

  writeFileSync(resolve(STATE_DIR, "withdrawal-summary.json"), JSON.stringify(summary, null, 2));
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});

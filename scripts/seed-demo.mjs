// Создаёт демо-рынки через backend API.
// Запускается из setup-local.sh.

import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

// Импортируем ethers из contracts/node_modules чтобы не дублировать зависимость
const __dirname = dirname(fileURLToPath(import.meta.url));
const requireFromContracts = createRequire(
  resolve(__dirname, "..", "contracts", "package.json")
);
const { keccak256, toUtf8Bytes } = requireFromContracts("ethers");

const API = process.env.API_BASE_URL || "http://localhost:8000";
const TOKEN = process.env.ADMIN_API_TOKEN || "local-admin-token";

const QUESTIONS = [
  "Will BTC reach 200,000 USD by end of 2026?",
  "Will Arbitrum TVL exceed 5B USD by Q3 2026?",
  "Will Ethereum complete next major upgrade in 2026?",
  "Will SOL reach 500 USD by end of 2026?",
];

function questionIdFor(text) {
  // keccak256 для согласованности с фронтом (AdminPage.tsx) и стандартом EVM.
  // Контракт принимает любые 32 байта, но единая хэш-функция убирает путаницу.
  return keccak256(toUtf8Bytes(text + "-" + Date.now()));
}

async function createMarket(question) {
  const questionId = questionIdFor(question);
  const res = await fetch(`${API}/api/markets/`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${TOKEN}`,
    },
    body: JSON.stringify({ question, question_id: questionId }),
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`Create market failed: ${res.status} ${text}`);
  }
  return res.json();
}

async function main() {
  // Backend нужен время на запуск, ждём health
  for (let i = 0; i < 30; i++) {
    try {
      const h = await fetch(`${API}/health`);
      if (h.ok) break;
    } catch {}
    await new Promise((r) => setTimeout(r, 1000));
  }

  const created = [];
  for (const q of QUESTIONS) {
    const m = await createMarket(q);
    created.push(m);
    console.log(`  + ${m.market_id.slice(0, 24)}... · ${q.slice(0, 50)}`);
  }
  console.log(`  ${created.length} markets created`);

  // Сохраняем для дальнейшего использования
  const fs = await import("node:fs/promises");
  await fs.writeFile(
    new URL("../.local-state/demo-markets.json", import.meta.url),
    JSON.stringify(created, null, 2)
  );
}

main().catch((e) => {
  console.error(e.message);
  process.exit(1);
});

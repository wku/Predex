/**
 * Экспорт ABI из artifacts/ в backend/app/services/abi/
 * Используется после `npm run compile`
 *
 * npm run export-abi
 */
import * as fs from "fs";
import * as path from "path";

const ARTIFACTS = path.join(__dirname, "..", "artifacts", "contracts");
const TARGET = path.join(__dirname, "..", "..", "backend", "app", "services", "abi");

const CONTRACTS = ["ConditionalTokens", "CTFExchange", "MockUSDC"];

function main(): void {
  if (!fs.existsSync(TARGET)) {
    fs.mkdirSync(TARGET, { recursive: true });
  }

  for (const name of CONTRACTS) {
    const artifactPath = path.join(ARTIFACTS, `${name}.sol`, `${name}.json`);
    if (!fs.existsSync(artifactPath)) {
      console.warn(`[skip] ${name} artifact not found at ${artifactPath}`);
      continue;
    }
    const artifact = JSON.parse(fs.readFileSync(artifactPath, "utf8"));
    const targetPath = path.join(TARGET, `${name}.json`);
    fs.writeFileSync(targetPath, JSON.stringify(artifact.abi, null, 2));
    console.log(`[ok] ${name} → ${targetPath}`);
  }
  console.log("\nABI export complete");
}

main();

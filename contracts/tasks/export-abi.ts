import { task } from "hardhat/config";
import * as fs from "fs";
import * as path from "path";

const CONTRACTS = ["ConditionalTokens", "CTFExchange", "MockUSDC"];

task("export-abi", "Экспортирует ABI в backend/app/services/abi")
  .setAction(async (_args, hre) => {
    const target = path.join(hre.config.paths.root, "..", "backend", "app", "services", "abi");
    if (!fs.existsSync(target)) fs.mkdirSync(target, { recursive: true });

    for (const name of CONTRACTS) {
      try {
        const artifact = await hre.artifacts.readArtifact(name);
        const out = path.join(target, `${name}.json`);
        fs.writeFileSync(out, JSON.stringify(artifact.abi, null, 2));
        console.log(`[ok] ${name} → ${out}`);
      } catch (e: any) {
        console.warn(`[skip] ${name}: ${e.message}`);
      }
    }
  });

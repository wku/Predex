/**
 * Зафиксировать payout (admin резолюция рынка).
 *
 * CONDITION_ID="0x..." OUTCOME=0 npm run report-payout
 * OUTCOME=0 значит YES wins, OUTCOME=1 значит NO wins
 */
import { ethers, network } from "hardhat";
import * as fs from "fs";
import * as path from "path";

async function main(): Promise<void> {
  const deploymentsFile = path.join(__dirname, "..", "deployments", `${network.name}.json`);
  if (!fs.existsSync(deploymentsFile)) {
    throw new Error(`No deployment for ${network.name}`);
  }
  const deployment = JSON.parse(fs.readFileSync(deploymentsFile, "utf8"));
  const ctf = await ethers.getContractAt("ConditionalTokens", deployment.contracts.ConditionalTokens);

  const conditionId = process.env.CONDITION_ID;
  if (!conditionId) throw new Error("CONDITION_ID required");

  const outcome = parseInt(process.env.OUTCOME || "0");
  if (outcome !== 0 && outcome !== 1) throw new Error("OUTCOME must be 0 or 1");

  const payouts: [bigint, bigint] = outcome === 0 ? [1n, 0n] : [0n, 1n];

  console.log("Reporting payout...");
  console.log("  conditionId:", conditionId);
  console.log("  payouts:    ", payouts);

  const tx = await ctf.reportPayout(conditionId, payouts);
  await tx.wait();
  console.log("\ntx:", tx.hash);
  console.log("Resolution submitted");
}

main()
  .then(() => process.exit(0))
  .catch((e) => {
    console.error(e);
    process.exit(1);
  });

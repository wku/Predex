/**
 * Создаёт condition (рынок) в ConditionalTokens.
 * Вызывается напрямую admin-ом, обычно делается через backend POST /api/markets,
 * но для тестов и аварийных случаев полезен скрипт.
 *
 * QUESTION="Will BTC hit 200k by 2026?" \
 * QUESTION_ID="0x0000000000000000000000000000000000000000000000000000000000000001" \
 * ORACLE="0x..."  npm run create-market
 */
import { ethers, network } from "hardhat";
import * as fs from "fs";
import * as path from "path";

async function main(): Promise<void> {
  const [signer] = await ethers.getSigners();

  // Грузим deployment
  const deploymentsFile = path.join(__dirname, "..", "deployments", `${network.name}.json`);
  if (!fs.existsSync(deploymentsFile)) {
    throw new Error(`No deployment for ${network.name}. Run deploy first.`);
  }
  const deployment = JSON.parse(fs.readFileSync(deploymentsFile, "utf8"));

  const ctf = await ethers.getContractAt("ConditionalTokens", deployment.contracts.ConditionalTokens);

  const oracle = process.env.ORACLE || signer.address;
  const questionId = process.env.QUESTION_ID;
  if (!questionId || !questionId.startsWith("0x") || questionId.length !== 66) {
    throw new Error("QUESTION_ID должен быть 0x-prefixed 32 bytes hex (66 chars)");
  }

  const question = process.env.QUESTION || "Unknown question";

  console.log("Creating condition...");
  console.log("  Oracle:    ", oracle);
  console.log("  QuestionID:", questionId);
  console.log("  Question:  ", question);

  const tx = await ctf.prepareCondition(oracle, questionId);
  const receipt = await tx.wait();
  console.log("\ntx:", receipt?.hash);

  // Парсим event
  const iface = ctf.interface;
  for (const log of receipt?.logs || []) {
    try {
      const parsed = iface.parseLog({ topics: [...log.topics], data: log.data });
      if (parsed?.name === "ConditionPrepared") {
        const conditionId = parsed.args.conditionId;
        const yesId = await ctf.getPositionId(conditionId, 0);
        const noId = await ctf.getPositionId(conditionId, 1);
        console.log("\nConditionId:    ", conditionId);
        console.log("YES positionId:", yesId);
        console.log("NO positionId: ", noId);
      }
    } catch {
      /* not our event */
    }
  }
}

main()
  .then(() => process.exit(0))
  .catch((e) => {
    console.error(e);
    process.exit(1);
  });

/**
 * Минтит USDC демо-юзеру и maker-аккаунту, делает approve на Exchange и CTF,
 * делает initial split.
 *
 * Вызывается из setup-local.sh. Hardhat node должен быть запущен.
 *
 * Environment
 *   USDC_ADDR, EXCHANGE_ADDR, CTF_ADDR, DEMO_USER
 *
 * Демо-юзер (signers[3]) получает
 *   - 10,000 mock USDC
 *   - ApproveForAll на Exchange и CTF (USDC + position transfers)
 *   - Split 100 USDC из первого рынка в pair YES+NO (т.е. 100 YES + 100 NO)
 *
 * Maker (signers[4]) получает
 *   - 10,000 mock USDC (через общий минт первым 5 signers)
 *   - approve на Exchange + CTF
 *   - Split по 500 USDC на каждый из созданных рынков (500 YES + 500 NO),
 *     чтобы бот мог размещать как BID, так и ASK
 */
import { ethers, network } from "hardhat";
import * as fs from "fs";
import * as path from "path";

async function main() {
  const usdcAddr = process.env.USDC_ADDR!;
  const exchangeAddr = process.env.EXCHANGE_ADDR!;
  const ctfAddr = process.env.CTF_ADDR!;
  const demoUser = process.env.DEMO_USER!;

  if (!usdcAddr || !exchangeAddr || !ctfAddr || !demoUser) {
    throw new Error("Missing env vars");
  }

  const usdc = await ethers.getContractAt("MockUSDC", usdcAddr);
  const ctf = await ethers.getContractAt("ConditionalTokens", ctfAddr);

  // 1. Mint USDC демо-юзеру и нескольким signers
  console.log("Minting USDC...");
  const signers = await ethers.getSigners();
  for (const signer of signers.slice(0, 5)) {
    await usdc.mint(signer.address, ethers.parseUnits("10000", 6));
  }
  // Демо-юзер если он не в signers
  const isInSigners = signers.find((s) => s.address.toLowerCase() === demoUser.toLowerCase());
  if (!isInSigners) {
    await usdc.mint(demoUser, ethers.parseUnits("10000", 6));
  }

  // 2. Approve для signers: USDC для Exchange (BUY ордера) и USDC для CTF
  // (нужен для splitPosition). Position-токены НЕ требуют setApprovalForAll
  // потому что Exchange имеет привилегированный transfer access в CTF.
  console.log("Approving Exchange + CTF for signers...");
  for (const signer of signers.slice(0, 5)) {
    await usdc.connect(signer).approve(exchangeAddr, ethers.MaxUint256);
    await usdc.connect(signer).approve(ctfAddr, ethers.MaxUint256);
  }

  // 3. Initial split для signers[3] (demo user) — даём ему YES + NO на первый рынок
  console.log("Loading demo markets...");
  // __dirname теперь contracts/scripts, до корня репо — две ".."
  const stateDir = path.join(__dirname, "..", "..", ".local-state");
  const marketsFile = path.join(stateDir, "demo-markets.json");

  if (!fs.existsSync(marketsFile)) {
    console.log("No demo markets file, skipping split");
    return;
  }

  const markets = JSON.parse(fs.readFileSync(marketsFile, "utf8"));
  if (markets.length === 0) {
    console.log("No demo markets, skipping split");
    return;
  }

  const firstMarket = markets[0];
  console.log(`Splitting 100 USDC on first market (condition ${firstMarket.condition_id.slice(0, 12)}...)`);

  // signers[3] — это demo user 0x90F7
  const demoSigner = signers[3];
  await ctf.connect(demoSigner).splitPosition(
    firstMarket.condition_id,
    ethers.parseUnits("100", 6)
  );

  // signers[4] — maker bot. Даём по 500 YES + 500 NO на каждый рынок,
  // чтобы бот мог котировать обе стороны (BID и ASK).
  const makerSigner = signers[4];
  console.log(`Funding maker ${makerSigner.address}: split 500 USDC on each of ${markets.length} markets`);
  for (const m of markets) {
    await ctf.connect(makerSigner).splitPosition(
      m.condition_id,
      ethers.parseUnits("500", 6)
    );
  }

  console.log("Done. Demo user has:");
  console.log(`  USDC: ${ethers.formatUnits(await usdc.balanceOf(demoSigner.address), 6)}`);
  console.log(`  YES tokens (first market): 100`);
  console.log(`  NO tokens (first market): 100`);
  console.log(`Maker (${makerSigner.address}) has:`);
  console.log(`  USDC: ${ethers.formatUnits(await usdc.balanceOf(makerSigner.address), 6)}`);
  console.log(`  YES + NO: 500 each on ${markets.length} markets`);
}

main()
  .then(() => process.exit(0))
  .catch((e) => {
    console.error(e);
    process.exit(1);
  });

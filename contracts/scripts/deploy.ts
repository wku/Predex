/**
 * Deploy ConditionalTokens + CTFExchange.
 *
 * Использование:
 *   npm run deploy:arbitrum
 *   npm run deploy:arbitrumSepolia
 *   npm run deploy:local
 *
 * После деплоя адреса сохраняются в deployments/<network>.json,
 * откуда их подхватывает скрипт export-abi для backend.
 */
import { ethers, network } from "hardhat";
import * as fs from "fs";
import * as path from "path";

interface DeploymentInfo {
  network: string;
  chainId: number;
  timestamp: number;
  contracts: {
    ConditionalTokens: string;
    CTFExchange: string;
    USDC: string;
  };
  config: {
    admin: string;
    operator: string;
    feeReceiver: string;
  };
}

// Arbitrum One USDC (Circle native)
const USDC_BY_CHAIN: Record<number, string> = {
  42161: "0xaf88d065e77c8cC2239327C5EDb3A432268e5831", // Arbitrum One
  421614: "0x75faf114eafb1BDbe2F0316DF893fd58CE46AA4d", // Arbitrum Sepolia (test USDC)
};

async function main(): Promise<void> {
  const [deployer] = await ethers.getSigners();
  const chainId = Number((await ethers.provider.getNetwork()).chainId);

  const admin = process.env.ADMIN_ADDRESS || deployer.address;
  const operator = process.env.OPERATOR_ADDRESS || deployer.address;
  const feeReceiver = process.env.FEE_RECEIVER_ADDRESS || deployer.address;

  console.log("=".repeat(60));
  console.log("Deploying CTF CLOB stack");
  console.log("=".repeat(60));
  console.log("Network:    ", network.name, `(chainId ${chainId})`);
  console.log("Deployer:   ", deployer.address);
  console.log("Admin:      ", admin);
  console.log("Operator:   ", operator);
  console.log("FeeReceiver:", feeReceiver);

  // 1. USDC: на mainnet/testnet используем deployed, на локалке деплоим mock
  let usdcAddress: string;
  if (chainId === 31337 || chainId === 1337) {
    console.log("\n[1/3] Deploying MockUSDC...");
    const MockUSDC = await ethers.getContractFactory("MockUSDC");
    const usdc = await MockUSDC.deploy();
    await usdc.waitForDeployment();
    usdcAddress = await usdc.getAddress();
    console.log("MockUSDC:   ", usdcAddress);
  } else {
    usdcAddress = USDC_BY_CHAIN[chainId];
    if (!usdcAddress) {
      throw new Error(`No USDC address known for chainId ${chainId}`);
    }
    console.log("\n[1/3] Using existing USDC:", usdcAddress);
  }

  // 2. ConditionalTokens
  // Конструктор: (collateral, admin, oracle). Локально admin = oracle (см. ниже).
  console.log("\n[2/3] Deploying ConditionalTokens...");
  const ConditionalTokens = await ethers.getContractFactory("ConditionalTokens");
  const ctf = await ConditionalTokens.deploy(usdcAddress, admin, admin);
  await ctf.waitForDeployment();
  const ctfAddress = await ctf.getAddress();
  console.log("ConditionalTokens:", ctfAddress);

  // 3. CTFExchange
  console.log("\n[3/3] Deploying CTFExchange...");
  const CTFExchange = await ethers.getContractFactory("CTFExchange");
  const exchange = await CTFExchange.deploy(ctfAddress, usdcAddress, admin, operator, feeReceiver);
  await exchange.waitForDeployment();
  const exchangeAddress = await exchange.getAddress();
  console.log("CTFExchange:", exchangeAddress);

  // 4. Связываем CTF с Exchange (admin operation)
  // Контракт защищён таймлоком EXCHANGE_TIMELOCK = 24h. На локалке (hardhat,
  // chainId 31337) пропускаем таймлок через evm_increaseTime. На сетях с настоящим
  // временем deployer должен вызвать applyExchange() через сутки вручную.
  if (deployer.address.toLowerCase() === admin.toLowerCase()) {
    console.log("\n[Post-deploy] proposeExchange...");
    const tx = await ctf.proposeExchange(exchangeAddress);
    await tx.wait();

    const isLocal = chainId === 31337 || chainId === 1337;
    if (isLocal) {
      console.log("[Post-deploy] Local chain, skipping 24h timelock via evm_increaseTime...");
      await network.provider.send("evm_increaseTime", [24 * 60 * 60 + 1]);
      await network.provider.send("evm_mine", []);
      const tx2 = await ctf.applyExchange();
      await tx2.wait();
      console.log("CTF.exchange set to", exchangeAddress);
      // ВНИМАНИЕ: после evm_increaseTime block.timestamp сдвинут на +24h вперёд.
      // Боты должны использовать on-chain time (block.timestamp) при подписи
      // ордеров — иначе их expiration сразу окажется в прошлом и fillOrder
      // revert'ит OrderExpired(). См. clob_client.now_ts() который читает
      // последний блок через web3.
    } else {
      console.log("\n[!] proposeExchange отправлен. Через 24 часа вызовите applyExchange():");
      console.log(`   ConditionalTokens(${ctfAddress}).applyExchange()`);
    }
  } else {
    console.log("\n[!] Admin не deployer, выполните вручную:");
    console.log(`   ConditionalTokens(${ctfAddress}).proposeExchange(${exchangeAddress})`);
    console.log(`   ... подождать 24h ...`);
    console.log(`   ConditionalTokens(${ctfAddress}).applyExchange()`);
  }

  // 5. Сохраняем deployment info
  const deploymentInfo: DeploymentInfo = {
    network: network.name,
    chainId,
    timestamp: Date.now(),
    contracts: {
      ConditionalTokens: ctfAddress,
      CTFExchange: exchangeAddress,
      USDC: usdcAddress,
    },
    config: { admin, operator, feeReceiver },
  };

  const deploymentsDir = path.join(__dirname, "..", "deployments");
  if (!fs.existsSync(deploymentsDir)) {
    fs.mkdirSync(deploymentsDir, { recursive: true });
  }
  const filename = path.join(deploymentsDir, `${network.name}.json`);
  fs.writeFileSync(filename, JSON.stringify(deploymentInfo, null, 2));

  console.log("\n" + "=".repeat(60));
  console.log("Deployment complete");
  console.log("=".repeat(60));
  console.log("Saved to", filename);
  console.log("\nNext steps:");
  console.log("  1. npm run export-abi    # экспортирует ABI в backend/");
  console.log("  2. Запустить backend с заполненным .env");
}

main()
  .then(() => process.exit(0))
  .catch((err) => {
    console.error(err);
    process.exit(1);
  });

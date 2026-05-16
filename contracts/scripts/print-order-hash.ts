/**
 * Генерирует JSON с эталонным хешем Order, чтобы Python мог сверить.
 *
 * npx hardhat run scripts/print-order-hash.ts --network hardhat
 */
import { ethers } from "hardhat";

async function main(): Promise<void> {
  const [admin, operator, feeReceiver] = await ethers.getSigners();
  const USDC = await ethers.getContractFactory("MockUSDC");
  const usdc = await USDC.deploy();
  const CT = await ethers.getContractFactory("ConditionalTokens");
  const ctf = await CT.deploy(await usdc.getAddress(), admin.address);
  const Ex = await ethers.getContractFactory("CTFExchange");
  const exchange = await Ex.deploy(
    await ctf.getAddress(),
    await usdc.getAddress(),
    admin.address,
    operator.address,
    feeReceiver.address
  );
  const exAddr = await exchange.getAddress();
  const chainId = Number((await ethers.provider.getNetwork()).chainId);

  const order = {
    salt: 12345n,
    maker: "0x14791697260E4c9A71f18484C9f997B308e59325",
    tokenId: ethers.getBigInt("0x" + "ab".repeat(32)),
    makerAmount: 100_000_000n,
    takerAmount: 200_000_000n,
    side: 0,
    expiration: 2_000_000_000n,
    nonce: 0n,
    signature: "0x",
  };

  const hash = await exchange.hashOrder(order);

  console.log(JSON.stringify({
    exchange_address: exAddr,
    chain_id: chainId,
    order: {
      salt: order.salt.toString(),
      maker: order.maker,
      token_id: "0x" + "ab".repeat(32),
      maker_amount: order.makerAmount.toString(),
      taker_amount: order.takerAmount.toString(),
      side: order.side,
      expiration: order.expiration.toString(),
      nonce: order.nonce.toString(),
    },
    hash,
  }, null, 2));
}

main().then(() => process.exit(0)).catch((e) => { console.error(e); process.exit(1); });

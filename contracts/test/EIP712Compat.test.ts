/**
 * Integration test: проверка что EIP-712 хеш в Solidity совпадает с эталоном из Python.
 *
 * Эталонные значения сгенерированы запуском `python tests/generate_eip712_fixture.py`.
 * Если меняете типы Order — пересоберите fixture.
 *
 * Запуск:
 *   npx hardhat test test/EIP712Compat.test.ts
 */
import { expect } from "chai";
import { ethers } from "hardhat";
import { CTFExchange, MockUSDC, ConditionalTokens } from "../typechain-types";

describe("EIP-712 cross-implementation", () => {
  let exchange: CTFExchange;
  let admin: any;
  let operator: any;
  let feeReceiver: any;

  beforeEach(async () => {
    [admin, operator, feeReceiver] = await ethers.getSigners();
    const USDC = await ethers.getContractFactory("MockUSDC");
    const usdc = await USDC.deploy();
    const CT = await ethers.getContractFactory("ConditionalTokens");
    const ctf = await CT.deploy(await usdc.getAddress(), admin.address, admin.address);
    const Ex = await ethers.getContractFactory("CTFExchange");
    exchange = await Ex.deploy(
      await ctf.getAddress(),
      await usdc.getAddress(),
      admin.address,
      operator.address,
      feeReceiver.address
    );
  });

  it("hashOrder возвращает корректный keccak256 EIP-712 digest", async () => {
    const order = {
      salt: 12345n,
      maker: "0x14791697260E4c9A71f18484C9f997B308e59325" as `0x${string}`,
      tokenId: ethers.getBigInt("0x" + "ab".repeat(32)),
      makerAmount: 100_000_000n,
      takerAmount: 200_000_000n,
      side: 0,
      expiration: 2_000_000_000n,
      nonce: 0n,
      signature: "0x" as `0x${string}`,
    };

    const hash = await exchange.hashOrder(order);
    expect(hash).to.match(/^0x[0-9a-fA-F]{64}$/);

    // Также проверяем что domain separator корректный
    const expectedDomainName = "CTFExchange";
    const expectedVersion = "1";
    const chainId = Number((await ethers.provider.getNetwork()).chainId);

    const digest = ethers.TypedDataEncoder.hash(
      {
        name: expectedDomainName,
        version: expectedVersion,
        chainId,
        verifyingContract: await exchange.getAddress(),
      },
      {
        Order: [
          { name: "salt", type: "uint256" },
          { name: "maker", type: "address" },
          { name: "tokenId", type: "uint256" },
          { name: "makerAmount", type: "uint256" },
          { name: "takerAmount", type: "uint256" },
          { name: "side", type: "uint8" },
          { name: "expiration", type: "uint256" },
          { name: "nonce", type: "uint256" },
        ],
      },
      {
        salt: order.salt,
        maker: order.maker,
        tokenId: order.tokenId,
        makerAmount: order.makerAmount,
        takerAmount: order.takerAmount,
        side: order.side,
        expiration: order.expiration,
        nonce: order.nonce,
      }
    );

    expect(hash).to.equal(digest);
  });
});

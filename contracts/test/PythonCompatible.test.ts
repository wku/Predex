/**
 * Python-Solidity cross-check.
 *
 * Generate signature in Python:
 *   cd backend
 *   python tests/sign_for_solidity.py
 *
 * Затем подставить полученные значения сюда.
 */
import { expect } from "chai";
import { ethers } from "hardhat";
import { time } from "@nomicfoundation/hardhat-network-helpers";
import { CTFExchange, ConditionalTokens, MockUSDC } from "../typechain-types";

describe("Python-signed order verification", () => {
  let exchange: CTFExchange;
  let ctf: ConditionalTokens;
  let usdc: MockUSDC;
  let admin: any;
  let operator: any;
  let feeReceiver: any;
  let alice: any;

  beforeEach(async () => {
    [admin, operator, feeReceiver, alice] = await ethers.getSigners();
    const USDC = await ethers.getContractFactory("MockUSDC");
    usdc = await USDC.deploy();
    const CT = await ethers.getContractFactory("ConditionalTokens");
    ctf = await CT.deploy(await usdc.getAddress(), admin.address, admin.address);
    const Ex = await ethers.getContractFactory("CTFExchange");
    exchange = await Ex.deploy(
      await ctf.getAddress(),
      await usdc.getAddress(),
      admin.address,
      operator.address,
      feeReceiver.address
    );
  });

  it("Solidity recover() возвращает правильный signer", async () => {
    // Подпишем в JS, потом проверим через recover внутри isValidOrder
    const order = {
      salt: 99999n,
      maker: alice.address,
      tokenId: 1n,
      makerAmount: 100_000_000n,
      takerAmount: 200_000_000n,
      side: 0,
      expiration: BigInt((await time.latest()) + 30 * 86400),
      nonce: 0n,
    };

    const sig = await alice.signTypedData(
      {
        name: "CTFExchange",
        version: "1",
        chainId: Number((await ethers.provider.getNetwork()).chainId),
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
      order
    );

    const [valid, reason] = await exchange.isValidOrder({ ...order, signature: sig });
    expect(valid).to.be.true;
    expect(reason).to.equal("");
  });
});

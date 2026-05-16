import { expect } from "chai";
import { ethers } from "hardhat";
import { time } from "@nomicfoundation/hardhat-network-helpers";
import { HardhatEthersSigner } from "@nomicfoundation/hardhat-ethers/signers";
import { CTFExchange, ConditionalTokens, MockUSDC } from "../typechain-types";

// EIP-712 типы под Order
const ORDER_TYPES = {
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
};

enum Side {
  BUY = 0,
  SELL = 1,
}

async function signOrder(signer: HardhatEthersSigner, exchange: CTFExchange, order: any): Promise<string> {
  const domain = {
    name: "CTFExchange",
    version: "1",
    chainId: Number((await ethers.provider.getNetwork()).chainId),
    verifyingContract: await exchange.getAddress(),
  };
  return await signer.signTypedData(domain, ORDER_TYPES, order);
}

describe("CTFExchange", () => {
  let ctf: ConditionalTokens;
  let exchange: CTFExchange;
  let usdc: MockUSDC;
  let owner: HardhatEthersSigner;
  let admin: HardhatEthersSigner;
  let operator: HardhatEthersSigner;
  let oracle: HardhatEthersSigner;
  let feeReceiver: HardhatEthersSigner;
  let alice: HardhatEthersSigner;
  let bob: HardhatEthersSigner;

  let conditionId: string;
  let yesTokenId: bigint;
  let noTokenId: bigint;

  beforeEach(async () => {
    [owner, admin, operator, oracle, feeReceiver, alice, bob] = await ethers.getSigners();

    const USDCFactory = await ethers.getContractFactory("MockUSDC");
    usdc = await USDCFactory.deploy();

    const CTFFactory = await ethers.getContractFactory("ConditionalTokens");
    ctf = await CTFFactory.deploy(await usdc.getAddress(), admin.address, oracle.address);

    const ExFactory = await ethers.getContractFactory("CTFExchange");
    exchange = await ExFactory.deploy(
      await ctf.getAddress(),
      await usdc.getAddress(),
      admin.address,
      operator.address,
      feeReceiver.address
    );

    await ctf.connect(admin).proposeExchange(await exchange.getAddress());
    await time.increase(24 * 60 * 60 + 1);
    await ctf.applyExchange();

    const questionId = ethers.zeroPadValue("0x01", 32);
    const tx = await ctf.connect(admin).prepareCondition(oracle.address, questionId);
    const receipt = await tx.wait();
    const log = receipt!.logs.find((l) => {
      try {
        return ctf.interface.parseLog({ topics: [...l.topics], data: l.data })?.name === "ConditionPrepared";
      } catch {
        return false;
      }
    });
    conditionId = ctf.interface.parseLog({ topics: [...log!.topics], data: log!.data })!.args.conditionId;
    yesTokenId = BigInt(await ctf.getPositionId(conditionId, 0));
    noTokenId = BigInt(await ctf.getPositionId(conditionId, 1));

    // Fund traders
    await usdc.mint(alice.address, ethers.parseUnits("10000", 6));
    await usdc.mint(bob.address, ethers.parseUnits("10000", 6));
    await usdc.connect(alice).approve(await ctf.getAddress(), ethers.MaxUint256);
    await usdc.connect(bob).approve(await ctf.getAddress(), ethers.MaxUint256);
    await usdc.connect(alice).approve(await exchange.getAddress(), ethers.MaxUint256);
    await usdc.connect(bob).approve(await exchange.getAddress(), ethers.MaxUint256);
  });

  function makeOrder(
    maker: string,
    tokenId: bigint,
    makerAmount: bigint,
    takerAmount: bigint,
    side: Side,
    nonce = 0n,
    salt: bigint = BigInt(Math.floor(Math.random() * 1e18))
  ): any {
    return {
      salt,
      maker,
      tokenId,
      makerAmount,
      takerAmount,
      side,
      expiration: BigInt(Math.floor(Date.now() / 1000) + 365 * 86400),
      nonce,
    };
  }

  describe("NORMAL fill", () => {
    it("Alice SELL 100 YES @ 0.6, Bob BUY 100 YES @ 0.6", async () => {
      // Alice имеет YES после split
      await ctf.connect(alice).splitPosition(conditionId, ethers.parseUnits("100", 6));

      // Orders
      const aliceOrder = makeOrder(
        alice.address,
        yesTokenId,
        ethers.parseUnits("100", 6), // отдаёт 100 YES
        ethers.parseUnits("60", 6), // хочет 60 USDC
        Side.SELL
      );
      const aliceSig = await signOrder(alice, exchange, aliceOrder);

      const bobOrder = makeOrder(
        bob.address,
        yesTokenId,
        ethers.parseUnits("60", 6), // отдаёт 60 USDC
        ethers.parseUnits("100", 6), // хочет 100 YES
        Side.BUY
      );
      const bobSig = await signOrder(bob, exchange, bobOrder);

      const aliceOrderFull = { ...aliceOrder, signature: aliceSig };
      const bobOrderFull = { ...bobOrder, signature: bobSig };

      const bobUsdcBefore = await usdc.balanceOf(bob.address);
      const aliceUsdcBefore = await usdc.balanceOf(alice.address);

      await exchange
        .connect(operator)
        .fillOrder(aliceOrderFull, bobOrderFull, ethers.parseUnits("100", 6), 0, 0);

      // Bob получил 100 YES
      expect(await ctf.balanceOf(bob.address, ethers.toBeHex(yesTokenId, 32))).to.equal(
        ethers.parseUnits("100", 6)
      );
      // Bob заплатил 60 USDC, Alice получила 60 USDC
      expect(await usdc.balanceOf(bob.address)).to.equal(bobUsdcBefore - ethers.parseUnits("60", 6));
      expect(await usdc.balanceOf(alice.address)).to.equal(aliceUsdcBefore + ethers.parseUnits("60", 6));
    });

    it("берёт fee с taker", async () => {
      await ctf.connect(alice).splitPosition(conditionId, ethers.parseUnits("100", 6));

      const aliceOrder = makeOrder(alice.address, yesTokenId,
        ethers.parseUnits("100", 6), ethers.parseUnits("60", 6), Side.SELL);
      const bobOrder = makeOrder(bob.address, yesTokenId,
        ethers.parseUnits("60", 6), ethers.parseUnits("100", 6), Side.BUY);

      const aliceFull = { ...aliceOrder, signature: await signOrder(alice, exchange, aliceOrder) };
      const bobFull = { ...bobOrder, signature: await signOrder(bob, exchange, bobOrder) };

      // 50 bps = 0.5% от 60 USDC = 0.3 USDC
      await exchange.connect(operator).fillOrder(aliceFull, bobFull, ethers.parseUnits("100", 6), 0, 50);

      const expectedFee = (ethers.parseUnits("60", 6) * 50n) / 10000n;
      expect(await usdc.balanceOf(feeReceiver.address)).to.equal(expectedFee);
    });

    it("revert если истёк", async () => {
      const aliceOrder = makeOrder(alice.address, yesTokenId,
        ethers.parseUnits("100", 6), ethers.parseUnits("60", 6), Side.SELL);
      aliceOrder.expiration = 1n; // в прошлом

      const bobOrder = makeOrder(bob.address, yesTokenId,
        ethers.parseUnits("60", 6), ethers.parseUnits("100", 6), Side.BUY);

      const aliceFull = { ...aliceOrder, signature: await signOrder(alice, exchange, aliceOrder) };
      const bobFull = { ...bobOrder, signature: await signOrder(bob, exchange, bobOrder) };

      await expect(
        exchange.connect(operator).fillOrder(aliceFull, bobFull, ethers.parseUnits("100", 6), 0, 0)
      ).to.be.revertedWithCustomError(exchange, "OrderExpired");
    });

    it("revert если подпись не от maker", async () => {
      await ctf.connect(alice).splitPosition(conditionId, ethers.parseUnits("100", 6));

      const aliceOrder = makeOrder(alice.address, yesTokenId,
        ethers.parseUnits("100", 6), ethers.parseUnits("60", 6), Side.SELL);
      // Подписываем Bob-ом, но maker = alice
      const wrongSig = await signOrder(bob, exchange, aliceOrder);

      const bobOrder = makeOrder(bob.address, yesTokenId,
        ethers.parseUnits("60", 6), ethers.parseUnits("100", 6), Side.BUY);

      const aliceFull = { ...aliceOrder, signature: wrongSig };
      const bobFull = { ...bobOrder, signature: await signOrder(bob, exchange, bobOrder) };

      await expect(
        exchange.connect(operator).fillOrder(aliceFull, bobFull, ethers.parseUnits("100", 6), 0, 0)
      ).to.be.revertedWithCustomError(exchange, "InvalidSignature");
    });

    it("cancelOrder работает", async () => {
      const aliceOrder = makeOrder(alice.address, yesTokenId,
        ethers.parseUnits("100", 6), ethers.parseUnits("60", 6), Side.SELL);
      const aliceFull = { ...aliceOrder, signature: await signOrder(alice, exchange, aliceOrder) };

      await exchange.connect(alice).cancelOrder(aliceFull);

      const orderHash = await exchange.hashOrder(aliceFull);
      expect(await exchange.cancelled(orderHash)).to.be.true;
    });

    it("incrementNonce делает старые ордера invalid", async () => {
      await ctf.connect(alice).splitPosition(conditionId, ethers.parseUnits("100", 6));

      const aliceOrder = makeOrder(alice.address, yesTokenId,
        ethers.parseUnits("100", 6), ethers.parseUnits("60", 6), Side.SELL, 0n);
      const bobOrder = makeOrder(bob.address, yesTokenId,
        ethers.parseUnits("60", 6), ethers.parseUnits("100", 6), Side.BUY);

      const aliceFull = { ...aliceOrder, signature: await signOrder(alice, exchange, aliceOrder) };
      const bobFull = { ...bobOrder, signature: await signOrder(bob, exchange, bobOrder) };

      await exchange.connect(alice).incrementNonce();

      await expect(
        exchange.connect(operator).fillOrder(aliceFull, bobFull, ethers.parseUnits("100", 6), 0, 0)
      ).to.be.revertedWithCustomError(exchange, "InvalidNonce");
    });
  });

  describe("MINT fill", () => {
    it("два BUY на YES и NO минтят через split", async () => {
      // Alice хочет BUY 100 YES @ 0.3, Bob хочет BUY 100 NO @ 0.7
      // Сумма цен = 1.0 USDC = достаточно для split
      const aliceOrder = makeOrder(alice.address, yesTokenId,
        ethers.parseUnits("30", 6), ethers.parseUnits("100", 6), Side.BUY);
      const bobOrder = makeOrder(bob.address, noTokenId,
        ethers.parseUnits("70", 6), ethers.parseUnits("100", 6), Side.BUY);

      const aliceFull = { ...aliceOrder, signature: await signOrder(alice, exchange, aliceOrder) };
      const bobFull = { ...bobOrder, signature: await signOrder(bob, exchange, bobOrder) };

      await exchange
        .connect(operator)
        .fillOrderMint(aliceFull, bobFull, conditionId, ethers.parseUnits("100", 6), 0, 0);

      expect(await ctf.balanceOf(alice.address, ethers.toBeHex(yesTokenId, 32))).to.equal(
        ethers.parseUnits("100", 6)
      );
      expect(await ctf.balanceOf(bob.address, ethers.toBeHex(noTokenId, 32))).to.equal(
        ethers.parseUnits("100", 6)
      );
    });

    it("revert если sum prices не ровно 1.0", async () => {
      // Сумма 0.3 + 0.6 = 0.9 — недостаточно для split
      const aliceOrder = makeOrder(alice.address, yesTokenId,
        ethers.parseUnits("30", 6), ethers.parseUnits("100", 6), Side.BUY);
      const bobOrder = makeOrder(bob.address, noTokenId,
        ethers.parseUnits("60", 6), ethers.parseUnits("100", 6), Side.BUY);

      const aliceFull = { ...aliceOrder, signature: await signOrder(alice, exchange, aliceOrder) };
      const bobFull = { ...bobOrder, signature: await signOrder(bob, exchange, bobOrder) };

      await expect(
        exchange.connect(operator).fillOrderMint(aliceFull, bobFull, conditionId, ethers.parseUnits("100", 6), 0, 0)
      ).to.be.revertedWithCustomError(exchange, "CrossingFailed");
    });

    it("revert если sum prices > 1.0 (раньше излишек шёл buyer1)", async () => {
      // Сумма 0.4 + 0.7 = 1.1 — теперь revert (раньше было ок с surplus refund)
      const aliceOrder = makeOrder(alice.address, yesTokenId,
        ethers.parseUnits("40", 6), ethers.parseUnits("100", 6), Side.BUY);
      const bobOrder = makeOrder(bob.address, noTokenId,
        ethers.parseUnits("70", 6), ethers.parseUnits("100", 6), Side.BUY);

      const aliceFull = { ...aliceOrder, signature: await signOrder(alice, exchange, aliceOrder) };
      const bobFull = { ...bobOrder, signature: await signOrder(bob, exchange, bobOrder) };

      await expect(
        exchange.connect(operator).fillOrderMint(aliceFull, bobFull, conditionId, ethers.parseUnits("100", 6), 0, 0)
      ).to.be.revertedWithCustomError(exchange, "CrossingFailed");
    });
  });

  describe("MERGE fill", () => {
    it("два SELL на YES и NO мерджат в USDC", async () => {
      // Сначала оба split
      await ctf.connect(alice).splitPosition(conditionId, ethers.parseUnits("100", 6));
      await ctf.connect(bob).splitPosition(conditionId, ethers.parseUnits("100", 6));

      // Alice продаёт 100 YES @ 0.35, Bob продаёт 100 NO @ 0.65
      const aliceOrder = makeOrder(alice.address, yesTokenId,
        ethers.parseUnits("100", 6), ethers.parseUnits("35", 6), Side.SELL);
      const bobOrder = makeOrder(bob.address, noTokenId,
        ethers.parseUnits("100", 6), ethers.parseUnits("65", 6), Side.SELL);

      const aliceFull = { ...aliceOrder, signature: await signOrder(alice, exchange, aliceOrder) };
      const bobFull = { ...bobOrder, signature: await signOrder(bob, exchange, bobOrder) };

      const aliceUsdcBefore = await usdc.balanceOf(alice.address);
      const bobUsdcBefore = await usdc.balanceOf(bob.address);

      await exchange
        .connect(operator)
        .fillOrderMerge(aliceFull, bobFull, conditionId, ethers.parseUnits("100", 6), 0, 0);

      // Alice получает 35 USDC, Bob — 65 USDC
      expect(await usdc.balanceOf(alice.address)).to.equal(aliceUsdcBefore + ethers.parseUnits("35", 6));
      expect(await usdc.balanceOf(bob.address)).to.equal(bobUsdcBefore + ethers.parseUnits("65", 6));
    });

    it("revert если sum prices < 1.0", async () => {
      await ctf.connect(alice).splitPosition(conditionId, ethers.parseUnits("100", 6));
      await ctf.connect(bob).splitPosition(conditionId, ethers.parseUnits("100", 6));

      // 0.3 + 0.6 = 0.9 — sum < 1
      const aliceOrder = makeOrder(alice.address, yesTokenId,
        ethers.parseUnits("100", 6), ethers.parseUnits("30", 6), Side.SELL);
      const bobOrder = makeOrder(bob.address, noTokenId,
        ethers.parseUnits("100", 6), ethers.parseUnits("60", 6), Side.SELL);

      const aliceFull = { ...aliceOrder, signature: await signOrder(alice, exchange, aliceOrder) };
      const bobFull = { ...bobOrder, signature: await signOrder(bob, exchange, bobOrder) };

      await expect(
        exchange.connect(operator).fillOrderMerge(aliceFull, bobFull, conditionId, ethers.parseUnits("100", 6), 0, 0)
      ).to.be.revertedWithCustomError(exchange, "CrossingFailed");
    });
  });

  describe("admin", () => {
    it("admin может поставить на паузу", async () => {
      await exchange.connect(admin).pause();
      expect(await exchange.paused()).to.be.true;
    });

    it("non-admin не может", async () => {
      await expect(exchange.connect(alice).pause()).to.be.reverted;
    });

    it("setMaxFeeBps выше лимита revert", async () => {
      await expect(exchange.connect(admin).setMaxFeeBps(1000)).to.be.revertedWithCustomError(
        exchange,
        "FeeTooHigh"
      );
    });
  });
});

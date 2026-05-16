/**
 * End-to-end workflow тест.
 *
 * Проверяем полный жизненный цикл рынка
 * 1. Admin создаёт condition
 * 2. Alice депонирует и делает split (получает YES+NO)
 * 3. Alice размещает SELL YES @ 0.6, Bob — BUY YES @ 0.6 → NORMAL match
 * 4. Charlie BUY YES @ 0.3, David BUY NO @ 0.7 → MINT match
 * 5. Charlie SELL YES @ 0.4, David SELL NO @ 0.6 → MERGE match
 * 6. Alice cancel один из своих ордеров
 * 7. Bob incrementNonce — все его старые ордера становятся invalid
 * 8. Admin резолвит condition (YES wins)
 * 9. Победители вызывают redeem
 * 10. Проверяем что все балансы консистентны (сумма USDC сохранена)
 */
import { expect } from "chai";
import { ethers } from "hardhat";
import { time } from "@nomicfoundation/hardhat-network-helpers";
import { HardhatEthersSigner } from "@nomicfoundation/hardhat-ethers/signers";
import { CTFExchange, ConditionalTokens, MockUSDC } from "../typechain-types";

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

enum Side { BUY = 0, SELL = 1 }

describe("End-to-End Workflow", () => {
  let ctf: ConditionalTokens;
  let exchange: CTFExchange;
  let usdc: MockUSDC;
  let admin: HardhatEthersSigner;
  let operator: HardhatEthersSigner;
  let oracle: HardhatEthersSigner;
  let feeReceiver: HardhatEthersSigner;
  let alice: HardhatEthersSigner;
  let bob: HardhatEthersSigner;
  let charlie: HardhatEthersSigner;
  let david: HardhatEthersSigner;

  let conditionId: string;
  let yesTokenId: bigint;
  let noTokenId: bigint;

  async function signOrder(signer: HardhatEthersSigner, order: any): Promise<string> {
    return await signer.signTypedData(
      {
        name: "CTFExchange",
        version: "1",
        chainId: Number((await ethers.provider.getNetwork()).chainId),
        verifyingContract: await exchange.getAddress(),
      },
      ORDER_TYPES,
      order
    );
  }

  function makeOrder(
    maker: string,
    tokenId: bigint,
    makerAmount: bigint,
    takerAmount: bigint,
    side: Side,
    nonce: bigint = 0n
  ): any {
    return {
      salt: BigInt(Math.floor(Math.random() * 1e18)),
      maker,
      tokenId,
      makerAmount,
      takerAmount,
      side,
      expiration: BigInt(Math.floor(Date.now() / 1000) + 365 * 86400),
      nonce,
    };
  }

  before(async () => {
    [admin, operator, oracle, feeReceiver, alice, bob, charlie, david] = await ethers.getSigners();

    const USDC = await ethers.getContractFactory("MockUSDC");
    usdc = await USDC.deploy();
    const CT = await ethers.getContractFactory("ConditionalTokens");
    ctf = await CT.deploy(await usdc.getAddress(), admin.address, oracle.address);
    const Ex = await ethers.getContractFactory("CTFExchange");
    exchange = await Ex.deploy(
      await ctf.getAddress(),
      await usdc.getAddress(),
      admin.address,
      operator.address,
      feeReceiver.address
    );

    await ctf.connect(admin).proposeExchange(await exchange.getAddress());
    await time.increase(24 * 60 * 60 + 1);
    await ctf.applyExchange();

    // Создаём condition
    const questionId = ethers.zeroPadValue("0x01", 32);
    const tx = await ctf.connect(admin).prepareCondition(oracle.address, questionId);
    const receipt = await tx.wait();
    const log = receipt!.logs.find((l) => {
      try {
        return ctf.interface.parseLog({ topics: [...l.topics], data: l.data })?.name === "ConditionPrepared";
      } catch { return false; }
    });
    conditionId = ctf.interface.parseLog({ topics: [...log!.topics], data: log!.data })!.args.conditionId;
    yesTokenId = BigInt(await ctf.getPositionId(conditionId, 0));
    noTokenId = BigInt(await ctf.getPositionId(conditionId, 1));

    // Фондируем всех
    const fundAmount = ethers.parseUnits("10000", 6);
    for (const user of [alice, bob, charlie, david]) {
      await usdc.mint(user.address, fundAmount);
      await usdc.connect(user).approve(await ctf.getAddress(), ethers.MaxUint256);
      await usdc.connect(user).approve(await exchange.getAddress(), ethers.MaxUint256);
    }
  });

  it("Step 1-2: Alice splits, имеет YES+NO позиции", async () => {
    await ctf.connect(alice).splitPosition(conditionId, ethers.parseUnits("100", 6));
    expect(await ctf.balanceOf(alice.address, ethers.toBeHex(yesTokenId, 32))).to.equal(
      ethers.parseUnits("100", 6)
    );
    expect(await ctf.balanceOf(alice.address, ethers.toBeHex(noTokenId, 32))).to.equal(
      ethers.parseUnits("100", 6)
    );
  });

  it("Step 3: NORMAL match — Alice SELL 50 YES @ 0.6, Bob BUY", async () => {
    const aliceUsdcBefore = await usdc.balanceOf(alice.address);
    const bobUsdcBefore = await usdc.balanceOf(bob.address);

    const aliceOrder = makeOrder(alice.address, yesTokenId,
      ethers.parseUnits("50", 6), ethers.parseUnits("30", 6), Side.SELL);
    const bobOrder = makeOrder(bob.address, yesTokenId,
      ethers.parseUnits("30", 6), ethers.parseUnits("50", 6), Side.BUY);

    const aliceFull = { ...aliceOrder, signature: await signOrder(alice, aliceOrder) };
    const bobFull = { ...bobOrder, signature: await signOrder(bob, bobOrder) };

    await exchange.connect(operator).fillOrder(
      aliceFull, bobFull, ethers.parseUnits("50", 6), 0, 0
    );

    // Bob получил 50 YES, Alice — 30 USDC
    expect(await ctf.balanceOf(bob.address, ethers.toBeHex(yesTokenId, 32))).to.equal(
      ethers.parseUnits("50", 6)
    );
    expect(await usdc.balanceOf(alice.address)).to.equal(aliceUsdcBefore + ethers.parseUnits("30", 6));
    expect(await usdc.balanceOf(bob.address)).to.equal(bobUsdcBefore - ethers.parseUnits("30", 6));
  });

  it("Step 4: MINT match — Charlie BUY YES @ 0.3, David BUY NO @ 0.7", async () => {
    const charlieOrder = makeOrder(charlie.address, yesTokenId,
      ethers.parseUnits("30", 6), ethers.parseUnits("100", 6), Side.BUY);
    const davidOrder = makeOrder(david.address, noTokenId,
      ethers.parseUnits("70", 6), ethers.parseUnits("100", 6), Side.BUY);

    const charlieFull = { ...charlieOrder, signature: await signOrder(charlie, charlieOrder) };
    const davidFull = { ...davidOrder, signature: await signOrder(david, davidOrder) };

    await exchange.connect(operator).fillOrderMint(
      charlieFull, davidFull, conditionId, ethers.parseUnits("100", 6), 0, 0
    );

    expect(await ctf.balanceOf(charlie.address, ethers.toBeHex(yesTokenId, 32))).to.equal(
      ethers.parseUnits("100", 6)
    );
    expect(await ctf.balanceOf(david.address, ethers.toBeHex(noTokenId, 32))).to.equal(
      ethers.parseUnits("100", 6)
    );
  });

  it("Step 5: MERGE match — Charlie SELL YES @ 0.4, David SELL NO @ 0.6", async () => {
    // Charlie имеет 100 YES, David имеет 100 NO
    const charlieOrder = makeOrder(charlie.address, yesTokenId,
      ethers.parseUnits("100", 6), ethers.parseUnits("40", 6), Side.SELL);
    const davidOrder = makeOrder(david.address, noTokenId,
      ethers.parseUnits("100", 6), ethers.parseUnits("60", 6), Side.SELL);

    const charlieFull = { ...charlieOrder, signature: await signOrder(charlie, charlieOrder) };
    const davidFull = { ...davidOrder, signature: await signOrder(david, davidOrder) };

    const charlieUsdcBefore = await usdc.balanceOf(charlie.address);
    const davidUsdcBefore = await usdc.balanceOf(david.address);

    await exchange.connect(operator).fillOrderMerge(
      charlieFull, davidFull, conditionId, ethers.parseUnits("100", 6), 0, 0
    );

    expect(await usdc.balanceOf(charlie.address)).to.equal(charlieUsdcBefore + ethers.parseUnits("40", 6));
    expect(await usdc.balanceOf(david.address)).to.equal(davidUsdcBefore + ethers.parseUnits("60", 6));
  });

  it("Step 6: Cancel ордера on-chain", async () => {
    const order = makeOrder(alice.address, yesTokenId,
      ethers.parseUnits("10", 6), ethers.parseUnits("5", 6), Side.SELL);
    const full = { ...order, signature: await signOrder(alice, order) };

    await exchange.connect(alice).cancelOrder(full);
    const hash = await exchange.hashOrder(full);
    expect(await exchange.cancelled(hash)).to.be.true;

    // Попытка использовать после cancel — revert
    const bobOrder = makeOrder(bob.address, yesTokenId,
      ethers.parseUnits("5", 6), ethers.parseUnits("10", 6), Side.BUY);
    const bobFull = { ...bobOrder, signature: await signOrder(bob, bobOrder) };
    await expect(
      exchange.connect(operator).fillOrder(full, bobFull, ethers.parseUnits("10", 6), 0, 0)
    ).to.be.revertedWithCustomError(exchange, "OrderCancelled");
  });

  it("Step 7: incrementNonce инвалидирует все старые ордера Alice", async () => {
    const oldNonce = await exchange.nonces(alice.address);
    const order = makeOrder(alice.address, yesTokenId,
      ethers.parseUnits("10", 6), ethers.parseUnits("5", 6), Side.SELL, oldNonce);
    const full = { ...order, signature: await signOrder(alice, order) };

    await exchange.connect(alice).incrementNonce();
    expect(await exchange.nonces(alice.address)).to.equal(oldNonce + 1n);

    // Старый ордер не пройдёт — InvalidNonce
    const bobOrder = makeOrder(bob.address, yesTokenId,
      ethers.parseUnits("5", 6), ethers.parseUnits("10", 6), Side.BUY);
    const bobFull = { ...bobOrder, signature: await signOrder(bob, bobOrder) };

    await expect(
      exchange.connect(operator).fillOrder(full, bobFull, ethers.parseUnits("10", 6), 0, 0)
    ).to.be.revertedWithCustomError(exchange, "InvalidNonce");
  });

  it("Step 8-9: Резолюция и redeem", async () => {
    // Oracle резолвит: YES wins
    await ctf.connect(oracle).reportPayout(conditionId, [1n, 0n]);

    // Bob имеет 50 YES → 50 USDC
    const bobUsdcBefore = await usdc.balanceOf(bob.address);
    await ctf.connect(bob).redeemPositions(conditionId, 0);
    expect(await usdc.balanceOf(bob.address)).to.equal(bobUsdcBefore + ethers.parseUnits("50", 6));

    // Alice имеет осталось 50 YES (split 100, продала 50)
    const aliceUsdcBefore = await usdc.balanceOf(alice.address);
    await ctf.connect(alice).redeemPositions(conditionId, 0);
    expect(await usdc.balanceOf(alice.address)).to.equal(aliceUsdcBefore + ethers.parseUnits("50", 6));

    // Charlie имеет 0 YES (продал в MERGE), но имеет 0 NO
    // Charlie redeem пустого NO — InsufficientBalance
    await expect(
      ctf.connect(charlie).redeemPositions(conditionId, 1)
    ).to.be.revertedWithCustomError(ctf, "InsufficientBalance");

    // Alice имеет 50 NO (split 100, NO не двигались)
    const aliceUsdcBefore2 = await usdc.balanceOf(alice.address);
    await ctf.connect(alice).redeemPositions(conditionId, 1);
    // NO payout = 0, USDC не должен прийти
    expect(await usdc.balanceOf(alice.address)).to.equal(aliceUsdcBefore2);
  });

  it("Final: Total USDC supply сохраняется", async () => {
    const totalSupply = await usdc.totalSupply();
    let sum = 0n;
    for (const addr of [alice.address, bob.address, charlie.address, david.address,
                         feeReceiver.address, await ctf.getAddress(), await exchange.getAddress()]) {
      sum += await usdc.balanceOf(addr);
    }
    expect(sum).to.equal(totalSupply);
  });
});

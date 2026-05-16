import { expect } from "chai";
import { ethers } from "hardhat";
import { time } from "@nomicfoundation/hardhat-network-helpers";
import { HardhatEthersSigner } from "@nomicfoundation/hardhat-ethers/signers";
import { ConditionalTokens, MockUSDC } from "../typechain-types";

describe("ConditionalTokens", () => {
  let ctf: ConditionalTokens;
  let usdc: MockUSDC;
  let owner: HardhatEthersSigner;
  let oracle: HardhatEthersSigner;
  let alice: HardhatEthersSigner;
  let bob: HardhatEthersSigner;
  let exchange: HardhatEthersSigner;
  let conditionId: string;

  beforeEach(async () => {
    [owner, oracle, alice, bob, exchange] = await ethers.getSigners();

    const USDCFactory = await ethers.getContractFactory("MockUSDC");
    usdc = await USDCFactory.deploy();

    const CTFFactory = await ethers.getContractFactory("ConditionalTokens");
    ctf = await CTFFactory.deploy(await usdc.getAddress(), owner.address, oracle.address);

    await ctf.proposeExchange(exchange.address);
    await time.increase(24 * 60 * 60 + 1);
    await ctf.applyExchange();

    const questionId = ethers.zeroPadValue("0x01", 32);
    const tx = await ctf.prepareCondition(oracle.address, questionId);
    const receipt = await tx.wait();
    const event = receipt?.logs.find((log) => {
      try {
        return ctf.interface.parseLog({ topics: [...log.topics], data: log.data })?.name === "ConditionPrepared";
      } catch {
        return false;
      }
    });
    const parsed = ctf.interface.parseLog({ topics: [...event!.topics], data: event!.data });
    conditionId = parsed!.args.conditionId;

    await usdc.mint(alice.address, ethers.parseUnits("10000", 6));
    await usdc.mint(bob.address, ethers.parseUnits("10000", 6));
    await usdc.connect(alice).approve(await ctf.getAddress(), ethers.MaxUint256);
    await usdc.connect(bob).approve(await ctf.getAddress(), ethers.MaxUint256);
  });

  describe("split + merge", () => {
    it("позволяет split USDC в YES+NO", async () => {
      const amount = ethers.parseUnits("100", 6);
      await ctf.connect(alice).splitPosition(conditionId, amount);

      const yesId = await ctf.getPositionId(conditionId, 0);
      const noId = await ctf.getPositionId(conditionId, 1);

      expect(await ctf.balanceOf(alice.address, yesId)).to.equal(amount);
      expect(await ctf.balanceOf(alice.address, noId)).to.equal(amount);
      expect(await usdc.balanceOf(await ctf.getAddress())).to.equal(amount);
    });

    it("позволяет merge обратно", async () => {
      const amount = ethers.parseUnits("100", 6);
      await ctf.connect(alice).splitPosition(conditionId, amount);

      const balanceBefore = await usdc.balanceOf(alice.address);
      await ctf.connect(alice).mergePositions(conditionId, ethers.parseUnits("40", 6), alice.address);

      expect(await usdc.balanceOf(alice.address)).to.equal(balanceBefore + ethers.parseUnits("40", 6));
    });

    it("revert если merge без NO баланса", async () => {
      const amount = ethers.parseUnits("100", 6);
      await ctf.connect(alice).splitPosition(conditionId, amount);

      const yesId = await ctf.getPositionId(conditionId, 0);
      const noId = await ctf.getPositionId(conditionId, 1);
      // Alice отдаёт весь NO
      await ctf.connect(alice).safeTransferFrom(alice.address, bob.address, noId, amount);

      await expect(
        ctf.connect(alice).mergePositions(conditionId, amount, alice.address)
      ).to.be.revertedWithCustomError(ctf, "InsufficientBalance");
    });
  });

  describe("resolution + redeem", () => {
    it("oracle может зафиксировать payout", async () => {
      await ctf.connect(oracle).reportPayout(conditionId, [1n, 0n]);

      const condition = await ctf.getCondition(conditionId);
      expect(condition.resolved).to.be.true;
      expect(condition.yesPayout).to.equal(1n);
      expect(condition.noPayout).to.equal(0n);
    });

    it("не oracle не может зафиксировать payout", async () => {
      await expect(
        ctf.connect(alice).reportPayout(conditionId, [1n, 0n])
      ).to.be.revertedWithCustomError(ctf, "AccessControlUnauthorizedAccount");
    });

    it("revert если payouts не суммируются в 1", async () => {
      await expect(
        ctf.connect(oracle).reportPayout(conditionId, [1n, 1n])
      ).to.be.revertedWithCustomError(ctf, "InvalidPayout");
    });

    it("redeem winning side даёт collateral", async () => {
      const amount = ethers.parseUnits("100", 6);
      await ctf.connect(alice).splitPosition(conditionId, amount);
      await ctf.connect(oracle).reportPayout(conditionId, [1n, 0n]);

      const balanceBefore = await usdc.balanceOf(alice.address);
      await ctf.connect(alice).redeemPositions(conditionId, 0);

      expect(await usdc.balanceOf(alice.address)).to.equal(balanceBefore + amount);
    });

    it("redeem losing side даёт 0", async () => {
      const amount = ethers.parseUnits("100", 6);
      await ctf.connect(alice).splitPosition(conditionId, amount);
      await ctf.connect(oracle).reportPayout(conditionId, [1n, 0n]);

      const balanceBefore = await usdc.balanceOf(alice.address);
      await ctf.connect(alice).redeemPositions(conditionId, 1);

      expect(await usdc.balanceOf(alice.address)).to.equal(balanceBefore);
    });
  });

  describe("transfers", () => {
    it("exchange может трансферить без approve", async () => {
      const amount = ethers.parseUnits("100", 6);
      await ctf.connect(alice).splitPosition(conditionId, amount);
      const yesId = await ctf.getPositionId(conditionId, 0);

      await ctf.connect(exchange).safeTransferFrom(alice.address, bob.address, yesId, amount);
      expect(await ctf.balanceOf(bob.address, yesId)).to.equal(amount);
    });

    it("обычный user не может без approval", async () => {
      const amount = ethers.parseUnits("100", 6);
      await ctf.connect(alice).splitPosition(conditionId, amount);
      const yesId = await ctf.getPositionId(conditionId, 0);

      await expect(
        ctf.connect(bob).safeTransferFrom(alice.address, bob.address, yesId, amount)
      ).to.be.revertedWithCustomError(ctf, "NotAuthorized");
    });

    it("setApprovalForAll даёт доступ", async () => {
      const amount = ethers.parseUnits("100", 6);
      await ctf.connect(alice).splitPosition(conditionId, amount);
      const yesId = await ctf.getPositionId(conditionId, 0);

      await ctf.connect(alice).setApprovalForAll(bob.address, true);
      await ctf.connect(bob).safeTransferFrom(alice.address, bob.address, yesId, amount);
      expect(await ctf.balanceOf(bob.address, yesId)).to.equal(amount);
    });
  });
});

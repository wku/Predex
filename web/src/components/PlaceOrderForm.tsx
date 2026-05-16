import { useState, useEffect } from "react";
import { useAccount, useSignTypedData, useReadContract, useWriteContract } from "wagmi";
import { maxUint256 } from "viem";
import type { Market, Side } from "@/lib/api";
import { api } from "@/lib/api";
import { config, PRICE_SCALE, fmtUsdc, toUsdc } from "@/lib/config";
import { ORDER_DOMAIN, ORDER_TYPES, randomSalt, defaultExpiration, bigintToSafeNumber } from "@/lib/eip712";
import { erc20Abi, ctfAbi, exchangeAbi } from "@/lib/abi";

interface Props {
  market: Market;
  outcome: 0 | 1;
  prefillPrice?: number;
  prefillSide?: "BUY" | "SELL";
}

export function PlaceOrderForm({ market, outcome, prefillPrice, prefillSide }: Props) {
  const { address, isConnected } = useAccount();
  const { signTypedDataAsync } = useSignTypedData();
  const { writeContractAsync } = useWriteContract();

  const [side, setSide] = useState<"BUY" | "SELL">(prefillSide ?? "BUY");
  const [priceInput, setPriceInput] = useState("0.50");
  const [sizeInput, setSizeInput] = useState("10");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    if (prefillPrice) setPriceInput((prefillPrice / PRICE_SCALE).toFixed(2));
    if (prefillSide) setSide(prefillSide);
  }, [prefillPrice, prefillSide]);

  const tokenId = (outcome === 0 ? market.yes_token_id : market.no_token_id) as `0x${string}`;

  // Reads
  const { data: usdcBalance } = useReadContract({
    address: config.usdcAddress,
    abi: erc20Abi,
    functionName: "balanceOf",
    args: address ? [address] : undefined,
    query: { enabled: !!address, refetchInterval: 5000 },
  });

  const { data: usdcAllowance } = useReadContract({
    address: config.usdcAddress,
    abi: erc20Abi,
    functionName: "allowance",
    args: address ? [address, config.exchangeAddress] : undefined,
    query: { enabled: !!address, refetchInterval: 5000 },
  });

  const { data: positionBalance } = useReadContract({
    address: config.ctfAddress,
    abi: ctfAbi,
    functionName: "balanceOf",
    args: address ? [address, tokenId] : undefined,
    query: { enabled: !!address, refetchInterval: 5000 },
  });

  const { data: nonce } = useReadContract({
    address: config.exchangeAddress,
    abi: exchangeAbi,
    functionName: "nonces",
    args: address ? [address] : undefined,
    query: { enabled: !!address, refetchInterval: 10000 },
  });

  const handleApproveUsdc = async () => {
    if (!address) return;
    setBusy(true);
    setMsg(null);
    try {
      await writeContractAsync({
        address: config.usdcAddress,
        abi: erc20Abi,
        functionName: "approve",
        args: [config.exchangeAddress, maxUint256],
      });
      setMsg({ ok: true, text: "USDC approved" });
    } catch (e) {
      setMsg({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  };

  const handlePlaceOrder = async () => {
    if (!address || nonce === undefined) return;

    setBusy(true);
    setMsg(null);

    try {
      const price = parseFloat(priceInput);
      const size = parseFloat(sizeInput);
      if (price <= 0 || price >= 1) throw new Error("Price must be 0 < p < 1");
      if (size <= 0) throw new Error("Size must be positive");

      const priceMicro = Math.floor(price * PRICE_SCALE);
      const sizeTokens = toUsdc(size);
      const usdcAmount = (sizeTokens * BigInt(priceMicro)) / BigInt(PRICE_SCALE);

      // BUY: makerAmount = USDC, takerAmount = tokens
      // SELL: makerAmount = tokens, takerAmount = USDC
      const sideValue: Side = side === "BUY" ? 0 : 1;
      const makerAmount = side === "BUY" ? usdcAmount : sizeTokens;
      const takerAmount = side === "BUY" ? sizeTokens : usdcAmount;

      const salt = randomSalt();
      const expiration = defaultExpiration(3600);

      const tokenIdBigInt = BigInt(tokenId);

      const signature = await signTypedDataAsync({
        domain: ORDER_DOMAIN(),
        types: ORDER_TYPES,
        primaryType: "Order",
        message: {
          salt,
          maker: address,
          tokenId: tokenIdBigInt,
          makerAmount,
          takerAmount,
          side: sideValue,
          expiration,
          nonce: BigInt(nonce as bigint),
        },
      });

      await api.orders.place(market.market_id, outcome, {
        salt: bigintToSafeNumber(salt, "salt"),
        maker: address,
        token_id: tokenId,
        maker_amount: bigintToSafeNumber(makerAmount, "maker_amount"),
        taker_amount: bigintToSafeNumber(takerAmount, "taker_amount"),
        side: sideValue,
        expiration: bigintToSafeNumber(expiration, "expiration"),
        nonce: bigintToSafeNumber(BigInt(nonce as bigint), "nonce"),
        signature,
      });

      setMsg({ ok: true, text: "Order placed" });
    } catch (e) {
      setMsg({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  };

  if (!isConnected) {
    return (
      <div className="card">
        <p className="muted">Connect wallet to trade</p>
      </div>
    );
  }

  const usdcOk = usdcAllowance !== undefined && (usdcAllowance as bigint) > 0n;
  const needsApprove = side === "BUY" && !usdcOk;

  return (
    <div className="card">
      <h3>
        Trade {outcome === 0 ? "YES" : "NO"}
      </h3>
      <div className="row" style={{ marginBottom: "0.75rem" }}>
        <button
          className={side === "BUY" ? "btn-green" : "btn-secondary"}
          onClick={() => setSide("BUY")}
          style={{ flex: 1 }}
        >
          Buy
        </button>
        <button
          className={side === "SELL" ? "btn-red" : "btn-secondary"}
          onClick={() => setSide("SELL")}
          style={{ flex: 1 }}
        >
          Sell
        </button>
      </div>

      <label>Price (USDC per token, 0-1)</label>
      <input
        type="number"
        step="0.01"
        min="0.01"
        max="0.99"
        value={priceInput}
        onChange={(e) => setPriceInput(e.target.value)}
      />
      <div className="spacer" />

      <label>Size (tokens)</label>
      <input
        type="number"
        step="1"
        min="0.1"
        value={sizeInput}
        onChange={(e) => setSizeInput(e.target.value)}
      />
      <div className="spacer" />

      <div className="muted" style={{ fontSize: "0.75rem", marginBottom: "0.75rem" }}>
        USDC balance: ${fmtUsdc(usdcBalance as bigint || 0n)} · Position:{" "}
        {fmtUsdc(positionBalance as bigint || 0n)} · Cost: $
        {(parseFloat(priceInput || "0") * parseFloat(sizeInput || "0")).toFixed(2)}
      </div>

      {needsApprove ? (
        <button onClick={handleApproveUsdc} disabled={busy} style={{ width: "100%" }}>
          {busy ? "Approving..." : "1. Approve USDC"}
        </button>
      ) : (
        <button onClick={handlePlaceOrder} disabled={busy} style={{ width: "100%" }}>
          {busy ? "Placing..." : `Place ${side} ${outcome === 0 ? "YES" : "NO"}`}
        </button>
      )}

      {msg && (
        <div className={msg.ok ? "success" : "error"}>
          {msg.text}
        </div>
      )}
    </div>
  );
}

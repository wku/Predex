import { config } from "./config";

export const ORDER_DOMAIN = () => ({
  name: "CTFExchange",
  version: "1",
  chainId: config.chainId,
  verifyingContract: config.exchangeAddress,
});

export const ORDER_TYPES = {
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
} as const;

export const CANCEL_TYPES = {
  OrderCancel: [
    { name: "orderId", type: "string" },
    { name: "maker", type: "address" },
    { name: "timestamp", type: "uint256" },
  ],
} as const;

export function randomSalt(): bigint {
  // Используем безопасный диапазон 2^48 чтобы Number() не терял точность при сериализации.
  // 2^48 = 2.8×10^14 уникальных значений per maker — более чем достаточно для anti-replay.
  const high = Math.floor(Math.random() * 0xffff);
  const low = Math.floor(Math.random() * 0xffffffff);
  return (BigInt(high) << 32n) | BigInt(low);
}

/**
 * Конвертирует BigInt в Number с проверкой что значение в safe range.
 * Бросает понятную ошибку если value > 2^53-1, чтобы не было silent data corruption
 * при JSON-сериализации (что ломает подпись EIP-712).
 */
export function bigintToSafeNumber(value: bigint, fieldName: string): number {
  if (value < 0n) {
    throw new Error(`${fieldName} cannot be negative: ${value}`);
  }
  const MAX_SAFE = BigInt(Number.MAX_SAFE_INTEGER);
  if (value > MAX_SAFE) {
    throw new Error(
      `${fieldName} exceeds safe integer range (${value} > 2^53-1). ` +
        `Reduce amount or use a different encoding.`
    );
  }
  return Number(value);
}

export function defaultExpiration(secondsFromNow = 3600): bigint {
  return BigInt(Math.floor(Date.now() / 1000) + secondsFromNow);
}

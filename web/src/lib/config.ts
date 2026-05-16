export const config = {
  apiBaseUrl: import.meta.env.VITE_API_BASE_URL || "http://localhost:8000",
  wsUrl: import.meta.env.VITE_WS_URL || "ws://localhost:8000",
  exchangeAddress: import.meta.env.VITE_EXCHANGE_ADDRESS as `0x${string}`,
  ctfAddress: import.meta.env.VITE_CTF_ADDRESS as `0x${string}`,
  usdcAddress: import.meta.env.VITE_USDC_ADDRESS as `0x${string}`,
  chainId: Number(import.meta.env.VITE_CHAIN_ID || "31337"),
  adminToken:
    import.meta.env.VITE_ADMIN_TOKEN || "change-me-in-production",
};

export const PRICE_SCALE = 1_000_000;
export const USDC_DECIMALS = 6;

export const fmtUsdc = (amount: number | bigint, dp = 2): string => {
  const n = typeof amount === "bigint" ? Number(amount) : amount;
  return (n / 10 ** USDC_DECIMALS).toFixed(dp);
};

export const fmtPrice = (priceMicro: number): string =>
  (priceMicro / PRICE_SCALE).toFixed(2);

export const toUsdc = (humanAmount: number): bigint =>
  BigInt(Math.floor(humanAmount * 10 ** USDC_DECIMALS));

import { config } from "./config";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${config.apiBaseUrl}${path}`, {
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    ...init,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `HTTP ${res.status}`);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

function requestAdmin<T>(path: string, init?: RequestInit): Promise<T> {
  return request<T>(path, {
    ...init,
    headers: {
      ...(init?.headers || {}),
      Authorization: `Bearer ${config.adminToken}`,
    },
  });
}

// ============================================================
// Types matching backend schemas
// ============================================================

export type Side = 0 | 1; // 0 = BUY, 1 = SELL

export interface Market {
  market_id: string;
  condition_id: string;
  question: string;
  creator: string;
  yes_token_id: string;
  no_token_id: string;
  yes_price: number;
  no_price: number;
  volume_24h: number;
  created_at: number;
  resolved: boolean;
  outcome: number | null;
}

export interface Order {
  order_id: string;
  order_hash: string;
  maker: string;
  market_id: string;
  condition_id: string;
  token_id: string;
  outcome: number;
  side: Side;
  price: number;
  size: number;
  filled_size: number;
  remaining_size: number;
  status: string;
  salt: number;
  maker_amount: number;
  taker_amount: number;
  expiration: number;
  nonce: number;
  signature: string;
  created_at: number;
  updated_at: number;
}

export interface OrderbookLevel {
  price: number;
  size: number;
  order_count: number;
}

export interface OrderbookSnapshot {
  market_id: string;
  token_id: string;
  bids: OrderbookLevel[];
  asks: OrderbookLevel[];
  last_updated: number;
}

export interface Portfolio {
  address: string;
  positions: Array<{
    market_id: string;
    condition_id: string;
    question: string;
    yes_token_id: string;
    no_token_id: string;
    yes_balance: number;
    no_balance: number;
    yes_price: number;
    no_price: number;
    resolved: boolean;
    outcome: number | null;
  }>;
  usdc_balance: number;
  open_orders_count: number;
}

export interface SignedOrderPayload {
  salt: number;
  maker: string;
  token_id: string;
  maker_amount: number;
  taker_amount: number;
  side: Side;
  expiration: number;
  nonce: number;
  signature: string;
}

// ============================================================
// API
// ============================================================

export const api = {
  markets: {
    list: () => request<Market[]>("/api/markets/"),
    get: (id: string) => request<Market>(`/api/markets/${id}`),
    create: (question: string, questionId: string) =>
      requestAdmin<Market>("/api/markets/", {
        method: "POST",
        body: JSON.stringify({ question, question_id: questionId }),
      }),
    resolve: (marketId: string, outcome: number) =>
      requestAdmin<{ tx_hash: string; outcome: number }>(
        "/api/admin/resolve",
        {
          method: "POST",
          body: JSON.stringify({ market_id: marketId, outcome }),
        }
      ),
  },
  orderbook: {
    get: (marketId: string, outcome: number) =>
      request<OrderbookSnapshot>(`/api/orderbook/${marketId}/${outcome}`),
  },
  orders: {
    place: (marketId: string, outcome: number, signedOrder: SignedOrderPayload) =>
      request<Order>("/api/orders/", {
        method: "POST",
        body: JSON.stringify({
          market_id: marketId,
          outcome,
          signed_order: signedOrder,
        }),
      }),
    cancel: (
      orderId: string,
      maker: string,
      timestamp: number,
      signature: string,
    ) =>
      request<{ cancelled: boolean }>(`/api/orders/${orderId}`, {
        method: "DELETE",
        body: JSON.stringify({
          order_id: orderId,
          maker,
          timestamp,
          signature,
        }),
      }),
    myOrders: (address: string) =>
      request<Order[]>(`/api/orders/maker/${address}`),
  },
  portfolio: {
    get: (address: string) => request<Portfolio>(`/api/portfolio/${address}`),
  },
};

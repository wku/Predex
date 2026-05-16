import { useAccount, useSignTypedData } from "wagmi";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type Order } from "@/lib/api";
import { fmtPrice, fmtUsdc } from "@/lib/config";
import { ORDER_DOMAIN, CANCEL_TYPES } from "@/lib/eip712";
import { useState } from "react";

interface Props {
  marketId?: string;
}

export function MyOrders({ marketId }: Props) {
  const { address } = useAccount();
  const { signTypedDataAsync } = useSignTypedData();
  const qc = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const { data } = useQuery({
    queryKey: ["my-orders", address],
    queryFn: () => (address ? api.orders.myOrders(address) : Promise.resolve([])),
    enabled: !!address,
    refetchInterval: 3000,
  });

  if (!address) return null;

  const orders = (data || [])
    .filter((o) => !marketId || o.market_id === marketId)
    .filter((o) => o.status === "OPEN" || o.status === "PARTIALLY_FILLED");

  const handleCancel = async (o: Order) => {
    setBusy(o.order_id);
    setError(null);
    try {
      const timestamp = Math.floor(Date.now() / 1000);
      const signature = await signTypedDataAsync({
        domain: ORDER_DOMAIN(),
        types: CANCEL_TYPES,
        primaryType: "OrderCancel",
        message: {
          orderId: o.order_id,
          maker: address,
          timestamp: BigInt(timestamp),
        },
      });
      await api.orders.cancel(o.order_id, address, timestamp, signature);
      await qc.invalidateQueries({ queryKey: ["my-orders", address] });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  if (orders.length === 0) {
    return (
      <div className="card">
        <h3>My open orders</h3>
        <p className="muted">No open orders</p>
      </div>
    );
  }

  return (
    <div className="card">
      <h3>My open orders</h3>
      <table>
        <thead>
          <tr>
            <th>Side</th>
            <th>Outcome</th>
            <th>Price</th>
            <th>Size</th>
            <th>Filled</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {orders.map((o) => (
            <tr key={o.order_id}>
              <td className={o.side === 0 ? "green" : "red"}>{o.side === 0 ? "BUY" : "SELL"}</td>
              <td>{o.outcome === 0 ? "YES" : "NO"}</td>
              <td>${fmtPrice(o.price)}</td>
              <td>{fmtUsdc(o.size)}</td>
              <td>{fmtUsdc(o.filled_size)}</td>
              <td>
                <button
                  className="btn-secondary"
                  onClick={() => handleCancel(o)}
                  disabled={busy === o.order_id}
                >
                  {busy === o.order_id ? "..." : "Cancel"}
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {error && <div className="error">{error}</div>}
    </div>
  );
}

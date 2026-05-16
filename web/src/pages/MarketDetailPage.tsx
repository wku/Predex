import { useParams, Link } from "react-router-dom";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { fmtPrice, fmtUsdc } from "@/lib/config";
import { Orderbook } from "@/components/Orderbook";
import { PlaceOrderForm } from "@/components/PlaceOrderForm";
import { MyOrders } from "@/components/MyOrders";
import { useMarketFeed } from "@/lib/useMarketFeed";

export function MarketDetailPage() {
  const { marketId } = useParams<{ marketId: string }>();
  const [outcome, setOutcome] = useState<0 | 1>(0);
  const [prefill, setPrefill] = useState<{ price?: number; side?: "BUY" | "SELL" }>({});

  // Realtime обновления через WebSocket. Polling ниже выступает safety net
  // на случай разрыва соединения.
  useMarketFeed(marketId, outcome);

  const { data: market } = useQuery({
    queryKey: ["market", marketId],
    queryFn: () => api.markets.get(marketId!),
    enabled: !!marketId,
    refetchInterval: 30_000,
  });

  const { data: book } = useQuery({
    queryKey: ["book", marketId, outcome],
    queryFn: () => api.orderbook.get(marketId!, outcome),
    enabled: !!marketId,
    refetchInterval: 30_000,
  });

  if (!market) return <p>Loading...</p>;

  return (
    <>
      <Link to="/" className="muted" style={{ fontSize: "0.875rem" }}>
        ← Markets
      </Link>
      <h1 style={{ marginTop: "0.5rem" }}>{market.question}</h1>

      <div className="row" style={{ marginBottom: "0.5rem" }}>
        <div className="col stat">
          <span className="stat-label">YES</span>
          <div className="stat-value green">${fmtPrice(market.yes_price)}</div>
        </div>
        <div className="col stat">
          <span className="stat-label">NO</span>
          <div className="stat-value red">${fmtPrice(market.no_price)}</div>
        </div>
        <div className="col stat">
          <span className="stat-label">Volume 24h</span>
          <div className="stat-value">${fmtUsdc(market.volume_24h)}</div>
        </div>
      </div>

      {market.resolved && (
        <div className="notice notice-yellow">
          <strong>Resolved · {market.outcome === 0 ? "YES" : "NO"} won.</strong>{" "}
          Holders of the winning side can redeem 1 USDC per token in Portfolio.
        </div>
      )}

      <div className="row" style={{ marginBottom: "1rem" }}>
        <button
          className={outcome === 0 ? "" : "btn-secondary"}
          onClick={() => setOutcome(0)}
        >
          YES book
        </button>
        <button
          className={outcome === 1 ? "" : "btn-secondary"}
          onClick={() => setOutcome(1)}
        >
          NO book
        </button>
      </div>

      <div className={market.resolved ? "grid" : "grid grid-2"}>
        <div className="card">
          <h3>Orderbook ({outcome === 0 ? "YES" : "NO"})</h3>
          <Orderbook
            book={book}
            onClickLevel={(price, side) => setPrefill({ price, side })}
          />
        </div>
        {!market.resolved && (
          <div>
            <PlaceOrderForm
              market={market}
              outcome={outcome}
              prefillPrice={prefill.price}
              prefillSide={prefill.side}
            />
          </div>
        )}
      </div>

      <div className="spacer" />
      <MyOrders marketId={market.market_id} />
    </>
  );
}

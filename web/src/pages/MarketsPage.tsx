import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, type Market } from "@/lib/api";
import { fmtPrice, fmtUsdc } from "@/lib/config";

function MarketCard({ m }: { m: Market }) {
  const yesPct = (m.yes_price / 1_000_000) * 100;
  const noPct = 100 - yesPct;

  return (
    <Link to={`/markets/${m.market_id}`} className="market-card card">
      <div style={{ display: "flex", justifyContent: "space-between", marginBottom: "0.5rem" }}>
        <h3 style={{ margin: 0, flex: 1 }}>{m.question}</h3>
        {m.resolved ? (
          <span className="tag tag-yellow">
            Resolved · {m.outcome === 0 ? "YES" : "NO"}
          </span>
        ) : (
          <span className="tag tag-green">Live</span>
        )}
      </div>
      <div className="muted" style={{ fontSize: "0.75rem", marginBottom: "0.75rem" }}>
        Volume 24h: ${fmtUsdc(m.volume_24h)} · Created {new Date(m.created_at).toLocaleDateString()}
      </div>
      <div className="row" style={{ marginBottom: "0.25rem" }}>
        <div className="col">
          <span className="green">YES ${fmtPrice(m.yes_price)}</span>
        </div>
        <div className="col" style={{ textAlign: "right" }}>
          <span className="red">NO ${fmtPrice(m.no_price)}</span>
        </div>
      </div>
      <div className="price-bar">
        <div className="price-bar-yes" style={{ width: `${yesPct}%` }} />
        <div className="price-bar-no" style={{ width: `${noPct}%` }} />
      </div>
    </Link>
  );
}

export function MarketsPage() {
  const { data, isLoading, error } = useQuery({
    queryKey: ["markets"],
    queryFn: api.markets.list,
    refetchInterval: 5000,
  });

  if (isLoading) return <p>Loading markets...</p>;
  if (error) return <p className="error">Failed to load: {(error as Error).message}</p>;
  if (!data || data.length === 0) {
    return (
      <div className="card">
        <h3>No markets yet</h3>
        <p className="muted">
          Run the deploy script to create example markets, or use Admin page to create one manually.
        </p>
      </div>
    );
  }

  return (
    <>
      <h1 style={{ marginTop: "1rem" }}>Markets</h1>
      <div className="grid grid-2">
        {data.map((m) => (
          <MarketCard key={m.market_id} m={m} />
        ))}
      </div>
    </>
  );
}

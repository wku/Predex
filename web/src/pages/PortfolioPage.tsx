import { useAccount, useWriteContract } from "wagmi";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { useState } from "react";
import { api } from "@/lib/api";
import { config, fmtPrice, fmtUsdc } from "@/lib/config";
import { ctfAbi } from "@/lib/abi";
import { MyOrders } from "@/components/MyOrders";

export function PortfolioPage() {
  const { address, isConnected } = useAccount();
  const { writeContractAsync } = useWriteContract();
  const qc = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const { data: portfolio } = useQuery({
    queryKey: ["portfolio", address],
    queryFn: () => api.portfolio.get(address!),
    enabled: !!address,
    refetchInterval: 5000,
  });

  if (!isConnected) {
    return (
      <div className="card">
        <h3>Connect wallet</h3>
        <p className="muted">Connect to view your positions and orders</p>
      </div>
    );
  }

  if (!portfolio) return <p>Loading portfolio...</p>;

  const handleRedeem = async (conditionId: string, outcome: number, key: string) => {
    setBusy(key);
    setError(null);
    try {
      await writeContractAsync({
        address: config.ctfAddress,
        abi: ctfAbi,
        functionName: "redeemPositions",
        args: [conditionId as `0x${string}`, outcome],
      });
      await qc.invalidateQueries({ queryKey: ["portfolio", address] });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  return (
    <>
      <h1 style={{ marginTop: "1rem" }}>Portfolio</h1>

      <div className="card">
        <div className="row">
          <div className="col">
            <span className="muted" style={{ fontSize: "0.75rem" }}>USDC balance</span>
            <div style={{ fontSize: "1.5rem", fontWeight: 600 }}>
              ${fmtUsdc(portfolio.usdc_balance)}
            </div>
          </div>
          <div className="col">
            <span className="muted" style={{ fontSize: "0.75rem" }}>Open orders</span>
            <div style={{ fontSize: "1.5rem", fontWeight: 600 }}>
              {portfolio.open_orders_count}
            </div>
          </div>
          <div className="col">
            <span className="muted" style={{ fontSize: "0.75rem" }}>Positions</span>
            <div style={{ fontSize: "1.5rem", fontWeight: 600 }}>
              {portfolio.positions.length}
            </div>
          </div>
        </div>
      </div>

      <h2>Positions</h2>
      {portfolio.positions.length === 0 ? (
        <p className="muted">No positions</p>
      ) : (
        portfolio.positions.map((p) => (
          <div key={p.market_id} className="card">
            <Link to={`/markets/${p.market_id}`}>
              <h3 style={{ margin: 0 }}>{p.question}</h3>
            </Link>
            <div className="row" style={{ marginTop: "0.75rem" }}>
              <div className="col">
                <div className="muted" style={{ fontSize: "0.75rem" }}>
                  YES (${fmtPrice(p.yes_price)})
                </div>
                <div style={{ fontSize: "1.25rem" }}>{fmtUsdc(p.yes_balance)} tokens</div>
                <div className="muted" style={{ fontSize: "0.75rem" }}>
                  ≈ ${fmtUsdc((p.yes_balance * p.yes_price) / 1_000_000)}
                </div>
              </div>
              <div className="col">
                <div className="muted" style={{ fontSize: "0.75rem" }}>
                  NO (${fmtPrice(p.no_price)})
                </div>
                <div style={{ fontSize: "1.25rem" }}>{fmtUsdc(p.no_balance)} tokens</div>
                <div className="muted" style={{ fontSize: "0.75rem" }}>
                  ≈ ${fmtUsdc((p.no_balance * p.no_price) / 1_000_000)}
                </div>
              </div>
              <div className="col" style={{ display: "flex", gap: "0.5rem", flexDirection: "column" }}>
                {(() => {
                  // Не resolved — обе стороны могут быть проданы через ордер,
                  // redeem недоступен.
                  if (!p.resolved) return null;

                  // Resolved — redeem только для выигрышной стороны.
                  const yesWon = p.outcome === 0;
                  const noWon = p.outcome === 1;

                  return (
                    <>
                      {yesWon && p.yes_balance > 0 && (
                        <button
                          className="btn-secondary"
                          onClick={() => handleRedeem(p.condition_id, 0, `${p.market_id}-y`)}
                          disabled={busy === `${p.market_id}-y`}
                        >
                          {busy === `${p.market_id}-y` ? "..." : "Redeem YES"}
                        </button>
                      )}
                      {noWon && p.no_balance > 0 && (
                        <button
                          className="btn-secondary"
                          onClick={() => handleRedeem(p.condition_id, 1, `${p.market_id}-n`)}
                          disabled={busy === `${p.market_id}-n`}
                        >
                          {busy === `${p.market_id}-n` ? "..." : "Redeem NO"}
                        </button>
                      )}
                      {(yesWon && p.no_balance > 0) || (noWon && p.yes_balance > 0) ? (
                        <span className="muted" style={{ fontSize: "0.75rem" }}>
                          Losing side has no payout
                        </span>
                      ) : null}
                    </>
                  );
                })()}
              </div>
            </div>
          </div>
        ))
      )}

      {error && <div className="error">{error}</div>}

      <div className="spacer" />
      <MyOrders />
    </>
  );
}

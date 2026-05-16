import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { keccak256, stringToHex } from "viem";

export function AdminPage() {
  const qc = useQueryClient();
  const [question, setQuestion] = useState("");
  const [creating, setCreating] = useState(false);
  const [resolveBusy, setResolveBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const { data: markets } = useQuery({
    queryKey: ["markets"],
    queryFn: api.markets.list,
    refetchInterval: 5000,
  });

  const handleCreate = async () => {
    if (!question.trim()) return;
    setCreating(true);
    setMsg(null);
    try {
      // questionId = keccak256(question + timestamp) для уникальности
      const seed = `${question}-${Date.now()}`;
      const questionId = keccak256(stringToHex(seed));
      const result = await api.markets.create(question, questionId);
      setMsg({ ok: true, text: `Created ${result.market_id}` });
      setQuestion("");
      await qc.invalidateQueries({ queryKey: ["markets"] });
    } catch (e) {
      setMsg({ ok: false, text: (e as Error).message });
    } finally {
      setCreating(false);
    }
  };

  const handleResolve = async (marketId: string, outcome: number) => {
    if (!confirm(`Resolve as ${outcome === 0 ? "YES" : "NO"} wins?`)) return;
    setResolveBusy(`${marketId}-${outcome}`);
    setMsg(null);
    try {
      const r = await api.markets.resolve(marketId, outcome);
      setMsg({ ok: true, text: `Resolved · tx ${r.tx_hash.slice(0, 12)}...` });
      await qc.invalidateQueries({ queryKey: ["markets"] });
    } catch (e) {
      setMsg({ ok: false, text: (e as Error).message });
    } finally {
      setResolveBusy(null);
    }
  };

  return (
    <>
      <h1 style={{ marginTop: "1rem" }}>Admin</h1>
      <p className="muted" style={{ fontSize: "0.875rem" }}>
        Operations require Bearer token (configured via VITE_ADMIN_TOKEN).
      </p>

      <div className="card">
        <h3>Create market</h3>
        <label>Question</label>
        <input
          type="text"
          placeholder="Will BTC hit 200k by EOY 2026?"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
        />
        <div className="spacer" />
        <button onClick={handleCreate} disabled={creating || !question.trim()}>
          {creating ? "Creating..." : "Create market"}
        </button>
      </div>

      <h2>Resolve markets</h2>
      {!markets || markets.length === 0 ? (
        <p className="muted">No markets</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Question</th>
              <th>Status</th>
              <th>YES</th>
              <th>NO</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {markets.map((m) => (
              <tr key={m.market_id}>
                <td style={{ maxWidth: 320 }}>{m.question}</td>
                <td>
                  {m.resolved ? (
                    <span className="tag tag-yellow">
                      {m.outcome === 0 ? "YES" : "NO"} won
                    </span>
                  ) : (
                    <span className="tag tag-green">Live</span>
                  )}
                </td>
                <td>${(m.yes_price / 1_000_000).toFixed(2)}</td>
                <td>${(m.no_price / 1_000_000).toFixed(2)}</td>
                <td>
                  {!m.resolved && (
                    <div style={{ display: "flex", gap: "0.5rem" }}>
                      <button
                        className="btn-green"
                        onClick={() => handleResolve(m.market_id, 0)}
                        disabled={resolveBusy === `${m.market_id}-0`}
                      >
                        YES wins
                      </button>
                      <button
                        className="btn-red"
                        onClick={() => handleResolve(m.market_id, 1)}
                        disabled={resolveBusy === `${m.market_id}-1`}
                      >
                        NO wins
                      </button>
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {msg && <div className={msg.ok ? "success" : "error"}>{msg.text}</div>}
    </>
  );
}

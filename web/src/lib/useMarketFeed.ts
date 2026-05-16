import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { config } from "@/lib/config";

type MarketEvent =
  | { type: "order.new" | "order.update" | "order.cancel"; data: { market_id: string; outcome: number } }
  | { type: "orderbook.snapshot"; data: { market_id: string; outcome: number } }
  | { type: "trade.new"; data: { market_id: string } };

/**
 * Подписывается на pub:orderbook:{marketId}:{outcome} и pub:trades:{marketId}
 * через WebSocket бэкенда. При любом релевантном событии инвалидирует
 * react-query кэш стакана и рынка, что даёт реактивное обновление UI
 * без агрессивного polling.
 *
 * Поддерживает автоматический reconnect (1 секунда backoff) и heartbeat ping.
 */
export function useMarketFeed(marketId: string | undefined, outcome: 0 | 1): void {
  const qc = useQueryClient();
  const wsRef = useRef<WebSocket | null>(null);

  useEffect(() => {
    if (!marketId) return;

    let cancelled = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let pingTimer: ReturnType<typeof setInterval> | null = null;

    const connect = () => {
      if (cancelled) return;
      const url = `${config.wsUrl}/ws/market/${marketId}/${outcome}`;
      const ws = new WebSocket(url);
      wsRef.current = ws;

      ws.onopen = () => {
        // Heartbeat каждые 25s (бэк закрывает при бездействии > 60s)
        pingTimer = setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) ws.send("ping");
        }, 25_000);
      };

      ws.onmessage = (e) => {
        // Сервер шлёт "pong" в ответ на "ping" — пропускаем не-JSON
        if (typeof e.data !== "string" || !e.data.startsWith("{")) return;
        let evt: MarketEvent;
        try {
          evt = JSON.parse(e.data);
        } catch {
          return;
        }
        if (evt.type === "trade.new") {
          qc.invalidateQueries({ queryKey: ["market", marketId] });
          qc.invalidateQueries({ queryKey: ["book", marketId, outcome] });
        } else {
          qc.invalidateQueries({ queryKey: ["book", marketId, outcome] });
        }
      };

      ws.onclose = () => {
        if (pingTimer) clearInterval(pingTimer);
        pingTimer = null;
        if (!cancelled) {
          reconnectTimer = setTimeout(connect, 1000);
        }
      };

      ws.onerror = () => {
        // onclose сработает следом
        try { ws.close(); } catch { /* noop */ }
      };
    };

    connect();

    return () => {
      cancelled = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (pingTimer) clearInterval(pingTimer);
      if (wsRef.current) {
        try { wsRef.current.close(); } catch { /* noop */ }
        wsRef.current = null;
      }
    };
  }, [marketId, outcome, qc]);
}

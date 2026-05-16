import type { OrderbookSnapshot } from "@/lib/api";
import { fmtPrice, fmtUsdc } from "@/lib/config";

interface Props {
  book: OrderbookSnapshot | undefined;
  onClickLevel?: (price: number, side: "BUY" | "SELL") => void;
}

export function Orderbook({ book, onClickLevel }: Props) {
  if (!book) return <p className="muted">Loading book...</p>;

  const asks = [...book.asks].slice(0, 8).reverse(); // показываем сверху вниз
  const bids = book.bids.slice(0, 8);

  const bestBid = bids[0]?.price ?? 0;
  const bestAsk = book.asks[0]?.price ?? 0;
  const spread = bestAsk - bestBid;

  return (
    <div>
      <div className="book-row muted">
        <span>Price</span>
        <span style={{ textAlign: "right" }}>Size</span>
        <span style={{ textAlign: "right" }}>Total</span>
      </div>
      {asks.map((lvl, i) => (
        <div
          key={`a-${i}`}
          className="book-row book-ask"
          style={{ cursor: onClickLevel ? "pointer" : "default" }}
          onClick={() => onClickLevel?.(lvl.price, "BUY")}
        >
          <span>${fmtPrice(lvl.price)}</span>
          <span style={{ textAlign: "right" }}>{fmtUsdc(lvl.size)}</span>
          <span style={{ textAlign: "right" }}>
            ${fmtUsdc((lvl.size * lvl.price) / 1_000_000)}
          </span>
        </div>
      ))}
      <div className="spread">
        Spread: ${(spread / 1_000_000).toFixed(4)}
      </div>
      {bids.map((lvl, i) => (
        <div
          key={`b-${i}`}
          className="book-row book-bid"
          style={{ cursor: onClickLevel ? "pointer" : "default" }}
          onClick={() => onClickLevel?.(lvl.price, "SELL")}
        >
          <span>${fmtPrice(lvl.price)}</span>
          <span style={{ textAlign: "right" }}>{fmtUsdc(lvl.size)}</span>
          <span style={{ textAlign: "right" }}>
            ${fmtUsdc((lvl.size * lvl.price) / 1_000_000)}
          </span>
        </div>
      ))}
    </div>
  );
}

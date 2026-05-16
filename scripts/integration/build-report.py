"""Генерирует финальный отчёт интеграционного теста.

Источники данных:
  .local-state/snapshot-start.json    — балансы до фазы торговли
  .local-state/snapshot-traded.json   — после торговли, до redeem
  .local-state/snapshot-final.json    — после redeem + withdraw
  .local-state/trade-journal-*.jsonl  — журналы сделок каждого юзера
  .local-state/demo-markets.json      — рынки с outcome
  .local-state/withdrawal-summary.json — отчёт redeem-and-withdraw

Инварианты:
  1. USDC conservation: sum_USDC_after_all_addresses + ctf_locked + exchange ==
     sum_USDC_after_minted (фактически totalSupply должен совпасть в start vs final)
  2. CTF split/merge balance: для каждого нерезолвнутого рынка
     ctf_usdc_locked >= sum_user_YES = sum_user_NO. После redeem для резолвнутых
     рынков YES/NO supply должен быть 0 для выигрышного исхода у акторов
     (либо они их сожгли через redeem).
  3. P&L per actor: usdc_final - usdc_start.
  4. Volume per market: sum(size * price / PRICE_SCALE) для размещённых ордеров +
     trade count.

Вывод:
  .local-state/integration-report.json
  .local-state/integration-report.md
  stdout — короткий summary
"""

import json
import sys
from pathlib import Path
from decimal import Decimal


STATE_DIR = Path(__file__).resolve().parents[2] / ".local-state"
PRICE_SCALE = 1_000_000
USDC_DECIMALS = 6


def load_json(name: str) -> dict | list:
    return json.loads((STATE_DIR / name).read_text())


def load_journals() -> list[dict]:
    """Все журналы сделок User1..4 в одном списке."""
    out: list[dict] = []
    for p in sorted(STATE_DIR.glob("trade-journal-*.jsonl")):
        for line in p.read_text().splitlines():
            if line.strip():
                out.append(json.loads(line))
    return out


def usdc_human(raw: int | str) -> str:
    """Преобразует raw uint USDC в человеческий формат с 2 знаками."""
    return f"{int(raw) / 10**USDC_DECIMALS:.2f}"


def main() -> None:
    snap_start = load_json("snapshot-start.json")
    snap_traded = load_json("snapshot-traded.json")
    snap_final = load_json("snapshot-final.json")
    markets = load_json("demo-markets.json")
    journals = load_journals()
    withdrawal = load_json("withdrawal-summary.json")
    try:
        trading_stats = load_json("trading-stats.json")
    except FileNotFoundError:
        trading_stats = {}

    # Освежаем resolved/outcome для каждого рынка из бэка
    # (snapshot-final это on-chain читает, но не помечает рынки resolved — это в БД)
    # Поэтому для outcome берём из markets, обновлённого через resolve-all.sh.

    # ============================================================
    # Инвариант 1: USDC conservation
    # ============================================================
    def sum_usdc(snap: dict) -> int:
        s = sum(int(a["usdc"]) for a in snap["actors"])
        s += int(snap["contracts"]["ctf_usdc_locked"])
        s += int(snap["contracts"]["exchange_usdc"])
        return s

    total_supply_start = int(snap_start["contracts"]["usdc_total_supply"])
    total_supply_final = int(snap_final["contracts"]["usdc_total_supply"])
    sum_start = sum_usdc(snap_start)
    sum_final = sum_usdc(snap_final)

    inv1_supply_consistent = total_supply_start == total_supply_final
    # Все ли USDC находятся под учётом (на аккаунтах + контрактах)
    inv1_accounted_start = sum_start == total_supply_start
    inv1_accounted_final = sum_final == total_supply_final

    # ============================================================
    # Инвариант 2: CTF balance (collateral = total YES = total NO)
    # ============================================================
    # Для каждого рынка: sum(YES) на всех акторах + sum(NO) на всех должны
    # соответствовать тому что было выпущено через splitPosition.
    # Точная проверка collateral_per_market требует читать CTF storage по condition.
    # Здесь делаем мягкий: для нерезолвнутого рынка sum_YES должен ≈ sum_NO
    # (split всегда выпускает попарно). Для резолвнутого после redeem обе ≈ 0.
    ctf_per_market = []
    for i, m in enumerate(markets):
        yes_total = sum(int(a["positions"][i]["yes"]) for a in snap_final["actors"])
        no_total = sum(int(a["positions"][i]["no"]) for a in snap_final["actors"])
        yes_traded = sum(int(a["positions"][i]["yes"]) for a in snap_traded["actors"])
        no_traded = sum(int(a["positions"][i]["no"]) for a in snap_traded["actors"])
        ctf_per_market.append({
            "market_id": m["market_id"],
            "question": m["question"],
            "resolved": m.get("resolved"),
            "outcome": m.get("outcome"),
            "yes_supply_held_traded": yes_traded,
            "no_supply_held_traded": no_traded,
            "yes_supply_held_final": yes_total,
            "no_supply_held_final": no_total,
            "pair_balanced_after_trading": yes_traded == no_traded,
        })

    # ============================================================
     # Инвариант 3: P&L per actor (с раскладкой на компоненты)
    # ============================================================
    # Компоненты:
    #   operational_diff = usdc_final - usdc_start (полная разница; для теста где
    #     юзер делает withdrawal на receiver — будет отрицательной на величину transfer)
    #   trading_pnl = usdc_net_from_trading (из trading-stats: получено с продаж минус
    #     потрачено на покупки токенов в результате матчей)
    #   transferred_to_receiver = из withdrawal-summary (сколько ушло на ExternalReceiver)
    #   redeem_received = approximation: для каждого резолвнутого рынка
    #     yes_balance_at_traded × yes_payout + no_balance_at_traded × no_payout
    #     (на снимке traded после matching, до redeem)
    pnl: list[dict] = []
    withdrawal_by_role = {w["role"]: w for w in withdrawal}
    trading_stats_by_role = {
        k: v for k, v in (trading_stats or {}).items() if k != "_diagnostics"
    }
    for i, actor_start in enumerate(snap_start["actors"]):
        actor_final = snap_final["actors"][i]
        actor_traded = snap_traded["actors"][i]
        role = actor_start["role"]
        usdc_diff = int(actor_final["usdc"]) - int(actor_start["usdc"])

        ts = trading_stats_by_role.get(role, {})
        trading_pnl = int(ts.get("usdc_net_from_trading", 0))

        wd = withdrawal_by_role.get(role, {})
        transferred = int(wd.get("usdc_transferred", "0"))

        # Аппроксимация redeem: для резолвнутых рынков, по выигрышной стороне,
        # умножаем баланс на момент snapshot-traded на размер payout (= 1 USDC за токен)
        redeem_received_estimate = 0
        for j, m in enumerate(markets):
            if not m.get("resolved") or m.get("outcome") is None:
                continue
            outcome = int(m["outcome"])
            pos = actor_traded["positions"][j]
            winning_bal = int(pos["yes"]) if outcome == 0 else int(pos["no"])
            # payout = balance × numerator. Для бинарного исхода numerator = 1 USDC = 10^6.
            # Но balance в CTF деноминирован в тех же единицах что и USDC * scale.
            # Проще: для каждого выигрышного токена выплата = размер позиции в USDC (1:1).
            redeem_received_estimate += winning_bal

        pnl.append({
            "role": role,
            "address": actor_start["address"],
            "usdc_start": int(actor_start["usdc"]),
            "usdc_final": int(actor_final["usdc"]),
            "operational_diff": usdc_diff,
            "trading_pnl": trading_pnl,
            "transferred_to_receiver": transferred,
            "redeem_estimate": redeem_received_estimate,
            "pnl_raw": usdc_diff,
            "pnl_human": usdc_human(usdc_diff),
        })

    # ExternalReceiver должен иметь usdc_final = sum of all transfers.
    receiver = next((p for p in pnl if p["role"] == "ExternalReceiver"), None)
    transferred_total = sum(int(w.get("usdc_transferred", "0")) for w in withdrawal)
    inv3_receiver_consistent = receiver is not None and receiver["usdc_final"] == transferred_total

    # ============================================================
    # Volume per market
    # ============================================================
    volume_by_market: dict[str, dict] = {}
    for m in markets:
        volume_by_market[m["market_id"]] = {
            "market_id": m["market_id"],
            "question": m["question"],
            "trade_attempts": 0,
            "trades_placed": 0,
            "skipped_empty_book": 0,
            "errors": 0,
            "notional_usdc": 0,
        }

    for rec in journals:
        mid = rec.get("market_id")
        if mid not in volume_by_market:
            continue
        b = volume_by_market[mid]
        b["trade_attempts"] += 1
        result = rec.get("result", "")
        if result == "placed":
            b["trades_placed"] += 1
            size = int(rec.get("size", 0))
            price = int(rec.get("price", 0))
            b["notional_usdc"] += (size * price) // PRICE_SCALE
        elif result.startswith("skip"):
            b["skipped_empty_book"] += 1
        else:
            b["errors"] += 1

    # ============================================================
    # Дополнительные инварианты для production-grade оценки
    # ============================================================
    diag = (trading_stats or {}).get("_diagnostics", {}) or {}

    # 1. Все размещённые ордера должны быть закрыты к концу теста.
    # OPEN или PARTIALLY_FILLED после фазы withdraw означает баг (race
    # между matching engine и cancel_order, либо потерянный DELETE).
    orders_by_status = diag.get("orders_by_status_global", {}) or {}
    open_count = int(orders_by_status.get("OPEN", 0))
    partial_count = int(orders_by_status.get("PARTIALLY_FILLED", 0))
    inv_no_dangling_orders = (open_count == 0 and partial_count == 0)

    # 2. Все trade'ы должны быть settled on-chain и иметь tx_hash.
    total_trades = int(diag.get("total_trades_in_db", 0))
    trades_settled = int(diag.get("trades_settled_on_chain", 0))
    trades_with_tx = int(diag.get("trades_with_tx_hash", 0))
    inv_all_settled = (
        total_trades > 0
        and trades_settled == total_trades
        and trades_with_tx == total_trades
    )

    # 3. Все trade attempts должны быть успешны (никаких потерь на 500).
    total_attempts = sum(v["trade_attempts"] for v in volume_by_market.values())
    total_placed = sum(v["trades_placed"] for v in volume_by_market.values())
    total_errors = sum(v["errors"] for v in volume_by_market.values())
    inv_all_attempts_placed = (
        total_attempts > 0
        and total_attempts == total_placed
        and total_errors == 0
    )

    # 4. Все рынки должны быть резолвлены (иначе redeem не имеет смысла).
    inv_all_markets_resolved = all(
        m.get("resolved") and m.get("outcome") is not None for m in markets
    )

    # 5. CTF пары после торговли должны быть balanced на каждом рынке.
    # Split всегда выпускает попарно, значит sum(YES) == sum(NO) на всех
    # юзерах независимо от того сколько прошло трейдов.
    inv_ctf_balanced = all(c["pair_balanced_after_trading"] for c in ctf_per_market)

    # 6. Backend log не должен содержать 500 ошибок.
    backend_log = STATE_DIR / "backend.log"
    backend_errors_500 = 0
    backend_errors_sample: list[str] = []
    if backend_log.exists():
        for line in backend_log.read_text(errors="ignore").splitlines():
            if '"event": "request.500"' in line or '" 500 Internal Server Error' in line:
                backend_errors_500 += 1
                if len(backend_errors_sample) < 3:
                    backend_errors_sample.append(line[:200])
    inv_no_backend_errors = (backend_errors_500 == 0)

    # 7. Platform fee должна быть положительной и в разумных пределах.
    # Контракт берёт taker_fee_bps=50 (0.5%) только когда у taker есть
    # USDC proceeds. Поэтому fee < notional * 0.5% это норма, но fee
    # должна быть строго > 0 если был хотя бы один трейд.
    platform = next((p for p in pnl if p["role"] == "Platform"), None)
    platform_revenue = 0
    if platform:
        platform_revenue = int(platform["usdc_final"]) - int(platform["usdc_start"])
    total_notional = sum(v["notional_usdc"] for v in volume_by_market.values())
    max_expected_fee = total_notional * 50 // 10000  # 0.5% ceiling
    inv_platform_fee_sane = (
        total_trades == 0
        or (platform_revenue > 0 and platform_revenue <= max_expected_fee + 1)
    )

    # ============================================================
    # Сборка финального отчёта
    # ============================================================
    report = {
        "summary": {
            "actors": len(snap_start["actors"]),
            "markets": len(markets),
            "trade_attempts": total_attempts,
            "trades_placed": total_placed,
        },
        "invariants": {
            "usdc_total_supply_unchanged": inv1_supply_consistent,
            "usdc_accounted_for_at_start": inv1_accounted_start,
            "usdc_accounted_for_at_final": inv1_accounted_final,
            "usdc_supply_start": total_supply_start,
            "usdc_supply_final": total_supply_final,
            "usdc_sum_start": sum_start,
            "usdc_sum_final": sum_final,
            "external_receiver_matches_transfers": inv3_receiver_consistent,
            "external_receiver_balance": receiver["usdc_final"] if receiver else 0,
            "external_receiver_expected": transferred_total,
            "no_dangling_orders": inv_no_dangling_orders,
            "open_orders_count": open_count,
            "partial_orders_count": partial_count,
            "all_trades_settled": inv_all_settled,
            "all_attempts_placed": inv_all_attempts_placed,
            "all_markets_resolved": inv_all_markets_resolved,
            "ctf_pair_balanced": inv_ctf_balanced,
            "no_backend_500_errors": inv_no_backend_errors,
            "backend_500_count": backend_errors_500,
            "backend_500_sample": backend_errors_sample,
            "platform_fee_sane": inv_platform_fee_sane,
            "platform_fee_revenue": platform_revenue,
            "platform_fee_max_expected": max_expected_fee,
        },
        "ctf_per_market": ctf_per_market,
        "pnl_per_actor": pnl,
        "volume_per_market": list(volume_by_market.values()),
        "withdrawal_summary": withdrawal,
        "trading_activity": trading_stats,
    }

    # JSON
    (STATE_DIR / "integration-report.json").write_text(json.dumps(report, indent=2))

    # Markdown
    md = render_markdown(report, markets)
    (STATE_DIR / "integration-report.md").write_text(md)

    # stdout
    print_summary(report)


def render_markdown(report: dict, markets: list[dict]) -> str:
    lines: list[str] = []
    lines.append("# Integration Test Report")
    lines.append("")
    inv = report["invariants"]
    lines.append("## Invariants")
    lines.append("")
    lines.append(f"- USDC total supply stable (start vs final): **{inv['usdc_total_supply_unchanged']}**")
    lines.append(f"  - start supply: {usdc_human(inv['usdc_supply_start'])} USDC")
    lines.append(f"  - final supply: {usdc_human(inv['usdc_supply_final'])} USDC")
    lines.append(f"- USDC fully accounted at start: **{inv['usdc_accounted_for_at_start']}** (sum {usdc_human(inv['usdc_sum_start'])} vs supply {usdc_human(inv['usdc_supply_start'])})")
    lines.append(f"- USDC fully accounted at final: **{inv['usdc_accounted_for_at_final']}** (sum {usdc_human(inv['usdc_sum_final'])} vs supply {usdc_human(inv['usdc_supply_final'])})")
    lines.append(f"- ExternalReceiver balance matches transfers: **{inv['external_receiver_matches_transfers']}** ({usdc_human(inv['external_receiver_balance'])} received vs {usdc_human(inv['external_receiver_expected'])} expected)")
    lines.append(
        f"- No dangling orders after teardown: **{inv['no_dangling_orders']}** "
        f"(open={inv['open_orders_count']}, partial={inv['partial_orders_count']})"
    )
    lines.append(f"- All trades settled on-chain: **{inv['all_trades_settled']}**")
    lines.append(f"- All trade attempts placed (no 500 losses): **{inv['all_attempts_placed']}**")
    lines.append(f"- All markets resolved: **{inv['all_markets_resolved']}**")
    lines.append(f"- CTF pairs balanced after trading: **{inv['ctf_pair_balanced']}**")
    lines.append(
        f"- No backend 500 errors: **{inv['no_backend_500_errors']}** "
        f"(count={inv['backend_500_count']})"
    )
    lines.append(
        f"- Platform fee sane: **{inv['platform_fee_sane']}** "
        f"(revenue={usdc_human(inv['platform_fee_revenue'])} USDC, "
        f"max expected={usdc_human(inv['platform_fee_max_expected'])} USDC)"
    )
    lines.append("")

    lines.append("## CTF Token Supply per Market")
    lines.append("")
    lines.append("| Market | Resolved | Outcome | YES (after trading) | NO (after trading) | YES (final) | NO (final) | pair balanced |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for c in report["ctf_per_market"]:
        outcome_str = "YES" if c["outcome"] == 0 else ("NO" if c["outcome"] == 1 else "—")
        lines.append(
            f"| {c['question'][:35]} | {c['resolved']} | {outcome_str} | {c['yes_supply_held_traded']} | {c['no_supply_held_traded']} | {c['yes_supply_held_final']} | {c['no_supply_held_final']} | {c['pair_balanced_after_trading']} |"
        )
    lines.append("")

    lines.append("## P&L per Actor (decomposed)")
    lines.append("")
    lines.append(
        "Trading P&L это чистая прибыль/убыток от мэтчей. "
        "Transferred  это сколько актор перевел на ExternalReceiver. "
        "Operational diff  это полная разница USDC от старта до финала "
        "(включает trading + transfer + redeem)."
    )
    lines.append("")
    lines.append("| Role | Start | Final | Trading P&L | Transferred | Redeem (est.) | Operational diff |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for p in report["pnl_per_actor"]:
        lines.append(
            f"| {p['role']} | "
            f"{usdc_human(p['usdc_start'])} | "
            f"{usdc_human(p['usdc_final'])} | "
            f"{usdc_human(p.get('trading_pnl', 0))} | "
            f"{usdc_human(p.get('transferred_to_receiver', 0))} | "
            f"{usdc_human(p.get('redeem_estimate', 0))} | "
            f"{p['pnl_human']} |"
        )
    lines.append("")

    # Platform fee revenue
    platform = next((p for p in report["pnl_per_actor"] if p["role"] == "Platform"), None)
    if platform:
        revenue = int(platform["usdc_final"]) - int(platform["usdc_start"])
        lines.append("## Platform Fee Revenue")
        lines.append("")
        lines.append(
            f"Контракт CTFExchange берёт **taker fee 50 bps (0.5%)** с каждой "
            f"сделки и отправляет на адрес FeeReceiver. За тестовую сессию "
            f"платформа заработала: **{usdc_human(revenue)} USDC**."
        )
        lines.append("")

    lines.append("## Volume per Market")
    lines.append("")
    lines.append("| Market | Attempts | Placed | Skipped (empty book) | Errors | Notional USDC |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for v in report["volume_per_market"]:
        lines.append(
            f"| {v['question'][:35]} | {v['trade_attempts']} | {v['trades_placed']} | {v['skipped_empty_book']} | {v['errors']} | {usdc_human(v['notional_usdc'])} |"
        )
    lines.append("")

    lines.append("## Withdrawal Summary")
    lines.append("")
    lines.append("| Role | Orders cancelled | Markets redeemed | USDC transferred |")
    lines.append("| --- | --- | --- | --- |")
    for w in report["withdrawal_summary"]:
        lines.append(
            f"| {w['role']} | {w['orders_cancelled']} | {w['markets_redeemed']} | {usdc_human(w['usdc_transferred'])} |"
        )
    lines.append("")

    stats = report.get("trading_activity") or {}
    actor_stats = {k: v for k, v in stats.items() if k != "_diagnostics"} if stats else {}
    diag = stats.get("_diagnostics") if isinstance(stats, dict) else None

    if diag:
        lines.append("## System-wide Matching Diagnostics")
        lines.append("")
        lines.append(f"- Total orders ever recorded in DB: **{diag['total_orders_in_db']}**")
        lines.append(f"- Total trades ever recorded in DB: **{diag['total_trades_in_db']}**")
        lines.append(f"- Orders by status: `{diag['orders_by_status_global']}`")
        lines.append(f"- Orders by side (0=BUY, 1=SELL): `{diag['orders_by_side_global']}`")
        lines.append(f"- Trades by kind: `{diag['trades_by_kind_global']}`")
        lines.append("")
        # Подсказка по интерпретации
        total_trades = diag.get("total_trades_in_db", 0)
        filled = diag.get("orders_by_status_global", {}).get("FILLED", 0)
        cancelled = diag.get("orders_by_status_global", {}).get("CANCELLED", 0)
        if total_trades > 0:
            lines.append(
                f"Matching engine работает: {total_trades} trade'ов. "
                f"Большое количество CANCELLED ({cancelled}) это нормально и означает что MM "
                "переразмещает ордера каждый цикл refresh."
            )
        else:
            lines.append(
                "**Внимание**: ни одного trade'а не зафиксировано. "
                "Matching engine не работает либо все ордера попадают в стакан как лимиты без пересечения."
            )
        lines.append("")

    if actor_stats:
        lines.append("## Trading Activity per Actor")
        lines.append("")
        lines.append("| Role | Orders placed | Open | Filled | Partial | Cancelled | Expired | Trades |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for role, s in actor_stats.items():
            ob = s["orders_by_status"]
            lines.append(
                f"| {role} | {s['orders_placed_total']} | "
                f"{ob.get('open', 0)} | {ob.get('filled', 0)} | "
                f"{ob.get('partial', 0)} | {ob.get('cancelled', 0)} | "
                f"{ob.get('expired', 0)} | {s['trades_count']} |"
            )
        lines.append("")
        lines.append("## Cash Flow from Trading (per Actor)")
        lines.append("")
        lines.append("| Role | USDC from sells | USDC on buys | Net | Notional offered |")
        lines.append("| --- | --- | --- | --- | --- |")
        for role, s in actor_stats.items():
            lines.append(
                f"| {role} | {usdc_human(s['usdc_received_from_sells'])} | "
                f"{usdc_human(s['usdc_spent_on_buys'])} | "
                f"{usdc_human(s['usdc_net_from_trading'])} | "
                f"{usdc_human(s['orders_notional_offered_usdc'])} |"
            )
        lines.append("")

    return "\n".join(lines)


def print_summary(report: dict) -> None:
    inv = report["invariants"]
    print("\n" + "=" * 60)
    print("Integration Test Summary")
    print("=" * 60)

    checks = [
        ("USDC supply stable          ", inv["usdc_total_supply_unchanged"]),
        ("USDC accounted at start     ", inv["usdc_accounted_for_at_start"]),
        ("USDC accounted at final     ", inv["usdc_accounted_for_at_final"]),
        ("Receiver balance correct    ", inv["external_receiver_matches_transfers"]),
        ("No dangling orders          ", inv["no_dangling_orders"]),
        ("All trades settled on-chain ", inv["all_trades_settled"]),
        ("All attempts placed         ", inv["all_attempts_placed"]),
        ("All markets resolved        ", inv["all_markets_resolved"]),
        ("CTF pairs balanced          ", inv["ctf_pair_balanced"]),
        ("No backend 500 errors       ", inv["no_backend_500_errors"]),
        ("Platform fee sane           ", inv["platform_fee_sane"]),
    ]
    all_ok = all(passed for _, passed in checks)

    print(f"  Status: {'PASS' if all_ok else 'FAIL'}")
    print(f"  Trade attempts: {report['summary']['trade_attempts']}")
    print(f"  Trades placed:  {report['summary']['trades_placed']}")
    print()
    for label, passed in checks:
        print(f"  {label}: {passed}")

    if not inv["no_dangling_orders"]:
        print(
            f"      open={inv['open_orders_count']} "
            f"partial={inv['partial_orders_count']}"
        )
    if not inv["no_backend_500_errors"]:
        print(f"      500_count={inv['backend_500_count']}")
        for s in inv.get("backend_500_sample", []):
            print(f"      sample: {s}")
    print()

    print("  P&L breakdown:")
    print(f"    {'Role':<18} {'Trading':>11} {'Transfer':>11} {'Redeem':>11} {'Op diff':>11}")
    for p in report["pnl_per_actor"]:
        print(
            f"    {p['role']:<18} "
            f"{usdc_human(p.get('trading_pnl', 0)):>11} "
            f"{usdc_human(p.get('transferred_to_receiver', 0)):>11} "
            f"{usdc_human(p.get('redeem_estimate', 0)):>11} "
            f"{p['pnl_human']:>11}"
        )
    print()

    print(
        f"  Platform fee revenue: {usdc_human(inv['platform_fee_revenue'])} USDC "
        f"(max expected at 50bps: {usdc_human(inv['platform_fee_max_expected'])})"
    )
    print()
    print("  Volume per market:")
    for v in report["volume_per_market"]:
        print(f"    {v['question'][:40]:<40} {v['trades_placed']:>3} trades · {usdc_human(v['notional_usdc'])} USDC")
    print()
    stats = report.get("trading_activity") or {}
    diag = stats.get("_diagnostics") if isinstance(stats, dict) else None
    if diag:
        print("  System-wide diagnostics:")
        print(f"    total orders in DB        : {diag['total_orders_in_db']}")
        print(f"    total trades in DB        : {diag['total_trades_in_db']}")
        print(f"    trades settled on-chain   : {diag.get('trades_settled_on_chain', 0)}")
        print(f"    trades with tx_hash       : {diag.get('trades_with_tx_hash', 0)}")
        print(f"    orders by status          : {diag['orders_by_status_global']}")
        print(f"    orders by side (0=BUY)    : {diag['orders_by_side_global']}")
        print(f"    trades by kind            : {diag['trades_by_kind_global']}")
        print()
    if stats:
        print("  Trading activity (orders placed → filled · net cash from trading):")
        for role, s in stats.items():
            if role == "_diagnostics":
                continue
            ob = s["orders_by_status"]
            filled_total = ob.get("filled", 0) + ob.get("partial", 0)
            print(
                f"    {role:<18} placed={s['orders_placed_total']:>3}  "
                f"filled={filled_total:>3}  trades={s['trades_count']:>3}  "
                f"net={usdc_human(s['usdc_net_from_trading']):>10} USDC"
            )
        print()
    print("  Report files:")
    print("    .local-state/integration-report.json")
    print("    .local-state/integration-report.md")
    print("=" * 60)
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()

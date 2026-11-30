"""One scheduled run: analyse each stock with TradingAgents on Claude, then trade the Alpaca paper account.

    python -m bot.run            # normal run (obeys config.yaml)
    DRY_RUN=true python -m bot.run   # analyse and report, place no orders
    FORCE=true python -m bot.run     # ignore the run-day / market-closed / budget checks
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import yaml

from bot.broker import NY, AlpacaPaper, FakeBroker
from bot.policy import DEFAULT_COST_PER_DECISION, choose_cadence, cost_usd, is_run_day, plan_order

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state"


def env_flag(name: str):
    v = os.environ.get(name, "").strip().lower()
    return None if v == "" else v in ("1", "true", "yes")


def load_json(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def save_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1))


def last_close(ticker: str) -> float:
    import yfinance as yf

    closes = yf.Ticker(ticker).history(period="7d")["Close"].dropna()
    if closes.empty:
        raise RuntimeError(f"no recent price for {ticker}")
    return float(closes.iloc[-1])


def section(text: str, name: str, limit: int = 600) -> str:
    m = re.search(rf"\*\*{name}\*\*:?\s*(.+?)(?=\n\s*[-*]*\s*\*\*[A-Z][^*]+\*\*|\Z)", text or "", re.S)
    return (m.group(1).strip() if m else "").replace("\n", " ")[:limit]


def build_graph(cfg: dict):
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    work = Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir())) / "tradingagents"
    c = DEFAULT_CONFIG.copy()
    c.update({
        "llm_provider": cfg["llm"]["provider"],
        "quick_think_llm": cfg["llm"]["quick_model"],
        "deep_think_llm": cfg["llm"]["deep_model"],
        "results_dir": str(work / "results"),
        "data_cache_dir": str(work / "cache"),
        "memory_log_path": str(STATE / "memory" / "trading_memory.md"),
        "llm_max_retries": 8,  # new API accounts have low rate limits; ride out 429s
    })
    return TradingAgentsGraph(config=c)


def main() -> int:
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    dry_run = env_flag("DRY_RUN")
    dry_run = cfg.get("dry_run", True) if dry_run is None else dry_run
    force = bool(env_flag("FORCE"))
    if not cfg.get("enabled", True):
        print("Kill switch is on (enabled: false in config.yaml). Nothing to do.")
        return 0

    today = datetime.now(NY).date()
    tickers = [t.upper() for t in cfg["tickers"]]
    n = len(tickers)
    keys = os.environ.get("ALPACA_API_KEY") and os.environ.get("ALPACA_SECRET_KEY")
    if keys:
        broker = AlpacaPaper()
    elif dry_run:
        print("No Alpaca keys: dry run against an empty $1,000 test account.")
        broker = FakeBroker(equity=float(cfg["start_capital"]))
    else:
        print("Alpaca keys missing and dry_run is off: refusing to continue.")
        return 1

    if not force and not broker.market_open_today(today):
        print(f"{today}: US market closed today. Nothing to do.")
        return 0

    # --- budget and cadence ---
    usage = load_json(STATE / "usage.json", {})
    month = today.strftime("%Y-%m")
    total_usd = sum(m["usd"] for m in usage.values())
    total_dec = sum(m["decisions"] for m in usage.values())
    cpd = total_usd / total_dec if total_dec >= 3 else DEFAULT_COST_PER_DECISION
    budget = float(cfg["monthly_budget_usd"])
    cadence = choose_cadence(cfg["cadence"], n, budget, cpd)
    spent = usage.get(month, {}).get("usd", 0.0)
    print(f"{today} · cadence {cadence} ({cfg['cadence']}) · ~${cpd:.2f}/decision · month spend ${spent:.2f} of ${budget:.0f}")
    if not force and not is_run_day(cadence, today.weekday()):
        print("Not a run day for this cadence. Nothing to do.")
        return 0
    if not force and spent + n * cpd > budget:
        print("Monthly Claude budget would be exceeded. Skipping until next month.")
        return 0

    # --- sleeves: equal slice of the start capital per stock ---
    sleeves = load_json(STATE / "sleeves.json", None)
    if sleeves is None or sorted(sleeves["alloc"]) != sorted(tickers):
        sleeves = {"start_date": today.isoformat(), "alloc": {t: round(cfg["start_capital"] / n, 2) for t in tickers},
                   "start_prices": {}}
    start_date = datetime.fromisoformat(sleeves["start_date"]).date()

    from langchain_core.callbacks import get_usage_metadata_callback
    from tradingagents.portfolio import PortfolioContext

    # The agents see the whole $1,000 account (all cash, all positions), so a $200 slice is not
    # dismissed as "too small to act on". Sizing still happens per slice in plan_order().
    positions, sleeve_cash = {}, {}
    for t in tickers:
        if not dry_run:
            broker.cancel_open_orders(t)
        positions[t] = broker.position(t)
        sleeve_cash[t] = max(sleeves["alloc"][t] - broker.net_filled_cash(t, start_date), 0.0)
    book = PortfolioContext.model_validate({
        "cash": round(sum(sleeve_cash.values()), 2), "currency": "USD",
        "positions": [{"ticker": t, "quantity": round(p.qty, 6), "average_price": p.avg_price}
                      for t, p in positions.items() if p.qty > 1e-9]})

    graph = build_graph(cfg)
    lim = cfg["limits"]
    rows, run_usd = [], 0.0
    for t in tickers:
        t0 = time.time()
        row = {"date": today.isoformat(), "ticker": t, "mode": "dry run" if dry_run else "paper"}
        try:
            price = last_close(t)
            sleeves["start_prices"].setdefault(t, price)
            pos = positions[t]
            with get_usage_metadata_callback() as cb:
                state, rating = graph.propagate(t, today.isoformat(), portfolio=book)
            usd = cost_usd(cb.usage_metadata)
            run_usd += usd
            plan = plan_order(str(rating), pos.qty, price, sleeve_cash[t],
                              max_order_usd=float(lim["max_order_usd"]), min_trade_usd=float(lim["min_trade_usd"]),
                              fractionable=broker.fractionable(t))
            order_id = broker.submit(t, plan) if (not dry_run and plan["action"] != "none") else ""
            row.update(plan, order_id=order_id, cost_usd=round(usd, 3), minutes=round((time.time() - t0) / 60, 1),
                       summary=section(state.get("final_trade_decision", ""), "Executive Summary"))
        except Exception as exc:  # one stock failing must not stop the others
            row.update(rating="ERROR", action="none", note=str(exc)[:300])
        rows.append(row)
        print(f"  {t}: {row.get('rating')} -> {row.get('action')} {row.get('note', '')}", flush=True)
        # stop early if this run alone pushes the month over budget
        if not force and spent + run_usd > budget:
            print("Budget reached mid-run; remaining stocks skipped.")
            break

    # --- persist state ---
    m = usage.setdefault(month, {"usd": 0.0, "decisions": 0})
    m["usd"] = round(m["usd"] + run_usd, 4)
    m["decisions"] += sum(1 for r in rows if r.get("rating") not in (None, "ERROR"))
    save_json(STATE / "usage.json", usage)
    if not dry_run:
        save_json(STATE / "sleeves.json", sleeves)
    write_ledger(rows)
    write_report(today, cadence, rows, run_usd, m["usd"], budget, broker, sleeves, dry_run)
    return 0


def write_ledger(rows):
    path = STATE / "ledger.csv"
    cols = ["date", "ticker", "mode", "rating", "price", "current_weight", "target_weight", "action", "notional",
            "qty", "sleeve_value", "order_id", "cost_usd", "minutes", "note"]
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


def write_report(today, cadence, rows, run_usd, month_usd, budget, broker, sleeves, dry_run):
    lines = [f"# TradingAgents demo · {today} · {'DRY RUN – no orders' if dry_run else 'Alpaca paper account'}", "",
             f"Cadence: {cadence} · Claude spend this run ${run_usd:.2f} · this month ${month_usd:.2f} of ${budget:.0f}", ""]
    try:
        equity = broker.equity()
        bh = sum(sleeves["alloc"][t] / p * last_close(t) for t, p in sleeves["start_prices"].items())
        lines += [f"Account equity **${equity:,.2f}** · buy & hold of the same basket since {sleeves['start_date']}: "
                  f"**${bh:,.2f}**", ""]
        with (STATE / "equity.csv").open("a") as f:
            f.write(f"{today},{equity:.2f},{bh:.2f}\n")
    except Exception as exc:
        lines += [f"(equity snapshot unavailable: {exc})", ""]
    lines += ["| Stock | Call | In stock before → after | Order | Sleeve value | Claude cost |", "|---|---|---|---|---|---|"]
    for r in rows:
        order = {"buy": f"buy ${r.get('notional', 0):,.2f}", "sell": f"sell {r.get('qty', 0):g} sh",
                 "sell_all": "sell all", "none": "none"}.get(r.get("action"), "none")
        lines.append(f"| {r['ticker']} | {r.get('rating', '')} | {r.get('current_weight', 0):.0%} → "
                     f"{r.get('target_weight', 0):.0%} | {order} | ${r.get('sleeve_value', 0):,.2f} | "
                     f"${r.get('cost_usd', 0):.2f} |")
    lines.append("")
    for r in rows:
        if r.get("summary") or r.get("note"):
            lines.append(f"- **{r['ticker']}** – {r.get('summary') or r.get('note')}")
    text = "\n".join(lines) + "\n"
    out = STATE / "reports" / f"{today}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(text)
    print(text)


if __name__ == "__main__":
    sys.exit(main())

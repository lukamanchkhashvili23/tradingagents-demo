"""Build the board dashboard: one self-contained page (site/index.html) and its data (site/data.json).

Sources, all read-only:
  - the Alpaca *paper* account (GET requests only; the keys come from env and are used only inside GitHub Actions)
  - Alpaca market data, for live buy & hold prices (optional; the nightly figure is used without it)
  - the bot's state/ files and config.yaml (never written)

    python -m dashboard.build                                    # live: needs ALPACA_API_KEY / ALPACA_SECRET_KEY
    python -m dashboard.build --fake dashboard/sample_data.json  # local preview: no network, no keys

The page shows finished numbers only. No key, account number or order id is ever written to site/.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
NY = ZoneInfo("America/New_York")  # on Windows this needs `pip install tzdata`

PAPER_API = "https://paper-api.alpaca.markets"  # paper trading endpoint only, never the live one
DATA_API = "https://data.alpaca.markets"        # market data (prices), read-only

BANNER = "Paper-money test – no real funds – not investment advice."
MINUS = "−"


# ---------------------------------------------------------------- Alpaca (read-only)

class AlpacaReader:
    """GET-only client. It has no method that can place, change or cancel an order."""

    def __init__(self, key: str, secret: str):
        self._headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret,
                         "Accept": "application/json", "User-Agent": "tradingagents-dashboard"}

    def get(self, base: str, path: str, params: dict | None = None):
        url = base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        for attempt in range(3):
            req = urllib.request.Request(url, headers=self._headers, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(3 * (attempt + 1))
                    continue
                raise RuntimeError(f"Alpaca {path} answered HTTP {exc.code}") from None
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt < 2:
                    time.sleep(3 * (attempt + 1))
                    continue
                raise RuntimeError(f"Alpaca {path} unreachable: {getattr(exc, 'reason', exc)}") from None


def fetch_alpaca(key: str, secret: str, tickers: list[str]) -> dict:
    api = AlpacaReader(key, secret)
    raw = {"account": api.get(PAPER_API, "/v2/account")}
    if not str(raw["account"].get("account_number", "")).startswith("PA"):
        raise RuntimeError("This is not an Alpaca paper account - refusing to build.")
    raw["positions"] = api.get(PAPER_API, "/v2/positions")
    raw["activities"] = api.get(PAPER_API, "/v2/account/activities",
                                {"activity_types": "FILL", "direction": "desc", "page_size": 100})
    optional = {
        "portfolio_history": (PAPER_API, "/v2/account/portfolio/history", {"period": "1M", "timeframe": "1D"}),
        "clock": (PAPER_API, "/v2/clock", None),
        "latest_trades": (DATA_API, "/v2/stocks/trades/latest", {"symbols": ",".join(tickers), "feed": "iex"}),
    }
    for name, (base, path, params) in optional.items():
        if name == "latest_trades" and not tickers:
            continue
        try:
            raw[name] = api.get(base, path, params)
        except RuntimeError as exc:
            print(f"warning: {exc} - building without it", file=sys.stderr)
    return raw


# ---------------------------------------------------------------- state/ files (read-only)

def read_config(path: Path) -> dict:
    """The few numbers the page needs from config.yaml (no YAML library needed)."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""

    def number(key: str, default: float) -> float:
        m = re.search(rf"^{key}:\s*([\d.]+)", text, re.M)
        return float(m.group(1)) if m else default

    m = re.search(r"^tickers:\s*\[([^\]]*)\]", text, re.M)
    tickers = [t.strip().strip("'\"").upper() for t in m.group(1).split(",") if t.strip()] if m else []
    return {"start_capital": number("start_capital", 1000.0),
            "monthly_budget_usd": number("monthly_budget_usd", 100.0),
            "tickers": tickers}


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def read_equity(path: Path) -> dict[str, tuple[float, float]]:
    """date -> (account equity, buy & hold value). No header; when a date appears twice the later row wins."""
    out: dict[str, tuple[float, float]] = {}
    if not path.exists():
        return out
    for row in csv.reader(path.read_text(encoding="utf-8").splitlines()):
        try:
            day = date.fromisoformat(row[0].strip()).isoformat()
            out[day] = (float(row[1]), float(row[2]))
        except (IndexError, ValueError):
            continue  # blank, header or broken line
    return dict(sorted(out.items()))


def read_ledger(path: Path) -> list[dict]:
    """Ledger rows from real paper runs; check runs (mode 'dry run') are dropped."""
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if (r.get("mode") or "").strip().lower() != "dry run"]


_ABBREV = re.compile(r"(?:\b[A-Za-z]\.){1,3}$|\b(?:vs|e\.g|i\.e|approx|est|etc|Inc|Corp|Co|No|Mr|Ms|Dr|St)\.$")


def first_sentence(text: str, limit: int = 240) -> str:
    """The opening sentence of the agents' reasoning, capped at `limit` characters."""
    text = " ".join((text or "").split())
    end = len(text)
    for m in re.finditer(r"[.!?](?=\s+[A-Z(\"'])", text):
        if not _ABBREV.search(text[: m.end()]):
            end = m.end()
            break
    sentence = text[:end]
    if len(sentence) > limit:
        sentence = sentence[:limit].rsplit(" ", 1)[0].rstrip(",;:–-—") + "…"
    elif end == len(text) and text and text[-1] not in ".!?)":
        sentence += "…"  # the bot cuts reasoning at 600 characters, often mid-sentence
    return sentence


_ROW = re.compile(r"^\|\s*([A-Z][A-Z.\-]{0,9})\s*\|\s*([^|]*?)\s*\|\s*([^|]*?)\s*\|\s*([^|]*?)\s*\|")
_BULLET = re.compile(r"^-\s+\*\*([A-Z][A-Z.\-]{0,9})\*\*\s*[–—-]\s*(.+)$")


def parse_report(text: str) -> dict:
    """Calls, share of slice held after the call, order and reasoning from one state/reports/*.md file."""
    lines = (text or "").splitlines()
    items, reasons = [], {}
    for line in lines:
        if m := _ROW.match(line):
            ticker, call, weights, order = m.groups()
            pcts = re.findall(r"(\d+(?:\.\d+)?)\s*%", weights)
            items.append({"ticker": ticker, "call": call, "share_after": float(pcts[-1]) / 100 if pcts else None,
                          "order": order})
        elif m := _BULLET.match(line.strip()):
            reasons[m.group(1)] = m.group(2).strip()
    for item in items:
        full = reasons.get(item["ticker"], "")
        item["summary"] = first_sentence(full)
        rest = full if full.rstrip() != item["summary"].rstrip("…").rstrip() else ""
        item["detail"] = (rest + ("…" if rest and rest[-1] not in ".!?)" else "")) if rest else ""
    return {"dry_run": bool(lines) and "DRY RUN" in lines[0].upper(), "items": items}


def _order_text(row: dict) -> str:
    action = (row.get("action") or "none").strip()
    try:
        if action == "buy":
            return f"buy ${float(row.get('notional') or 0):,.2f}"
        if action == "sell":
            return f"sell {float(row.get('qty') or 0):g} sh"
    except ValueError:
        pass
    return {"sell_all": "sell all"}.get(action, "none")


def latest_calls(reports_dir: Path, ledger: list[dict]) -> dict:
    """Newest report file (a later run on the same day overwrites it); the ledger is the fallback."""
    reports = sorted(p for p in reports_dir.glob("*.md") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem)) \
        if reports_dir.exists() else []
    if reports:
        parsed = parse_report(reports[-1].read_text(encoding="utf-8"))
        if parsed["items"]:
            return {"date": reports[-1].stem, "dry_run": parsed["dry_run"], "items": parsed["items"]}
    if ledger:
        day = max(r["date"] for r in ledger)
        items = []
        for r in (r for r in ledger if r["date"] == day):
            try:
                share = float(r.get("target_weight") or 0)
            except ValueError:
                share = None
            items.append({"ticker": r["ticker"], "call": r.get("rating", ""), "share_after": share,
                          "order": _order_text(r), "summary": "", "detail": ""})
        return {"date": day, "dry_run": False, "items": items}
    return {"date": None, "dry_run": False, "items": []}


def load_state(state_dir: Path, config_path: Path) -> dict:
    cfg = read_config(config_path)
    sleeves = read_json(state_dir / "sleeves.json", {}) or {}
    if not sleeves.get("alloc") and cfg["tickers"]:
        sleeves = {**sleeves, "alloc": {t: cfg["start_capital"] / len(cfg["tickers"]) for t in cfg["tickers"]}}
    ledger = read_ledger(state_dir / "ledger.csv")
    return {"config": cfg, "sleeves": sleeves, "equity": read_equity(state_dir / "equity.csv"),
            "usage": read_json(state_dir / "usage.json", {}) or {},
            "calls": latest_calls(state_dir / "reports", ledger)}


# ---------------------------------------------------------------- shaping

def parse_ts(value: str) -> datetime:
    """Alpaca timestamps (RFC 3339, sometimes with nanoseconds) -> aware datetime."""
    m = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?$", value.strip())
    if not m:
        raise ValueError(f"unexpected timestamp: {value!r}")
    tz = m.group(3) or "Z"
    tz = "+00:00" if tz == "Z" else (tz if ":" in tz else tz[:3] + ":" + tz[3:])
    return datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}{tz}")


def ny_date(ts: datetime) -> str:
    return ts.astimezone(NY).date().isoformat()


def history_points(history: dict | None, start_date: str) -> dict[str, float]:
    """Daily closing equity from Alpaca's portfolio history, from the start date on."""
    out = {}
    for ts, equity in zip((history or {}).get("timestamp") or [], (history or {}).get("equity") or []):
        if equity is None or float(equity) <= 0:
            continue  # days before the account was funded
        day = datetime.fromtimestamp(int(ts), NY).date().isoformat()
        if day >= start_date:
            out[day] = round(float(equity), 2)
    return out


def buy_hold_live(sleeves: dict, latest_trades: dict | None) -> tuple[float, str] | None:
    """Buy & hold of the same basket at the latest prices -> (value, trading date of those prices)."""
    trades = (latest_trades or {}).get("trades") or {}
    alloc, start = sleeves.get("alloc") or {}, sleeves.get("start_prices") or {}
    if not alloc or any(t not in trades or not start.get(t) for t in alloc):
        return None
    value = sum(float(alloc[t]) / float(start[t]) * float(trades[t]["p"]) for t in alloc)
    newest = max(parse_ts(trades[t]["t"]) for t in alloc)
    return round(value, 2), ny_date(newest)


def shape_positions(positions: list | None) -> list[dict]:
    rows = [{"symbol": p["symbol"], "qty": float(p["qty"]), "avg_price": float(p["avg_entry_price"]),
             "market_value": float(p["market_value"]), "pl": float(p["unrealized_pl"]),
             "pl_pct": float(p.get("unrealized_plpc") or 0)} for p in positions or []]
    return sorted(rows, key=lambda r: -r["market_value"])


def shape_fills(activities: list | None, limit: int = 15) -> list[dict]:
    """Fills, newest first. Partial fills of one order are merged into one row at the average price."""
    orders: dict[str, dict] = {}
    for a in activities or []:
        if (a.get("activity_type") or "FILL") != "FILL":
            continue
        qty, price, when = float(a["qty"]), float(a["price"]), parse_ts(a["transaction_time"])
        o = orders.setdefault(a.get("order_id") or a.get("id") or str(len(orders)),
                              {"when": when, "symbol": a["symbol"], "side": a["side"], "qty": 0.0, "value": 0.0})
        o["qty"] += qty
        o["value"] += qty * price
        o["when"] = max(o["when"], when)
    rows = []
    for o in sorted(orders.values(), key=lambda o: o["when"], reverse=True)[:limit]:
        rows.append({"date": ny_date(o["when"]), "symbol": o["symbol"],
                     "side": "Buy" if str(o["side"]).lower().startswith("buy") else "Sell",
                     "qty": round(o["qty"], 6), "price": round(o["value"] / o["qty"], 4) if o["qty"] else 0.0,
                     "value": round(o["value"], 2)})
    return rows


def shape(raw: dict, state: dict, now: datetime) -> dict:
    """Everything the page shows, and nothing else (no account number, no order ids)."""
    cfg, sleeves, equity_csv = state["config"], state["sleeves"], state["equity"]
    start_capital = cfg["start_capital"]
    start_date = sleeves.get("start_date") or (min(equity_csv) if equity_csv else ny_date(now))
    account = raw["account"]
    equity_now, cash = float(account["equity"]), float(account["cash"])
    clock = raw.get("clock") or {}

    acct_by_day = {d: a for d, (a, _) in equity_csv.items()}
    acct_by_day.update(history_points(raw.get("portfolio_history"), start_date))
    bh_by_day = {d: b for d, (_, b) in equity_csv.items()}
    last_csv_day = max(equity_csv) if equity_csv else None

    live_day = None
    live = buy_hold_live(sleeves, raw.get("latest_trades"))
    if live and (last_csv_day is None or live[1] > last_csv_day):
        bh_now, bh_day, bh_live = live[0], live[1], True  # prices newer than the last nightly run
        live_day = live[1]
    elif last_csv_day:
        bh_now, bh_day, bh_live = equity_csv[last_csv_day][1], last_csv_day, False
    else:
        bh_now, bh_day, bh_live = None, None, False
    if clock.get("is_open") and clock.get("timestamp"):
        live_day = live_day or ny_date(parse_ts(clock["timestamp"]))
    if live_day:
        acct_by_day[live_day] = equity_now
        if bh_live:
            bh_by_day[live_day] = bh_now

    days = sorted(d for d in set(acct_by_day) | set(bh_by_day) if d >= start_date)
    chart = [{"date": d, "account": acct_by_day.get(d), "buy_hold": bh_by_day.get(d), "live": d == live_day}
             for d in days]

    month = now.astimezone(NY).strftime("%Y-%m")
    used = state["usage"].get(month) or {}

    def iso_utc(value):
        try:
            return parse_ts(value).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if value else None
        except ValueError:
            return None

    return {
        "generated_at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "market": {"is_open": clock.get("is_open"), "next_open": iso_utc(clock.get("next_open")),
                   "next_close": iso_utc(clock.get("next_close"))},
        "start_capital": start_capital,
        "start_date": start_date,
        "stocks": list((sleeves.get("alloc") or {}).keys()) or cfg["tickers"],
        "headline": {
            "equity": round(equity_now, 2),
            "change": round(equity_now - start_capital, 2),
            "change_pct": (equity_now / start_capital - 1) if start_capital else 0.0,
            "buy_hold": bh_now, "buy_hold_day": bh_day, "buy_hold_live": bh_live,
            "vs_buy_hold": round(equity_now - bh_now, 2) if bh_now is not None else None,
            "cash": round(cash, 2),
        },
        "chart": chart,
        "positions": shape_positions(raw.get("positions")),
        "fills": shape_fills(raw.get("activities")),
        "calls": state["calls"],
        "spend": {"month": month, "usd": round(float(used.get("usd") or 0), 2),
                  "decisions": int(used.get("decisions") or 0), "budget": cfg["monthly_budget_usd"]},
    }


# ---------------------------------------------------------------- rendering

def esc(value) -> str:
    return html.escape(str(value), quote=True)


def money(x: float | None, signed: bool = False) -> str:
    if x is None:
        return "–"
    sign = (MINUS if x < 0 else "+") if signed and round(x, 2) != 0 else (MINUS if x < 0 else "")
    return f"{sign}${abs(x):,.2f}"


def pct(x: float, signed: bool = True) -> str:
    sign = (MINUS if x < 0 else "+") if signed and round(x * 100, 2) != 0 else (MINUS if x < 0 else "")
    return f"{sign}{abs(x) * 100:.2f}%"


def qty(x: float) -> str:
    return f"{x:,.4f}".rstrip("0").rstrip(".")


def nice_day(day: str | None, year: bool = True) -> str:
    if not day:
        return "–"
    d = date.fromisoformat(day)
    return f"{d.day} {d:%b}" + (f" {d.year}" if year else "")


def tone(x: float | None) -> str:
    return "" if x is None or round(x, 2) == 0 else ("up" if x > 0 else "down")


def utc_time(iso: str | None, fmt: str = "%-d %b %Y, %H:%M UTC") -> str:
    if not iso:
        return ""
    d = parse_ts(iso)
    return d.strftime(fmt.replace("%-d", str(d.day)))


def chart_html(points: list[dict], start_capital: float) -> str:
    """A wide chart for desktops and a compact one for phones (an SVG scaled down would have unreadable labels)."""
    if not points:
        return '<div class="empty">The chart starts after the first run.</div>'
    return (chart_svg(points, start_capital, size=(720, 290, 62, 18, 14, 34), max_ticks=7, css="wide") +
            chart_svg(points, start_capital, size=(360, 250, 50, 10, 12, 28), max_ticks=4, css="narrow"))


def chart_svg(points: list[dict], start_capital: float, size=(720, 290, 62, 18, 14, 34), max_ticks: int = 7,
              css: str = "wide") -> str:
    W, H, L, R, T, B = size
    values = [v for p in points for v in (p["account"], p["buy_hold"]) if v is not None] + [start_capital]
    lo, hi = min(values), max(values)
    span = max(hi - lo, start_capital * 0.01)
    raw_step = span / 4
    mag = 10 ** len(str(int(raw_step))) / 10 if raw_step >= 1 else 0.1
    step = next(m * mag for m in (1, 2, 5, 10) if m * mag >= raw_step)
    y0, y1 = (lo // step) * step, -((-hi) // step) * step
    if y1 - y0 < step * 2:
        y0, y1 = y0 - step, y1 + step
    n = len(points)

    def x(i):
        return L + (W - L - R) * (i / (n - 1) if n > 1 else 0.5)

    def y(v):
        return T + (H - T - B) * (1 - (v - y0) / (y1 - y0))

    out = [f'<svg class="chart {css}" viewBox="0 0 {W} {H}" role="img" '
           'aria-label="Account value against buy and hold since the start">']
    v = y0
    while v <= y1 + 1e-9:
        out.append(f'<line x1="{L}" x2="{W - R}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grid"/>'
                   f'<text x="{L - 8}" y="{y(v) + 4:.1f}" class="ytick">${v:,.0f}</text>')
        v += step
    sy = y(start_capital)
    out.append(f'<line x1="{L}" x2="{W - R}" y1="{sy:.1f}" y2="{sy:.1f}" class="start"/>'
               f'<text x="{W - R}" y="{sy - 6:.1f}" class="startlabel">${start_capital:,.0f} start</text>')
    every = max(1, -(-n // max_ticks))
    for i, p in enumerate(points):
        if i % every == 0 or i == n - 1:
            label = "Now" if p.get("live") else nice_day(p["date"], year=False)
            anchor = "end" if (i == n - 1 and n > 1) else ("start" if i == 0 and n > 1 else "middle")
            out.append(f'<text x="{x(i):.1f}" y="{H - 10}" class="xtick" text-anchor="{anchor}">{esc(label)}</text>')
    for key, cls, name in (("buy_hold", "bh", "Buy & hold"), ("account", "ai", "AI account")):
        pts = [(x(i), y(p[key]), p) for i, p in enumerate(points) if p[key] is not None]
        if len(pts) > 1:
            out.append(f'<polyline class="{cls}" points="{" ".join(f"{a:.1f},{b:.1f}" for a, b, _ in pts)}"/>')
        for a, b, p in pts:
            when = "now" if p.get("live") else nice_day(p["date"])
            out.append(f'<circle class="{cls}" cx="{a:.1f}" cy="{b:.1f}" r="4">'
                       f'<title>{esc(name)}, {esc(when)}: {money(p[key])}</title></circle>')
    out.append("</svg>")
    return "".join(out)


def _positions_html(rows: list[dict]) -> str:
    if not rows:
        return '<div class="empty">No open positions – the whole account is in cash.</div>'
    body = "".join(
        f'<tr><td class="sym">{esc(r["symbol"])}</td><td class="num">{qty(r["qty"])}</td>'
        f'<td class="num">{money(r["avg_price"])}</td><td class="num">{money(r["market_value"])}</td>'
        f'<td class="num {tone(r["pl"])}">{money(r["pl"], signed=True)}'
        f'<span class="small"> {pct(r["pl_pct"])}</span></td></tr>' for r in rows)
    tot_mv, tot_pl = sum(r["market_value"] for r in rows), sum(r["pl"] for r in rows)
    return ('<div class="scroll"><table><thead><tr><th>Stock</th><th class="num">Quantity</th>'
            '<th class="num">Avg price</th><th class="num">Market value</th><th class="num">Profit / loss</th>'
            f'</tr></thead><tbody>{body}</tbody><tfoot><tr><td>Total</td><td></td><td></td>'
            f'<td class="num">{money(tot_mv)}</td><td class="num {tone(tot_pl)}">{money(tot_pl, signed=True)}</td>'
            '</tr></tfoot></table></div>')


def _fills_html(rows: list[dict]) -> str:
    if not rows:
        return ('<div class="empty">No trades yet. The AI places orders after the US close; '
                'they fill at the next market open.</div>')
    body = "".join(
        f'<tr><td>{nice_day(r["date"], year=False)}<span class="yr"> {r["date"][:4]}</span></td>'
        f'<td class="sym">{esc(r["symbol"])}</td>'
        f'<td><span class="side {r["side"].lower()}">{esc(r["side"])}</span></td>'
        f'<td class="num">{qty(r["qty"])}</td><td class="num">{money(r["price"])}</td>'
        f'<td class="num">{money(r["value"])}</td></tr>' for r in rows)
    return ('<div class="scroll"><table><thead><tr><th>Date</th><th>Stock</th><th>Side</th>'
            '<th class="num">Quantity</th><th class="num">Fill price</th><th class="num">Value</th></tr></thead>'
            f'<tbody>{body}</tbody></table></div>')


def _chip(call: str) -> str:
    c = call.strip().lower()
    kind = "buy" if c in ("buy", "overweight") else "sell" if c in ("sell", "underweight") else \
        "err" if c == "error" else "hold"
    return f'<span class="chip {kind}">{esc(call or "–")}</span>'


def _calls_html(calls: dict) -> str:
    if not calls.get("items"):
        return '<div class="empty">No AI calls yet. The first run report will appear here.</div>'
    note = ('<p class="note warn">This was a check run – the calls were made but no orders were placed.</p>'
            if calls.get("dry_run") else "")
    cards = []
    for it in calls["items"]:
        share = "–" if it.get("share_after") is None else f'{it["share_after"]:.0%}'
        order = it.get("order") or "none"
        order_txt = "no order" if order == "none" else f"order: {esc(order)}"
        detail = (f'<details><summary>Full reasoning</summary><p>{esc(it["detail"])}</p></details>'
                  if it.get("detail") else "")
        summary = f'<p>{esc(it["summary"])}</p>' if it.get("summary") else ""
        cards.append(f'<article class="call"><div class="call-head"><span class="ticker">{esc(it["ticker"])}</span>'
                     f'{_chip(it.get("call", ""))}<span class="meta">{share} of its slice in the stock · '
                     f'{order_txt}</span></div>{summary}{detail}</article>')
    return note + '<div class="calls">' + "".join(cards) + "</div>"


CSS = """
:root{--navy:#1A2340;--blue:#4A55D6;--orange:#C2410C;--card:#EEF0FB;--muted:#596079;--line:#DADDF0;
--up:#15803D;--down:#B91C1C;color-scheme:light}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:#fff;color:var(--navy);font:15px/1.45 "Liberation Sans",Arial,Helvetica,sans-serif}
main{max-width:980px;margin:0 auto;padding:22px 16px 28px}
header{border-bottom:3px solid var(--navy);padding-bottom:12px}
.top{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;justify-content:space-between}
h1{font-size:23px;line-height:1.2;margin:0}
.kicker{font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:var(--blue);margin-bottom:4px}
.sub{color:var(--muted);font-size:13.5px;margin-top:6px}
.pills{display:flex;flex-wrap:wrap;gap:6px}
.pill{display:inline-block;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:700;white-space:nowrap}
.pill.open{background:#DCFCE7;color:#14532D}.pill.closed,.pill.paper{background:var(--card);color:var(--navy)}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin:18px 0 6px}
.card{background:var(--card);border-radius:10px;padding:14px 16px}
.label{font-size:11.5px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);font-weight:700}
.value{font-size:27px;font-weight:700;margin-top:4px;font-variant-numeric:tabular-nums;white-space:nowrap}
.card .note{font-size:12.5px;color:var(--muted);margin-top:3px}
.up{color:var(--up)}.down{color:var(--down)}
section{margin-top:28px}
h2{font-size:16.5px;margin:0 0 10px;padding-bottom:6px;border-bottom:1px solid var(--line)}
h2 .h2sub{font-weight:400;color:var(--muted);font-size:13.5px}
.legend{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:13px;margin-bottom:6px}
.legend span{display:inline-flex;align-items:center;gap:6px}
.sw{display:inline-block;width:18px;height:3px;border-radius:2px}
.sw.ai{background:var(--blue)}.sw.bh{background:var(--orange)}
.sw.start{background:repeating-linear-gradient(90deg,var(--navy) 0 5px,transparent 5px 9px)}
svg{width:100%;height:auto;display:block}
svg.narrow{display:none}
.nowrap{white-space:nowrap}
svg .grid{stroke:var(--line);stroke-width:1}
svg .start{stroke:var(--navy);stroke-width:1.5;stroke-dasharray:6 5}
svg text{font-family:"Liberation Sans",Arial,sans-serif;fill:var(--muted);font-size:10.5px}
svg .ytick{text-anchor:end}
svg .startlabel{text-anchor:end;fill:var(--navy);font-weight:700}
svg polyline{fill:none;stroke-width:3;stroke-linejoin:round;stroke-linecap:round}
svg polyline.ai{stroke:var(--blue)}svg polyline.bh{stroke:var(--orange)}
svg circle.ai{fill:var(--blue)}svg circle.bh{fill:var(--orange)}
svg circle{stroke:#fff;stroke-width:1.5}
.scroll{overflow-x:auto;-webkit-overflow-scrolling:touch}
table{width:100%;border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums}
th{text-align:left;font-size:11.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em;
padding:6px 8px;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:9px 8px;border-bottom:1px solid var(--line);white-space:nowrap}
tfoot td{font-weight:700;border-bottom:0}
.num{text-align:right}
.sym{font-weight:700}
.small{font-size:12px;opacity:.85}
.side{font-weight:700}.side.buy{color:var(--up)}.side.sell{color:var(--down)}
.empty{background:var(--card);border-radius:10px;padding:14px 16px;color:var(--muted)}
.note{font-size:13px;color:var(--muted);margin:0 0 10px}
.note.warn{color:var(--orange);font-weight:700}
.calls{display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:10px}
.call{border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.call-head{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center}
.ticker{font-weight:700;font-size:16px}
.meta{font-size:12.5px;color:var(--muted)}
.chip{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:700}
.chip.buy{background:#DCFCE7;color:#14532D}.chip.sell{background:#FEE2E2;color:#7F1D1D}
.chip.hold{background:var(--card);color:var(--navy)}.chip.err{background:#FEF3C7;color:#78350F}
.call p{margin:8px 0 0;font-size:14px}
details summary{cursor:pointer;color:var(--blue);font-size:13px;margin-top:6px}
details p{color:var(--muted);font-size:13px!important}
footer{margin-top:32px;border-top:3px solid var(--navy);padding-top:14px}
.spend{display:flex;flex-wrap:wrap;justify-content:space-between;gap:4px 12px;font-size:14px}
.bar{height:8px;background:var(--card);border-radius:4px;overflow:hidden;margin:8px 0 4px}
.bar span{display:block;height:100%;background:var(--blue)}
.banner{margin-top:16px;background:var(--navy);color:#fff;border-radius:8px;padding:11px 14px;font-weight:700;
text-align:center}
.fine{font-size:12px;color:var(--muted);margin-top:10px;text-align:center}
@media (max-width:560px){h1{font-size:20px}.value{font-size:22px}td,th{padding:7px 6px}table{font-size:13px}
.cards{grid-template-columns:1fr 1fr;gap:8px}.card{padding:12px}.label{font-size:10.5px}
svg.wide{display:none}svg.narrow{display:block}svg text{font-size:11px}
th{white-space:normal;letter-spacing:0;font-size:10.5px;padding:6px 4px;vertical-align:bottom}
td{padding:8px 4px;font-size:12.5px}.yr{display:none}td .small{display:block}}
@media (max-width:360px){.cards{grid-template-columns:1fr}}
"""

JS = """
(function(){
  function fmt(iso, opts){ try { return new Date(iso).toLocaleString(undefined, opts); } catch(e) { return null; } }
  var full = {day:'numeric', month:'short', year:'numeric', hour:'2-digit', minute:'2-digit', timeZoneName:'short'};
  var short = {weekday:'short', hour:'2-digit', minute:'2-digit', timeZoneName:'short'};
  document.querySelectorAll('time[data-utc]').forEach(function(el){
    var s = fmt(el.getAttribute('data-utc'), el.getAttribute('data-short') ? short : full);
    if (s) el.textContent = s;
  });
})();
"""


def render(data: dict) -> str:
    h, m, spend, calls = data["headline"], data["market"], data["spend"], data["calls"]
    if m.get("is_open") is True:
        market = '<span class="pill open">US market open</span>'
    elif m.get("is_open") is False:
        nxt = (f' · opens <time data-utc="{m["next_open"]}" data-short="1">{utc_time(m["next_open"], "%a %H:%M UTC")}'
               '</time>') if m.get("next_open") else ""
        market = f'<span class="pill closed">US market closed{nxt}</span>'
    else:
        market = ""
    updated = data["generated_at"]
    eq_note = "live value" if m.get("is_open") else "at the last market close"
    if h["buy_hold"] is None:
        bh_note = "available after the first run"
    else:
        when = "at live prices" if h["buy_hold_live"] else f'at the {nice_day(h["buy_hold_day"], year=False)} close'
        bh_note = (f'{when}<br>AI vs buy &amp; hold <b class="nowrap {tone(h["vs_buy_hold"])}">'
                   f'{money(h["vs_buy_hold"], signed=True)}</b>')
    cash_share = h["cash"] / h["equity"] if h["equity"] else 0
    stocks = ", ".join(data["stocks"])
    budget = spend["budget"] or 0
    used = min(spend["usd"] / budget, 1) if budget else 0
    month_name = datetime.strptime(spend["month"], "%Y-%m").strftime("%B %Y")
    calls_title = (f'Latest AI calls <span class="h2sub">· run of {nice_day(calls["date"])}</span>'
                   if calls.get("date") else "Latest AI calls")

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>TradingAgents demo · Vault board dashboard</title>
<style>{CSS}</style>
</head>
<body>
<main>
<header>
  <div class="kicker">Vault · board dashboard</div>
  <div class="top">
    <h1>TradingAgents demo account</h1>
    <div class="pills"><span class="pill paper">Paper money</span>{market}</div>
  </div>
  <div class="sub">AI agents trade a simulated ${data["start_capital"]:,.0f} Alpaca paper account since
  {nice_day(data["start_date"])} · {len(data["stocks"])} stocks ({esc(stocks)}), an equal slice each ·
  Updated <time data-utc="{updated}">{utc_time(updated)}</time></div>
</header>

<div class="cards">
  <div class="card"><div class="label">Account value</div><div class="value">{money(h["equity"])}</div>
    <div class="note">{eq_note}</div></div>
  <div class="card"><div class="label">Since the ${data["start_capital"]:,.0f} start</div>
    <div class="value {tone(h["change"])}">{money(h["change"], signed=True)}</div>
    <div class="note">{pct(h["change_pct"])}</div></div>
  <div class="card"><div class="label">Buy &amp; hold, same {len(data["stocks"])} stocks</div>
    <div class="value">{money(h["buy_hold"])}</div><div class="note">{bh_note}</div></div>
  <div class="card"><div class="label">Cash</div><div class="value">{money(h["cash"])}</div>
    <div class="note">{cash_share:.0%} of the account</div></div>
</div>

<section>
  <h2>Account value vs buy &amp; hold</h2>
  <div class="legend"><span><i class="sw ai"></i>AI account</span><span><i class="sw bh"></i>Buy &amp; hold of
  the same stocks</span><span><i class="sw start"></i>${data["start_capital"]:,.0f} start</span></div>
  {chart_html(data["chart"], data["start_capital"])}
</section>

<section>
  <h2>Positions</h2>
  {_positions_html(data["positions"])}
</section>

<section>
  <h2>Recent trades <span class="h2sub">· fills</span></h2>
  {_fills_html(data["fills"])}
</section>

<section>
  <h2>{calls_title}</h2>
  <p class="note">The share is how much of each stock's slice the AI wants in the stock after its call.
  Orders go in after the US close and fill at the next open.</p>
  {_calls_html(calls)}
</section>

<footer>
  <div class="spend"><span><b>Claude spend, {esc(month_name)}:</b> {money(spend["usd"])} of the
  {money(budget).replace(".00", "")} budget</span><span>{spend["decisions"]} AI calls this month</span></div>
  <div class="bar" role="img" aria-label="{used:.0%} of the monthly budget used"><span style="width:{used * 100:.1f}%">
  </span></div>
  <div class="banner">{esc(BANNER)}</div>
  <div class="fine">Updates after each nightly run and hourly while the US market is open.
  Data: Alpaca paper account and the bot's run reports.</div>
</footer>
</main>
<script>{JS}</script>
</body>
</html>
"""


# ---------------------------------------------------------------- output

def write_site(data: dict, out_dir: Path, secrets: list[str | None]) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {out_dir / "index.html": render(data), out_dir / "data.json": json.dumps(data, indent=1)}
    for path, text in files.items():
        for s in secrets:
            if s and len(s) >= 8 and s in text:
                raise SystemExit(f"Refusing to write {path.name}: it would contain a secret.")
    for path, text in files.items():
        path.write_text(text, encoding="utf-8")
    return list(files)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build the read-only board dashboard.")
    ap.add_argument("--fake", type=Path, help="saved Alpaca responses to use instead of calling Alpaca")
    ap.add_argument("--state", type=Path, default=ROOT / "state", help="the bot's state folder (read-only)")
    ap.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    ap.add_argument("--out", type=Path, default=ROOT / "site")
    args = ap.parse_args(argv)

    state = load_state(args.state, args.config)
    secrets = [os.environ.get("ALPACA_API_KEY"), os.environ.get("ALPACA_SECRET_KEY")]
    if args.fake:
        raw = json.loads(args.fake.read_text(encoding="utf-8"))
    else:
        if not all(secrets):
            print("ALPACA_API_KEY / ALPACA_SECRET_KEY are not set. These live in GitHub secrets; for a local "
                  "preview run: python -m dashboard.build --fake dashboard/sample_data.json", file=sys.stderr)
            return 1
        raw = fetch_alpaca(secrets[0], secrets[1], list((state["sleeves"].get("alloc") or {}).keys()))
    data = shape(raw, state, datetime.now(timezone.utc))
    written = write_site(data, args.out, secrets)
    h = data["headline"]
    bh = "n/a" if h["buy_hold"] is None else f"${h['buy_hold']:,.2f}"
    print(f"Built {', '.join(p.name for p in written)} in {args.out}: equity ${h['equity']:,.2f}, "
          f"buy & hold {bh}, {len(data['positions'])} positions, {len(data['fills'])} fills, "
          f"{len(data['calls']['items'])} calls")
    return 0


if __name__ == "__main__":
    sys.exit(main())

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
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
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
        head = item["summary"] = first_sentence(full)
        if head and not head.endswith("…") and full.startswith(head):
            rest = full[len(head):].strip()  # "Read more" continues where the first sentence ends
        else:
            rest = full if full.rstrip() != head.rstrip("…").rstrip() else ""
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
            "calls": latest_calls(state_dir / "reports", ledger), "ledger": ledger}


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


def call_tracker(ledger: list[dict], tickers: list[str], start_date: str, today: str, slots: int = 22) -> dict:
    """One slot per weekday: the latest `slots` days since the start, padded with upcoming weekdays.
    Each stock gets its call on each day the bot ran (paper runs only; the ledger is already filtered)."""
    calls: dict[str, dict[str, str]] = {t: {} for t in tickers}
    for r in ledger:
        calls.setdefault(r["ticker"], {})[r["date"]] = (r.get("rating") or "").strip()
    days, d, end = [], date.fromisoformat(start_date), date.fromisoformat(today)
    while d <= end:
        if d.weekday() < 5:
            days.append(d.isoformat())
        d += timedelta(days=1)
    days = days[-slots:]
    while len(days) < slots:
        d = date.fromisoformat(days[-1]) + timedelta(days=1) if days else end
        while d.weekday() >= 5:
            d += timedelta(days=1)
        days.append(d.isoformat())
    return {"days": days, "today": today, "rows": [{"ticker": t, "calls": calls.get(t, {})} for t in tickers]}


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
    stocks = list((sleeves.get("alloc") or {}).keys()) or cfg["tickers"]
    positions = shape_positions(raw.get("positions"))
    held = {p["symbol"]: p["market_value"] for p in positions}
    alloc = sleeves.get("alloc") or {}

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
        "stocks": stocks,
        "headline": {
            "equity": round(equity_now, 2),
            "change": round(equity_now - start_capital, 2),
            "change_pct": (equity_now / start_capital - 1) if start_capital else 0.0,
            "buy_hold": bh_now, "buy_hold_day": bh_day, "buy_hold_live": bh_live,
            "vs_buy_hold": round(equity_now - bh_now, 2) if bh_now is not None else None,
            "cash": round(cash, 2),
        },
        "chart": chart,
        "positions": positions,
        "slices": [{"ticker": t, "alloc": float(alloc.get(t) or 0), "value": round(held.get(t, 0.0), 2),
                    "share": held.get(t, 0.0) / float(alloc[t]) if alloc.get(t) else 0.0} for t in stocks],
        "fills": shape_fills(raw.get("activities")),
        "calls": state["calls"],
        "tracker": call_tracker(state.get("ledger") or [], stocks, start_date, ny_date(now)),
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


def money_html(x: float | None, signed: bool = False) -> str:
    """Money with the cents set smaller (the chart readout)."""
    text = money(x, signed)
    if "." not in text:
        return esc(text)
    whole, cents = text.rsplit(".", 1)
    return f'{esc(whole)}<span class="c">.{esc(cents)}</span>'


def pct(x: float, signed: bool = True) -> str:
    sign = (MINUS if x < 0 else "+") if signed and round(x * 100, 2) != 0 else (MINUS if x < 0 else "")
    return f"{sign}{abs(x) * 100:.2f}%"


def points(x: float | None) -> str:
    """A gap in percentage points, e.g. "−2.41 pts"."""
    if x is None:
        return "–"
    sign = "" if round(x, 2) == 0 else ("+" if x > 0 else MINUS)
    return f"{sign}{abs(x):.2f} pts"


def qty(x: float) -> str:
    return f"{x:,.4f}".rstrip("0").rstrip(".")


def nice_day(day: str | None, year: bool = True) -> str:
    if not day:
        return "–"
    d = date.fromisoformat(day)
    return f"{d.day} {d:%b}" + (f" {d.year}" if year else "")


def tone(x: float | None) -> str:
    return "flat" if x is None or round(x, 2) == 0 else ("up" if x > 0 else "down")


def utc_time(iso: str | None, fmt: str = "%-d %b %Y, %H:%M UTC") -> str:
    if not iso:
        return ""
    d = parse_ts(iso)
    return d.strftime(fmt.replace("%-d", str(d.day)))


def call_kind(call: str | None) -> str:
    c = (call or "").strip().lower()
    return ("up" if c in ("buy", "overweight") else "down" if c in ("sell", "underweight") else
            "err" if c == "error" else "flat")


def badge(text: str, kind: str) -> str:
    return f'<span class="bdg {kind}">{esc(text)}</span>'


def delta_badge(x: float | None, text: str) -> str:
    if x is None:
        return ""
    arrow = "▲ " if tone(x) == "up" else "▼ " if tone(x) == "down" else ""
    return f'<span class="bdg {tone(x)}">{arrow}{esc(text)}</span>'


CHEVRON = ('<svg class="chev" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path d="M6 3.5 10.5 8 '
           '6 12.5" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" '
           'stroke-linejoin="round"/></svg>')


def sparkline(values: list, cls: str, W: int = 120, H: int = 34) -> str:
    vals = [v for v in values if v is not None]
    if len(vals) < 2:
        return '<div class="spark-gap"></div>'
    lo, hi = min(vals), max(vals)
    hi = hi if hi > lo else lo + 1
    n = len(vals)
    pts = [(2 + (W - 4) * i / (n - 1), 3 + (H - 6) * (1 - (v - lo) / (hi - lo))) for i, v in enumerate(vals)]
    d = "M" + " L".join(f"{a:.1f},{b:.1f}" for a, b in pts)
    return (f'<svg class="spark {cls}" viewBox="0 0 {W} {H}" preserveAspectRatio="none" aria-hidden="true">'
            f'<path class="sa" d="{d} L{pts[-1][0]:.1f},{H} L{pts[0][0]:.1f},{H} Z"/><path class="sl" d="{d}"/></svg>')


CHART_H, CHART_T, CHART_B = 220, 16, 16


def perf_chart(points: list[dict], start_capital: float) -> tuple[str, list[dict]]:
    """The account line against the start (gains shaded green, losses red) with buy & hold for comparison.
    The SVG stretches to any width without distorting text: all labels and markers are HTML."""
    if not points:
        return '<div class="empty">The chart starts after the first run.</div>', []
    W = 720
    values = [v for p in points for v in (p["account"], p["buy_hold"]) if v is not None] + [start_capital]
    lo, hi = min(values), max(values)
    span = max(hi - lo, start_capital * 0.01)
    lo, hi = lo - span * 0.15, hi + span * 0.15
    n = len(points)

    def xp(i):
        return (i / (n - 1) if n > 1 else 0.5) * 100

    def y(v):
        return CHART_T + (CHART_H - CHART_T - CHART_B) * (1 - (v - lo) / (hi - lo))

    def path(key):
        pts = [(xp(i) * W / 100, y(p[key])) for i, p in enumerate(points) if p[key] is not None]
        return pts, ("M" + " L".join(f"{a:.1f},{b:.1f}" for a, b in pts)) if len(pts) > 1 else ""

    sy = y(start_capital)
    ai_pts, ai_d = path("account")
    _, bh_d = path("buy_hold")
    out = [f'<svg viewBox="0 0 {W} {CHART_H}" preserveAspectRatio="none" aria-hidden="true"><defs>'
           f'<clipPath id="above"><rect x="0" y="0" width="{W}" height="{sy:.1f}"/></clipPath>'
           f'<clipPath id="below"><rect x="0" y="{sy:.1f}" width="{W}" height="{CHART_H - sy:.1f}"/></clipPath>'
           '<linearGradient id="gain" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#10B981" '
           'stop-opacity=".22"/><stop offset="1" stop-color="#10B981" stop-opacity=".03"/></linearGradient>'
           '<linearGradient id="loss" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#F43F5E" '
           'stop-opacity=".03"/><stop offset="1" stop-color="#F43F5E" stop-opacity=".22"/></linearGradient></defs>']
    if ai_d:
        area = f"{ai_d} L{ai_pts[-1][0]:.1f},{sy:.1f} L{ai_pts[0][0]:.1f},{sy:.1f} Z"
        out.append(f'<path d="{area}" fill="url(#gain)" clip-path="url(#above)"/>'
                   f'<path d="{area}" fill="url(#loss)" clip-path="url(#below)"/>')
    out.append(f'<line class="base" x1="0" x2="{W}" y1="{sy:.1f}" y2="{sy:.1f}"/>')
    if bh_d:
        out.append(f'<path class="ln bh" d="{bh_d}"/>')
    if ai_d:
        out.append(f'<path class="ln ai" d="{ai_d}"/>')
    out.append(f'<line class="cross" x1="-9" x2="-9" y1="0" y2="{CHART_H}"/></svg>')

    tip = [{"l": "Now" if p.get("live") else nice_day(p["date"]), "x": round(xp(i), 3),
            "a": p["account"], "b": p["buy_hold"],
            "ya": None if p["account"] is None else round(y(p["account"]), 1),
            "yb": None if p["buy_hold"] is None else round(y(p["buy_hold"]), 1)} for i, p in enumerate(points)]
    last = tip[-1]
    marks = "".join(f'<i class="mk {k}" style="left:{last["x"]}%;top:{last[y_]}px"></i>'
                    for k, y_ in (("bh", "yb"), ("ai", "ya")) if last[y_] is not None)
    shown = sorted({0, n - 1} | ({round((n - 1) * f) for f in (0.25, 0.5, 0.75)} if n >= 5 else set()))
    ticks = "".join(
        f'<span class="{"first" if i == 0 and n > 1 else "last" if i == n - 1 and n > 1 else ""}" '
        f'style="left:{xp(i):.2f}%">{esc("Now" if points[i].get("live") else nice_day(points[i]["date"], False))}</span>'
        for i in shown)
    html_ = (f'<div class="chartbox" id="cb" tabindex="0" role="img" aria-label="Account value against buy and hold '
             f'since the start. Drag, or use the arrow keys, to see each day.">{"".join(out)}{marks}'
             f'<span class="baselab" style="top:{sy:.0f}px">${start_capital:,.0f} start</span></div>'
             f'<div class="xaxis">{ticks}</div>')
    return html_, tip


def _allocation_html(data: dict) -> str:
    h, slices = data["headline"], data["slices"]
    stocks_value = max(h["equity"] - h["cash"], 0.0)
    share = stocks_value / h["equity"] if h["equity"] else 0.0
    circ = 2 * math.pi * 70
    allocs = {s["alloc"] for s in slices}
    each = f"${allocs.pop():,.0f} slice" if len(allocs) == 1 else "slice"
    bars = "".join(
        f'<div class="bli"><div class="blb"><span style="width:{min(max(s["share"], 0), 1) * 100:.1f}%"></span>'
        f'<em>{esc(s["ticker"])}</em></div><b>{s["share"]:.0%}</b></div>' for s in slices)
    return (f'<div class="donut"><svg viewBox="0 0 170 170" aria-hidden="true"><circle cx="85" cy="85" r="70" '
            f'fill="none" stroke="#E0E3FA" stroke-width="16"/><circle cx="85" cy="85" r="70" fill="none" '
            f'stroke="#4A55D6" stroke-width="16" stroke-dasharray="{share * circ:.1f} {circ:.1f}"/></svg>'
            f'<div class="ctr"><b>{money(h["equity"])}</b><span>{share:.0%} stocks · {1 - share:.0%} cash</span>'
            f'</div></div><div class="kl" style="margin-bottom:8px">Invested share of each {each}, live</div>'
            f'<div class="bl">{bars}</div>')


def _tracker_html(tr: dict) -> str:
    rows, days, today = tr["rows"], tr["days"], tr["today"]
    if not any(r["calls"] for r in rows):
        return '<div class="empty">No AI calls yet. The first run report will appear here.</div>'
    # phones show 12 days: the 12 up to today, or the first 12 while the run is younger than that
    keep = min(12, len(days))
    t_idx = max([i for i, d in enumerate(days) if d <= today] or [0])
    hi = min(max(t_idx, keep - 1), len(days) - 1)
    lo = hi - keep + 1
    out = []
    for r in rows:
        blocks = []
        for i, d in enumerate(days):
            call = r["calls"].get(d)
            if call:
                cls, what = call_kind(call), call
            elif d == today:
                cls, what = "soon", "runs after today's US close"
            elif d > today:
                cls, what = "soon", "upcoming"
            else:
                cls, what = "none", "no run"
            ph = "" if lo <= i <= hi else " ph"
            blocks.append(f'<i class="{cls}{ph}" title="{nice_day(d)}: {esc(what)}"></i>')
        latest = r["calls"][max(r["calls"])] if r["calls"] else ""
        out.append(f'<div class="trk"><b>{esc(r["ticker"])}</b><div class="blocks">{"".join(blocks)}</div>'
                   f'<div class="last">{badge(latest, call_kind(latest)) if latest else ""}</div></div>')
    out.append(f'<div class="tl"><span><span class="wide-only">{nice_day(days[0], False)}</span>'
               f'<span class="narrow-only">{nice_day(days[lo], False)}</span></span><span><span class="wide-only">'
               f'{nice_day(days[-1], False)}</span><span class="narrow-only">{nice_day(days[hi], False)}</span></span>'
               '</div>')
    return "".join(out)


def _calls_html(calls: dict) -> str:
    if not calls.get("items"):
        return '<div class="empty">No AI calls yet. The first run report will appear here.</div>'
    note = ('<div class="notice">This was a check run – the calls were made but no orders were placed.</div>'
            if calls.get("dry_run") else "")
    rows = []
    for it in calls["items"]:
        share = "" if it.get("share_after") is None else f'{it["share_after"]:.0%} of its slice'
        order = it.get("order") or "none"
        order_txt = "no order" if order == "none" else f"order: {esc(order)}"
        meta = " · ".join(x for x in (share, order_txt) if x)
        summary = f'<p>{esc(it["summary"])}</p>' if it.get("summary") else ""
        more = (f'<details><summary>Read more{CHEVRON}</summary><p class="more">{esc(it["detail"])}</p></details>'
                if it.get("detail") else "")
        rows.append(f'<div class="why"><div class="why-top"><b>{esc(it["ticker"])}</b>'
                    f'{badge(it.get("call") or "–", call_kind(it.get("call")))}<span class="muted">{meta}</span></div>'
                    f'{summary}{more}</div>')
    return note + '<div class="whys">' + "".join(rows) + "</div>"


def _positions_html(rows: list[dict]) -> str:
    if not rows:
        return '<div class="empty">No open positions – the whole account is in cash.</div>'
    body = "".join(
        f'<tr><td><b>{esc(r["symbol"])}</b></td><td class="n">{qty(r["qty"])}</td>'
        f'<td class="n hide-s">{money(r["avg_price"])}</td><td class="n">{money(r["market_value"])}</td>'
        f'<td class="n">{delta_badge(r["pl"], money(abs(r["pl"])))}<span class="plp {tone(r["pl"])}">'
        f'{pct(r["pl_pct"])}</span></td></tr>' for r in rows)
    tot_mv, tot_pl = sum(r["market_value"] for r in rows), sum(r["pl"] for r in rows)
    return ('<div class="tw"><table><thead><tr><th>Stock</th><th class="n">Qty</th><th class="n hide-s">Avg price</th>'
            f'<th class="n">Value</th><th class="n">Profit / loss</th></tr></thead><tbody>{body}</tbody><tfoot><tr>'
            f'<td>Total</td><td></td><td class="hide-s"></td><td class="n">{money(tot_mv)}</td>'
            f'<td class="n {tone(tot_pl)}">{money(tot_pl, signed=True)}</td></tr></tfoot></table></div>')


def _fills_html(rows: list[dict]) -> str:
    if not rows:
        return ('<div class="empty">No trades yet. The AI places orders after the US close; '
                'they fill at the next market open.</div>')
    body = "".join(
        f'<tr><td>{nice_day(r["date"], year=False)}</td><td><b>{esc(r["symbol"])}</b></td>'
        f'<td>{badge(r["side"], "up" if r["side"] == "Buy" else "down")}</td><td class="n">{qty(r["qty"])}</td>'
        f'<td class="n hide-s">{money(r["price"])}</td><td class="n">{money(r["value"])}</td></tr>' for r in rows)
    return ('<div class="tw"><table><thead><tr><th>Date</th><th>Stock</th><th>Side</th><th class="n">Qty</th>'
            '<th class="n hide-s">Fill price</th><th class="n">Value</th></tr></thead>'
            f'<tbody>{body}</tbody></table></div>')


CSS = """
:root{--navy:#1A2340;--blue:#4A55D6;--orange:#C2410C;--lav:#EEF0FB;--g50:#F9FAFB;--g100:#F3F4F6;--g200:#E5E7EB;
--g400:#9CA3AF;--g500:#6B7280;--g700:#374151;--up:#047857;--upbg:#ECFDF5;--down:#B91C1C;--downbg:#FEF2F2;
--ease:cubic-bezier(.23,1,.32,1);color-scheme:light}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--g50);color:var(--navy);font:14px/1.5 ui-sans-serif,-apple-system,BlinkMacSystemFont,
"Segoe UI","Inter","Liberation Sans",Arial,sans-serif;-webkit-font-smoothing:antialiased}
:focus-visible{outline:2px solid var(--blue);outline-offset:2px;border-radius:6px}
table,.kv,.ro-val,.bli b,.n{font-variant-numeric:tabular-nums}
.muted{color:var(--g500)}.up{color:var(--up)}.down{color:var(--down)}
header{background:#fff;border-bottom:1px solid var(--g200)}
.bar{max-width:1180px;margin:0 auto;padding:18px 24px 0;display:flex;flex-wrap:wrap;align-items:flex-start;
gap:10px 16px;justify-content:space-between}
.kicker{font-size:12px;font-weight:600;color:var(--blue);letter-spacing:.02em}
h1{font-size:20px;margin:2px 0 0;font-weight:650;letter-spacing:-.02em}
.subt{color:var(--g500);font-size:13px;margin-top:2px}
.badges{display:flex;gap:6px;flex-wrap:wrap;align-items:center;font-size:12.5px;padding-top:4px}
.pill{display:inline-flex;align-items:center;gap:6px;padding:3px 9px;border-radius:6px;font-weight:500;font-size:12px;
border:1px solid var(--g200);background:#fff;color:var(--g700)}
.pill.ok{border-color:#A7F3D0;background:var(--upbg);color:var(--up)}
.pill.ok i{width:6px;height:6px;border-radius:50%;background:#10B981}
nav{max-width:1180px;margin:0 auto;padding:0 24px;display:flex;gap:22px;overflow-x:auto;scrollbar-width:none}
nav a{color:var(--g500);text-decoration:none;font-weight:500;padding:12px 0 11px;border-bottom:2px solid transparent;
white-space:nowrap;transition:color .15s var(--ease)}
nav a.on{color:var(--blue);border-color:var(--blue)}
main{max-width:1180px;margin:0 auto;padding:24px}
section{scroll-margin-top:16px}
.grid{display:grid;gap:16px}.k4{grid-template-columns:repeat(4,minmax(0,1fr))}
.c3{grid-template-columns:minmax(0,2fr) minmax(0,1fr)}.c2{grid-template-columns:repeat(2,minmax(0,1fr))}
.mt{margin-top:16px}
.card{background:#fff;border:1px solid var(--g200);border-radius:10px;padding:20px;box-shadow:0 1px 2px rgba(0,0,0,.04);
min-width:0}
.kl{color:var(--g500);font-size:13.5px}
.kv{font-size:28px;font-weight:600;letter-spacing:-.02em;margin-top:2px;white-space:nowrap}
.krow{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;margin-top:6px;font-size:13px;color:var(--g500)}
.bdg{display:inline-flex;align-items:center;gap:3px;padding:2px 7px;border-radius:6px;font-size:12px;font-weight:600;
white-space:nowrap}
.bdg.up{background:var(--upbg);color:var(--up)}.bdg.down{background:var(--downbg);color:var(--down)}
.bdg.flat{background:var(--g100);color:var(--g700)}.bdg.err{background:#FFFBEB;color:#92400E}
svg.spark{display:block;width:100%;height:36px;margin-top:12px}.spark-gap{height:36px;margin-top:12px}
.spark .sl{fill:none;stroke-width:1.75;vector-effect:non-scaling-stroke;stroke-linejoin:round}.spark .sa{opacity:.12}
.spark.ai .sl{stroke:var(--blue)}.spark.ai .sa{fill:var(--blue)}
.spark.bh .sl{stroke:var(--orange)}.spark.bh .sa{fill:var(--orange)}
.pb{height:8px;background:var(--g100);border-radius:999px;margin-top:16px;overflow:hidden}
.pb span{display:block;height:100%;border-radius:999px;background:var(--blue)}
h2{margin:0;font-size:15px;font-weight:600}
.hd{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px 16px;margin-bottom:12px}
.lg{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:12.5px;color:var(--g500)}
.lg i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px}
.lg i.dash{width:14px;height:0;border-radius:0;border-top:1.5px dashed var(--g400);vertical-align:middle}
.ro{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 12px;min-height:58px}
.ro-when{width:100%;font-size:12.5px;color:var(--g500);font-weight:500}
.ro-val{font-size:30px;font-weight:650;letter-spacing:-.03em;line-height:1.1}
.ro-val .c{font-size:.6em;color:var(--g400);letter-spacing:-.01em}
.ro-bh{font-size:13px;color:var(--g500)}.ro-bh b{color:var(--navy);font-weight:600}
.ro-bh b.down{color:var(--down)}.ro-bh b.up{color:var(--up)}
.chartbox{position:relative;height:220px;margin:14px 0 0;cursor:crosshair;touch-action:pan-y;outline-offset:6px}
.chartbox svg{display:block;width:100%;height:220px;overflow:visible}
.chartbox .base{stroke:var(--g400);stroke-width:1;stroke-dasharray:3 4;vector-effect:non-scaling-stroke}
.chartbox .ln{fill:none;stroke-linejoin:round;stroke-linecap:round;vector-effect:non-scaling-stroke}
.chartbox .ln.ai{stroke:var(--blue);stroke-width:2.5}.chartbox .ln.bh{stroke:var(--orange);stroke-width:1.75;opacity:.8}
.chartbox .cross{stroke:var(--g400);stroke-width:1;vector-effect:non-scaling-stroke;opacity:0;
transition:opacity .15s var(--ease)}
.chartbox.scrub .cross{opacity:1}
.mk{position:absolute;width:11px;height:11px;border-radius:50%;border:2px solid #fff;transform:translate(-50%,-50%);
box-shadow:0 1px 3px rgba(26,35,64,.3);pointer-events:none}
.mk.ai{background:var(--blue)}.mk.bh{background:var(--orange)}
.baselab{position:absolute;right:0;transform:translateY(-130%);font-size:11.5px;color:var(--g500);font-weight:500;
background:rgba(255,255,255,.85);padding:0 4px;border-radius:4px;pointer-events:none}
.xaxis{position:relative;height:22px;margin-top:6px;font-size:12px;color:var(--g400)}
.xaxis span{position:absolute;top:0;transform:translateX(-50%);white-space:nowrap}
.xaxis span.first{transform:none}.xaxis span.last{transform:translateX(-100%)}
.hint{font-size:12px;color:var(--g400);margin-top:2px}
.sumrow{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));border-top:1px solid var(--g200);margin-top:14px;
padding-top:14px}
.sumrow div{font-size:12.5px;color:var(--g500)}.sumrow b{display:block;font-size:16px;color:var(--navy)}
.sumrow b.up{color:var(--up)}.sumrow b.down{color:var(--down)}
.donut{display:grid;place-items:center;position:relative;margin:4px 0 14px}
.donut svg{width:170px;height:170px;transform:rotate(-90deg)}
.donut .ctr{position:absolute;text-align:center}.donut .ctr b{display:block;font-size:19px;letter-spacing:-.02em}
.donut .ctr span{font-size:12px;color:var(--g500)}
.bl{display:grid;gap:8px}.bli{display:flex;justify-content:space-between;align-items:center;gap:10px;font-size:13px}
.blb{flex:1;height:28px;border-radius:6px;background:var(--g50);position:relative;overflow:hidden}
.blb span{position:absolute;inset:0 auto 0 0;background:#E0E3FA;border-radius:6px}
.blb em{position:relative;font-style:normal;padding-left:10px;line-height:28px;font-weight:500;color:var(--g700)}
.bli b{min-width:36px;text-align:right}
.trk{display:grid;grid-template-columns:52px minmax(0,1fr) 104px;align-items:center;gap:12px;padding:9px 0;
border-top:1px solid var(--g100)}
.trk:first-child{border-top:0}.trk b{font-size:13.5px}.trk .last{text-align:right}
.blocks{display:flex;gap:3px}.blocks i{flex:1;height:30px;border-radius:3px;background:var(--g100)}
.blocks i.up{background:#10B981}.blocks i.flat{background:#9CA3AF}.blocks i.down{background:#F43F5E}
.blocks i.err{background:#F59E0B}.blocks i.none{background:#fff;box-shadow:inset 0 0 0 1px var(--g200)}
.blocks i.soon{background:var(--g100)}
.tl{display:flex;justify-content:space-between;font-size:11.5px;color:var(--g400);margin:6px 116px 0 64px}
.narrow-only{display:none}
.notice{margin:0 0 12px;padding:10px 14px;border-radius:8px;background:#FFFBEB;color:#92400E;font-weight:500}
.whys{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:0 24px}
.why{padding:12px 0;border-top:1px solid var(--g100)}
.why-top{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px}.why-top b{font-size:14px}
.why-top .muted{font-size:12.5px}
.why p{margin:6px 0 0;font-size:13.5px;color:var(--g700)}
details{margin-top:4px}
summary{display:inline-flex;align-items:center;gap:4px;cursor:pointer;list-style:none;font-size:13px;font-weight:500;
color:var(--blue);user-select:none}
summary::-webkit-details-marker{display:none}
summary .chev{transition:transform .2s var(--ease)}details[open] summary .chev{transform:rotate(90deg)}
.why .more{color:var(--g500);font-size:13px}
.tw{overflow-x:auto;-webkit-overflow-scrolling:touch}
table{width:100%;border-collapse:collapse}
th{font-size:12px;color:var(--g500);font-weight:500;text-align:left;padding:8px 10px;border-bottom:1px solid var(--g200);
white-space:nowrap}
td{padding:11px 10px;border-bottom:1px solid var(--g100);white-space:nowrap}
tfoot td{font-weight:600;border-bottom:0}
.n{text-align:right}.plp{display:block;font-size:11.5px;margin-top:2px}
.empty{padding:22px 16px;border-radius:8px;border:1px dashed var(--g200);background:var(--g50);color:var(--g500);
text-align:center}
.banner{margin-top:16px;padding:12px 16px;border-radius:10px;border:1px solid #C7CBF2;background:var(--lav);
color:var(--navy);font-weight:600;text-align:center}
.fine{font-size:12px;color:var(--g400);text-align:center;margin-top:10px}
@media (hover:hover) and (pointer:fine){nav a:hover{color:var(--navy)}tbody tr:hover td{background:var(--g50)}}
@media (max-width:900px){.k4{grid-template-columns:repeat(2,minmax(0,1fr))}.c3,.c2{grid-template-columns:1fr}}
@media (max-width:560px){main{padding:16px}.bar,nav{padding-left:16px;padding-right:16px}h1{font-size:18px}
.kv{font-size:22px}.card{padding:16px}.k4{gap:10px}.ro-val{font-size:26px}
.trk{grid-template-columns:44px minmax(0,1fr) 84px;gap:8px}.tl{margin:6px 92px 0 52px}
.blocks i.ph{display:none}.wide-only{display:none}.narrow-only{display:inline}
td,th{padding:9px 6px;font-size:12.5px}.hide-s{display:none}.sumrow b{font-size:14px}}
"""

JS = """
(function(){
  var full={day:'numeric',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit',timeZoneName:'short'};
  function ago(ms){var m=Math.round(ms/60000);if(m<1)return 'just now';if(m<60)return m+' min ago';
    var h=Math.round(m/60);if(h<24)return h+(h===1?' hour ago':' hours ago');var d=Math.round(h/24);
    return d+(d===1?' day ago':' days ago');}
  function times(){document.querySelectorAll('time[data-utc]').forEach(function(el){
    var d=new Date(el.getAttribute('data-utc'));if(isNaN(d))return;
    if(el.hasAttribute('data-ago')){el.textContent=ago(Date.now()-d);el.title=d.toLocaleString(undefined,full);}
    else el.textContent=d.toLocaleString(undefined,{weekday:'short',hour:'2-digit',minute:'2-digit'});});}
  times();setInterval(times,60000);

  var holder=document.getElementById('perf-data'),cb=document.getElementById('cb');
  if(!holder||!cb)return;
  var P=JSON.parse(holder.textContent),CAP=+holder.getAttribute('data-start'),last=P.length-1,cur=last;
  var svg=cb.querySelector('svg'),cross=cb.querySelector('.cross'),mk={a:cb.querySelector('.mk.ai'),b:cb.querySelector('.mk.bh')};
  var el={when:document.getElementById('ro-when'),val:document.getElementById('ro-val'),
    delta:document.getElementById('ro-delta'),bh:document.getElementById('ro-bh'),gap:document.getElementById('ro-gap')};
  function money(v){return(v<0?'\\u2212':'')+'$'+Math.abs(v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});}
  function tone(v){return Math.abs(v)<0.005?'flat':(v>0?'up':'down');}
  function place(m,x,y){if(!m)return;if(y===null){m.style.display='none';return;}m.style.display='';
    m.style.left=x+'%';m.style.top=y+'px';}
  function show(i){
    cur=i;var p=P[i];el.when.textContent=i===last?(p.l==='Now'?'Now':'Latest · '+p.l):p.l;
    if(p.a!==null){var s=money(p.a).split('.');el.val.innerHTML=s[0]+'<span class="c">.'+s[1]+'</span>';
      var c=p.a-CAP,t=tone(c);el.delta.className='bdg '+t;
      el.delta.textContent=(t==='up'?'\\u25B2 ':t==='down'?'\\u25BC ':'')+money(Math.abs(c))+' ('+Math.abs(c/CAP*100).toFixed(2)+'%)';}
    el.bh.textContent=p.b===null?'\\u2013':money(p.b);
    if(p.a!==null&&p.b!==null){var g=p.a-p.b,tg=tone(g);el.gap.className=tg;
      el.gap.textContent=tg==='flat'?'level with it':money(Math.abs(g))+(g>0?' ahead':' behind');}
    else{el.gap.className='';el.gap.textContent='\\u2013';}
    place(mk.a,p.x,p.ya);place(mk.b,p.x,p.yb);
    cross.setAttribute('x1',p.x*7.2);cross.setAttribute('x2',p.x*7.2);cb.classList.toggle('scrub',i!==last);
  }
  function nearest(e){var r=svg.getBoundingClientRect(),x=(e.clientX-r.left)/r.width*100,i=0;
    for(var j=1;j<P.length;j++)if(Math.abs(P[j].x-x)<Math.abs(P[i].x-x))i=j;return i;}
  cb.addEventListener('pointermove',function(e){show(nearest(e));});
  cb.addEventListener('pointerdown',function(e){show(nearest(e));});
  cb.addEventListener('pointerleave',function(){show(last);});
  cb.addEventListener('keydown',function(e){var k=e.key,i=cur;
    if(k==='ArrowLeft')i=Math.max(0,cur-1);else if(k==='ArrowRight')i=Math.min(last,cur+1);
    else if(k==='Home')i=0;else if(k==='End')i=last;else return;e.preventDefault();show(i);});
  cb.addEventListener('blur',function(){show(last);});
})();
"""


def render(data: dict) -> str:
    h, m, spend, calls, pts = data["headline"], data["market"], data["spend"], data["calls"], data["chart"]
    cap = data["start_capital"]
    if m.get("is_open") is True:
        market = '<span class="pill ok"><i></i>Market open</span>'
    elif m.get("is_open") is False:
        nxt = (f' · opens <time data-utc="{m["next_open"]}">{utc_time(m["next_open"], "%a %H:%M UTC")}</time>'
               if m.get("next_open") else "")
        market = f'<span class="pill">US market closed{nxt}</span>'
    else:
        market = ""
    updated = data["generated_at"]
    n = len(data["stocks"])
    acct = [p["account"] for p in pts]
    bhs = [p["buy_hold"] for p in pts]
    gaps = [None if a is None or b is None else a - b for a, b in zip(acct, bhs)]
    bh_ret = None if h["buy_hold"] is None else h["buy_hold"] / cap - 1
    gap_pts = None if bh_ret is None else (h["change_pct"] - bh_ret) * 100
    if h["buy_hold"] is None:
        bh_when = "available after the first run"
    else:
        bh_when = "since start · live prices" if h["buy_hold_live"] else \
            f'since start · {nice_day(h["buy_hold_day"], year=False)} close'
    cash_share = h["cash"] / h["equity"] if h["equity"] else 0
    budget = spend["budget"] or 0
    used = min(spend["usd"] / budget, 1) if budget else 0
    per_call = spend["usd"] / spend["decisions"] if spend["decisions"] else 0
    month_name = datetime.strptime(spend["month"], "%Y-%m").strftime("%B %Y")
    chart, tip = perf_chart(pts, cap)
    gap = h["vs_buy_hold"]
    gap_txt = "–" if gap is None else ("level with it" if tone(gap) == "flat" else
                                       f'{money(abs(gap))} {"ahead" if gap > 0 else "behind"}')
    ro_when = ("Now" if pts and pts[-1].get("live") else f'Latest · {nice_day(pts[-1]["date"])}') if pts else ""
    perf_data = (f'<script type="application/json" id="perf-data" data-start="{cap}">'
                 + json.dumps(tip).replace("<", "\\u003c") + "</script>") if tip else ""
    calls_sub = f' <span class="muted" style="font-weight:400">· run of {nice_day(calls["date"])}</span>' \
        if calls.get("date") else ""
    sum_row = "" if bh_ret is None else (
        f'<div class="sumrow"><div>AI account<b class="{tone(h["change_pct"] * 100)}">{pct(h["change_pct"])}</b></div>'
        f'<div>Buy &amp; hold<b class="{tone(bh_ret * 100)}">{pct(bh_ret)}</b></div>'
        f'<div>Gap<b class="{tone(gap_pts)}">{points(gap_pts)}</b></div></div>')

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<meta name="theme-color" content="#FFFFFF">
<title>TradingAgents demo · Vault board dashboard</title>
<style>{CSS}</style>
</head>
<body>
<header>
  <div class="bar">
    <div><div class="kicker">Vault · Board dashboard</div><h1>TradingAgents demo account</h1>
      <div class="subt">A simulated ${cap:,.0f} Alpaca paper account traded by AI agents since
      {nice_day(data["start_date"])} · {n} stocks, an equal slice each</div></div>
    <div class="badges"><span class="pill">Paper money</span>{market}<span class="muted">Updated
      <time data-utc="{updated}" data-ago>{utc_time(updated)}</time></span></div>
  </div>
  <nav aria-label="Sections"><a class="on" href="#overview">Overview</a><a href="#calls">AI calls</a>
    <a href="#positions">Positions</a><a href="#trades">Trades</a><a href="#costs">Costs</a></nav>
</header>
<main>
<section id="overview">
<div class="grid k4">
  <div class="card"><div class="kl">Account value</div><div class="kv">{money(h["equity"])}</div>
    <div class="krow">{delta_badge(h["change"], pct(abs(h["change_pct"]), signed=False))}since start</div>
    {sparkline(acct, "ai")}</div>
  <div class="card"><div class="kl">Buy &amp; hold, same {n} stocks</div><div class="kv">{money(h["buy_hold"])}</div>
    <div class="krow">{delta_badge(None if bh_ret is None else bh_ret * 100,
                                   "" if bh_ret is None else pct(abs(bh_ret), signed=False))}{bh_when}</div>
    {sparkline(bhs, "bh")}</div>
  <div class="card"><div class="kl">AI vs buy &amp; hold</div>
    <div class="kv {tone(gap) if gap is not None else ""}">{money(gap, signed=True)}</div>
    <div class="krow">{delta_badge(gap_pts, "" if gap_pts is None else f"{abs(gap_pts):.2f} pts")}
    return gap</div>{sparkline(gaps, "ai")}</div>
  <div class="card"><div class="kl">Cash</div><div class="kv">{money(h["cash"])}</div>
    <div class="krow">{cash_share:.0%} of the account uninvested</div>
    <div class="pb"><span style="width:{cash_share * 100:.1f}%"></span></div></div>
</div>
<div class="grid c3 mt">
  <div class="card"><div class="hd"><h2>Performance since start</h2><div class="lg"><span><i style="background:var(--blue)">
    </i>AI account</span><span><i style="background:var(--orange)"></i>Buy &amp; hold</span><span><i class="dash"></i>
    ${cap:,.0f} start</span></div></div>
    <div class="ro" aria-live="polite"><div class="ro-when" id="ro-when">{esc(ro_when)}</div>
      <div class="ro-val" id="ro-val">{money_html(h["equity"])}</div>
      <span id="ro-delta" class="bdg {tone(h["change"])}">{"▲ " if tone(h["change"]) == "up" else "▼ " if tone(h["change"]) == "down" else ""}{money(abs(h["change"]))} ({pct(abs(h["change_pct"]), signed=False)})</span>
      <span class="ro-bh">Buy &amp; hold <b id="ro-bh">{money(h["buy_hold"])}</b> · AI <b id="ro-gap"
      class="{tone(gap) if gap is not None else ""}">{gap_txt}</b></span></div>
    {chart}
    <div class="hint">Drag across the chart – or use the arrow keys – to see any day.</div>
    {sum_row}</div>
  <div class="card"><h2 style="margin-bottom:8px">Allocation</h2>{_allocation_html(data)}</div>
</div>
</section>

<section id="calls" class="card mt">
  <div class="hd"><h2>AI call tracker</h2><div class="lg"><span><i style="background:#10B981"></i>Buy / Overweight</span>
    <span><i style="background:#9CA3AF"></i>Hold</span><span><i style="background:#F43F5E"></i>Sell / Underweight</span>
    </div></div>
  {_tracker_html(data["tracker"])}
  <div class="hd" style="margin:22px 0 4px"><h2>Latest reasoning{calls_sub}</h2></div>
  {_calls_html(calls)}
</section>

<div class="grid c2 mt">
  <section id="positions" class="card"><h2 style="margin-bottom:8px">Positions</h2>{_positions_html(data["positions"])}
  </section>
  <section id="trades" class="card"><h2 style="margin-bottom:8px">Recent trades <span class="muted"
    style="font-weight:400">· fills</span></h2>{_fills_html(data["fills"])}</section>
</div>

<section id="costs" class="card mt"><div class="hd" style="margin-bottom:4px"><h2>Claude spend · {esc(month_name)}</h2>
  <span class="muted">{money(spend["usd"])} of {money(budget).replace(".00", "")} · {spend["decisions"]} AI calls
  · ~{money(per_call)} per call</span></div>
  <div class="pb" role="img" aria-label="{used:.0%} of the monthly budget used"><span
    style="width:{max(used * 100, 1.5 if spend["usd"] else 0):.1f}%"></span></div></section>

<div class="banner">{esc(BANNER)}</div>
<p class="fine">Updates after each nightly run and hourly while the US market is open.
Data: Alpaca paper account and the bot's run reports.</p>
</main>
{perf_data}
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

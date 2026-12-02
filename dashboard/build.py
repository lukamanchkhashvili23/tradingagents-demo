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


def money_html(x: float | None, signed: bool = False) -> str:
    """Money for the headline figures, with the cents set smaller."""
    text = money(x, signed)
    if "." not in text:
        return esc(text)
    whole, cents = text.rsplit(".", 1)
    return f'{esc(whole)}<span class="cents">.{esc(cents)}</span>'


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
    return "flat" if x is None or round(x, 2) == 0 else ("up" if x > 0 else "down")


def utc_time(iso: str | None, fmt: str = "%-d %b %Y, %H:%M UTC") -> str:
    if not iso:
        return ""
    d = parse_ts(iso)
    return d.strftime(fmt.replace("%-d", str(d.day)))


CHEVRON = ('<svg class="chev" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path d="M6 3.5 10.5 8 '
           '6 12.5" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" '
           'stroke-linejoin="round"/></svg>')
INFO = ('<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><circle cx="8" cy="8" r="6.5" fill="none" '
        'stroke="currentColor" stroke-width="1.4"/><path d="M8 7.2v3.6" stroke="currentColor" stroke-width="1.5" '
        'stroke-linecap="round"/><circle cx="8" cy="5" r=".9" fill="currentColor"/></svg>')


def chart_html(points: list[dict], start_capital: float) -> str:
    """A wide chart for desktops and a compact one for phones (a scaled-down SVG would have unreadable labels),
    plus the numbers the hover tooltip shows."""
    if not points:
        return '<div class="card-body"><div class="empty">The chart starts after the first run.</div></div>'
    tip_data = [{"d": "Now" if p.get("live") else nice_day(p["date"]), "a": p["account"], "b": p["buy_hold"]}
                for p in points]
    return ('<div class="chart-wrap">'
            + chart_svg(points, start_capital, size=(720, 280, 54, 14, 16, 30), max_ticks=7, css="wide")
            + chart_svg(points, start_capital, size=(360, 236, 44, 10, 14, 26), max_ticks=4, css="narrow")
            + '<div class="tip" aria-hidden="true"></div></div>'
            + '<script type="application/json" id="chart-data">'
            + json.dumps(tip_data).replace("<", "\\u003c") + "</script>")


def chart_svg(points: list[dict], start_capital: float, size=(720, 280, 54, 14, 16, 30), max_ticks: int = 7,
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

    def coords(key):
        return [(x(i), y(p[key])) for i, p in enumerate(points) if p[key] is not None]

    def attr(key):
        return ",".join("" if p[key] is None else f"{y(p[key]):.1f}" for p in points)

    gid = f"fill-{css}"
    out = [f'<svg class="chart {css}" viewBox="0 0 {W} {H}" role="img" '
           'aria-label="Account value against buy and hold since the start" '
           f'data-xs="{",".join(f"{x(i):.1f}" for i in range(n))}" data-ya="{attr("account")}" '
           f'data-yb="{attr("buy_hold")}">',
           f'<defs><linearGradient id="{gid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#4A55D6" '
           f'stop-opacity=".14"/><stop offset="1" stop-color="#4A55D6" stop-opacity="0"/></linearGradient></defs>']
    v = y0
    while v <= y1 + 1e-9:
        out.append(f'<line x1="{L}" x2="{W - R}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grid"/>'
                   f'<text x="{L - 10}" y="{y(v) + 3.5:.1f}" class="ylab">${v:,.0f}</text>')
        v += step
    sy = y(start_capital)
    out.append(f'<line x1="{L}" x2="{W - R}" y1="{sy:.1f}" y2="{sy:.1f}" class="startline"/>'
               f'<text x="{W - R}" y="{sy - 7:.1f}" class="startlab">Start ${start_capital:,.0f}</text>')
    every = max(1, -(-n // max_ticks))
    for i, p in enumerate(points):
        if i % every == 0 or i == n - 1:
            label = "Now" if p.get("live") else nice_day(p["date"], year=False)
            anchor = "end" if (i == n - 1 and n > 1) else ("start" if i == 0 and n > 1 else "middle")
            out.append(f'<text x="{x(i):.1f}" y="{H - 8}" class="xlab" text-anchor="{anchor}">{esc(label)}</text>')
    ai = coords("account")
    if len(ai) > 1:
        line = "M" + " L".join(f"{a:.1f},{b:.1f}" for a, b in ai)
        out.append(f'<path class="area" d="{line} L{ai[-1][0]:.1f},{H - B} L{ai[0][0]:.1f},{H - B} Z" '
                   f'fill="url(#{gid})"/>')
    for key, cls in (("buy_hold", "bh"), ("account", "ai")):
        pts = coords(key)
        if len(pts) > 1:
            out.append(f'<path class="line {cls}" pathLength="1" d="M'
                       + " L".join(f"{a:.1f},{b:.1f}" for a, b in pts) + '"/>')
        for a, b in (pts if n <= 12 else pts[-1:]):
            out.append(f'<circle class="dot {cls}" cx="{a:.1f}" cy="{b:.1f}" r="3.25"/>')
    out.append(f'<line class="cross" x1="-9" x2="-9" y1="{T}" y2="{H - B}"/>'
               '<circle class="hdot ai" cx="-9" cy="-9" r="4.5"/><circle class="hdot bh" cx="-9" cy="-9" r="4.5"/>'
               "</svg>")
    return "".join(out)


def _positions_html(rows: list[dict]) -> str:
    if not rows:
        return '<div class="card-body"><div class="empty">No open positions – the whole account is in cash.</div></div>'
    body = "".join(
        f'<tr><td class="sym">{esc(r["symbol"])}</td><td class="num">{qty(r["qty"])}</td>'
        f'<td class="num">{money(r["avg_price"])}</td><td class="num">{money(r["market_value"])}</td>'
        f'<td class="num"><span class="{tone(r["pl"])}">{money(r["pl"], signed=True)}</span>'
        f'<span class="badge {tone(r["pl"])} plpct">{pct(r["pl_pct"])}</span></td></tr>' for r in rows)
    tot_mv, tot_pl = sum(r["market_value"] for r in rows), sum(r["pl"] for r in rows)
    return ('<div class="table-wrap"><table><thead><tr><th>Stock</th><th class="num">Quantity</th>'
            '<th class="num">Avg price</th><th class="num">Market value</th><th class="num">Profit / loss</th>'
            f'</tr></thead><tbody>{body}</tbody><tfoot><tr><td>Total</td><td></td><td></td>'
            f'<td class="num">{money(tot_mv)}</td><td class="num"><span class="{tone(tot_pl)}">'
            f'{money(tot_pl, signed=True)}</span></td></tr></tfoot></table></div>')


def _fills_html(rows: list[dict]) -> str:
    if not rows:
        return ('<div class="card-body"><div class="empty">No trades yet. The AI places orders after the US close; '
                'they fill at the next market open.</div></div>')
    body = "".join(
        f'<tr><td>{nice_day(r["date"], year=False)}<span class="yr"> {r["date"][:4]}</span></td>'
        f'<td class="sym">{esc(r["symbol"])}</td>'
        f'<td><span class="badge {"up" if r["side"] == "Buy" else "down"}">{esc(r["side"])}</span></td>'
        f'<td class="num">{qty(r["qty"])}</td><td class="num">{money(r["price"])}</td>'
        f'<td class="num">{money(r["value"])}</td></tr>' for r in rows)
    return ('<div class="table-wrap"><table><thead><tr><th>Date</th><th>Stock</th><th>Side</th>'
            '<th class="num">Quantity</th><th class="num">Fill price</th><th class="num">Value</th></tr></thead>'
            f'<tbody>{body}</tbody></table></div>')


def _chip(call: str) -> str:
    c = call.strip().lower()
    kind = "up" if c in ("buy", "overweight") else "down" if c in ("sell", "underweight") else \
        "warn" if c == "error" else "flat"
    return f'<span class="badge {kind}">{esc(call or "–")}</span>'


def _calls_html(calls: dict, first: int) -> str:
    if not calls.get("items"):
        return '<div class="empty">No AI calls yet. The first run report will appear here.</div>'
    note = ('<div class="notice">This was a check run – the calls were made but no orders were placed.</div>'
            if calls.get("dry_run") else "")
    cards = []
    for k, it in enumerate(calls["items"]):
        share = it.get("share_after")
        bar = "" if share is None else (
            f'<div class="slice"><div class="track"><span style="--w:{min(max(share, 0), 1):.3f}"></span></div>'
            f'<span class="slice-txt">{share:.0%} of its slice</span></div>')
        order = it.get("order") or "none"
        order_txt = "No order" if order == "none" else f"Order: {esc(order)}"
        summary = f'<p class="why">{esc(it["summary"])}</p>' if it.get("summary") else ""
        detail = (f'<details><summary>Read more{CHEVRON}</summary><div class="more"><p>{esc(it["detail"])}</p>'
                  '</div></details>' if it.get("detail") else "")
        cards.append(f'<article class="call reveal" style="--i:{first + k}"><div class="call-top">'
                     f'<span class="ticker">{esc(it["ticker"])}</span>{_chip(it.get("call", ""))}</div>'
                     f'{bar}<div class="order">{order_txt}</div>{summary}{detail}</article>')
    return note + '<div class="calls">' + "".join(cards) + "</div>"


CSS = """
:root{--navy:#1A2340;--blue:#4A55D6;--orange:#C2410C;--lavender:#EEF0FB;--bg:#FAFAFB;--surface:#FFFFFF;
--text:#1A2340;--text-2:#5D6377;--text-3:#8B90A3;--hair:rgba(26,35,64,.09);--hair-2:rgba(26,35,64,.055);
--up:#15803D;--up-bg:rgba(21,128,61,.09);--down:#BE2B2B;--down-bg:rgba(190,43,43,.08);--warn:#92400E;
--warn-bg:rgba(217,119,6,.12);--shadow:0 1px 1px rgba(26,35,64,.03),0 2px 8px -2px rgba(26,35,64,.06);
--radius:14px;--ease-out:cubic-bezier(.23,1,.32,1);color-scheme:light;interpolate-size:allow-keywords}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 ui-sans-serif,-apple-system,BlinkMacSystemFont,
"Segoe UI","Inter","Liberation Sans",Arial,sans-serif;-webkit-font-smoothing:antialiased;
-moz-osx-font-smoothing:grayscale;text-rendering:optimizeLegibility}
::selection{background:rgba(74,85,214,.16)}
:focus-visible{outline:2px solid var(--blue);outline-offset:2px;border-radius:6px}
main{max-width:1000px;margin:0 auto;padding:44px 20px 48px}
table,.value,.num,.tip b{font-variant-numeric:tabular-nums}

.brand{font-size:13px;font-weight:500;color:var(--text-3)}
.titlerow{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px 16px;margin-top:6px}
h1{font-size:27px;line-height:1.2;font-weight:600;letter-spacing:-.028em;margin:0}
.lede{color:var(--text-2);margin:10px 0 0;max-width:64ch}
.updated{color:var(--text-3);font-size:13px;margin:4px 0 0}
.pills{display:flex;flex-wrap:wrap;gap:6px}
.pill{display:inline-flex;align-items:center;gap:7px;height:26px;padding:0 10px;border-radius:999px;font-size:12.5px;
font-weight:500;color:var(--text-2);background:var(--surface);box-shadow:inset 0 0 0 1px var(--hair)}
.pill.live{color:#166534}
.live-dot{position:relative;width:7px;height:7px;border-radius:50%;background:#22A35A}
.live-dot::after{content:"";position:absolute;inset:0;border-radius:inherit;background:inherit}

.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));margin-top:28px;background:var(--surface);
border:1px solid var(--hair);border-radius:var(--radius);box-shadow:var(--shadow)}
.stat{padding:18px 20px 20px;min-width:0}
.stat+.stat{border-left:1px solid var(--hair-2)}
.label{font-size:13px;font-weight:500;color:var(--text-2)}
.value{font-size:28px;line-height:1.15;font-weight:600;letter-spacing:-.032em;margin-top:8px;white-space:nowrap}
.cents{font-size:.6em;font-weight:500;letter-spacing:-.01em;opacity:.55}
.stat .sub{font-size:13px;color:var(--text-3);margin-top:6px;line-height:1.45}
.up{color:var(--up)}.down{color:var(--down)}
.value.flat{color:var(--text)}
.badge{display:inline-flex;align-items:center;height:21px;padding:0 7px;border-radius:6px;font-size:12px;
font-weight:500;white-space:nowrap}
.badge.up{color:var(--up);background:var(--up-bg)}.badge.down{color:var(--down);background:var(--down-bg)}
.badge.flat{color:var(--text-2);background:var(--lavender)}.badge.warn{color:var(--warn);background:var(--warn-bg)}

.card{background:var(--surface);border:1px solid var(--hair);border-radius:var(--radius);box-shadow:var(--shadow);
margin-top:16px;overflow:hidden}
.card-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px 16px;
padding:16px 20px 4px}
h2{font-size:15px;font-weight:600;letter-spacing:-.012em;margin:0}
h2 .h2sub{color:var(--text-3);font-weight:500}
.card-body{padding:10px 20px 20px}
.legend{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:12.5px;color:var(--text-2)}
.legend span{display:inline-flex;align-items:center;gap:6px}
.sw{display:inline-block;width:9px;height:9px;border-radius:3px}
.sw.ai{background:var(--blue)}.sw.bh{background:var(--orange)}
.sw.start{width:14px;height:0;border-radius:0;border-top:1.5px dashed rgba(26,35,64,.45)}

.chart-wrap{position:relative;padding:6px 14px 12px}
svg.chart{display:block;width:100%;height:auto;overflow:visible;touch-action:pan-y;cursor:crosshair}
svg.narrow{display:none}
svg .grid{stroke:rgba(26,35,64,.06)}
svg text{font-family:inherit;font-size:11px;fill:var(--text-3)}
svg .ylab{text-anchor:end}
svg .startline{stroke:rgba(26,35,64,.38);stroke-width:1.2;stroke-dasharray:4 4}
svg .startlab{fill:var(--text-2);font-weight:500;text-anchor:end}
svg .line{fill:none;stroke-width:2.25;stroke-linecap:round;stroke-linejoin:round}
svg .line.ai{stroke:var(--blue)}svg .line.bh{stroke:var(--orange)}
svg .dot{stroke:#fff;stroke-width:1.5}svg .dot.ai,svg .hdot.ai{fill:var(--blue)}svg .dot.bh,svg .hdot.bh{fill:var(--orange)}
svg .cross{stroke:rgba(26,35,64,.2);stroke-width:1;opacity:0;transition:opacity .15s var(--ease-out)}
svg .hdot{stroke:#fff;stroke-width:2;opacity:0;transition:opacity .15s var(--ease-out)}
.hovering svg .cross,.hovering svg .hdot.on{opacity:1}
.tip{position:absolute;left:0;top:0;z-index:2;pointer-events:none;min-width:168px;padding:9px 11px;border-radius:10px;
background:var(--surface);box-shadow:0 0 0 1px var(--hair),0 8px 24px -6px rgba(26,35,64,.18);font-size:12.5px;
opacity:0;scale:.96;transform-origin:0 50%;transition:opacity .15s var(--ease-out),scale .15s var(--ease-out)}
.hovering .tip{opacity:1;scale:1}
.tip .t{font-weight:600;margin-bottom:5px}
.tip .r{display:flex;align-items:center;justify-content:space-between;gap:18px;color:var(--text-2);line-height:1.7}
.tip .r b{color:var(--text);font-weight:600}
.tip .r i{display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:7px}
.tip .diff{border-top:1px solid var(--hair-2);margin-top:4px;padding-top:4px}

.table-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch;padding:2px 8px 8px}
table{width:100%;border-collapse:collapse;font-size:14px}
th{font-size:12.5px;font-weight:500;color:var(--text-3);text-align:left;padding:10px 12px;white-space:nowrap}
td{padding:11px 12px;border-top:1px solid var(--hair-2);white-space:nowrap}
tbody tr{transition:background-color .15s var(--ease-out)}
tfoot td{font-weight:600;border-top:1px solid var(--hair)}
.num{text-align:right}
.sym{font-weight:600}
td .plpct{margin-left:8px}

.empty{padding:22px 18px;border-radius:10px;border:1px dashed rgba(26,35,64,.14);background:var(--bg);
color:var(--text-2);font-size:14px;text-align:center}
.section-head{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:4px 12px;
margin-top:40px}
.section-note{color:var(--text-3);font-size:13px;margin:6px 0 14px;max-width:70ch}
.notice{margin:0 0 12px;padding:10px 14px;border-radius:10px;background:var(--warn-bg);color:var(--warn);
font-size:13.5px;font-weight:500}
.calls{display:grid;grid-template-columns:repeat(auto-fill,minmax(285px,1fr));gap:12px}
.call{background:var(--surface);border:1px solid var(--hair);border-radius:var(--radius);box-shadow:var(--shadow);
padding:16px 18px 17px;transition:border-color .2s var(--ease-out),box-shadow .2s var(--ease-out)}
.call-top{display:flex;align-items:center;justify-content:space-between;gap:8px}
.ticker{font-size:16px;font-weight:600;letter-spacing:-.012em}
.slice{display:flex;align-items:center;gap:10px;margin-top:14px}
.track{flex:1;height:6px;border-radius:999px;background:var(--lavender);overflow:hidden}
.track span{display:block;height:100%;background:var(--blue);border-radius:999px;
clip-path:inset(0 calc((1 - var(--w)) * 100%) 0 0 round 999px)}
.slice-txt{font-size:12.5px;color:var(--text-2);white-space:nowrap;font-variant-numeric:tabular-nums}
.order{font-size:12.5px;color:var(--text-3);margin-top:4px}
.why{margin:12px 0 0;font-size:14px;line-height:1.55}
details{margin-top:10px}
summary{display:inline-flex;align-items:center;gap:4px;cursor:pointer;list-style:none;user-select:none;
font-size:13px;font-weight:500;color:var(--blue);transition:transform .15s var(--ease-out)}
summary::-webkit-details-marker{display:none}
summary:active{transform:scale(.97)}
summary .chev{transition:transform .25s var(--ease-out)}
details[open] summary .chev{transform:rotate(90deg)}
details::details-content{block-size:0;overflow:hidden;
transition:block-size .3s var(--ease-out),content-visibility .3s allow-discrete}
details[open]::details-content{block-size:auto}
.more p{margin:8px 0 0;font-size:13px;line-height:1.6;color:var(--text-2)}

footer{margin-top:40px}
.spend{padding:18px 20px 20px}
.spend-top{display:flex;flex-wrap:wrap;align-items:flex-end;justify-content:space-between;gap:6px 16px}
.spend .big{font-size:21px;font-weight:600;letter-spacing:-.025em;margin-top:6px;font-variant-numeric:tabular-nums}
.spend .of{font-size:14px;font-weight:500;letter-spacing:0;color:var(--text-3)}
.spend .calls-n{font-size:13px;color:var(--text-3)}
.meter{height:6px;border-radius:999px;background:var(--lavender);margin-top:14px;overflow:hidden}
.meter span{display:block;height:100%;width:max(calc(var(--w) * 100%),6px);background:var(--blue);border-radius:999px}
.banner{display:flex;align-items:center;justify-content:center;gap:9px;margin-top:14px;padding:13px 16px;
border-radius:12px;background:var(--navy);color:#fff;font-size:14px;font-weight:500;text-align:center}
.banner svg{flex:none;opacity:.8}
.fine{font-size:12.5px;color:var(--text-3);text-align:center;margin:14px 0 0}

@media (hover:hover) and (pointer:fine){
tbody tr:hover{background:rgba(26,35,64,.022)}
.call:hover{border-color:rgba(26,35,64,.15);box-shadow:0 1px 1px rgba(26,35,64,.03),0 10px 28px -10px rgba(26,35,64,.16)}
summary:hover{color:#3A44C0}}

@media (prefers-reduced-motion:no-preference){
.reveal{animation:enter .6s var(--ease-out) both;animation-delay:calc(var(--i,0) * 55ms)}
svg .line{stroke-dasharray:1;stroke-dashoffset:1;animation:draw 1.2s var(--ease-out) .3s forwards}
svg .area,svg .dot{opacity:0;animation:fade .6s var(--ease-out) .9s forwards}
.track span{animation:grow .9s var(--ease-out) both;animation-delay:calc(var(--i,0) * 55ms + .25s)}
.live-dot::after{animation:ping 2.4s var(--ease-out) infinite}}
@keyframes enter{from{opacity:0;transform:translateY(10px);filter:blur(4px)}}
@keyframes draw{to{stroke-dashoffset:0}}
@keyframes fade{to{opacity:1}}
@keyframes grow{from{clip-path:inset(0 100% 0 0 round 999px)}}
@keyframes ping{0%{transform:scale(1);opacity:.55}70%,100%{transform:scale(2.8);opacity:0}}

@media (max-width:640px){
main{padding:26px 16px 36px}
h1{font-size:22px}
.lede{font-size:14.5px}
.stats{grid-template-columns:repeat(2,minmax(0,1fr))}
.stat{padding:14px 14px 16px}
.stat:nth-child(3){border-left:0}
.stat:nth-child(n+3){border-top:1px solid var(--hair-2)}
.label{font-size:12.5px}
.value{font-size:22px}
.card-head{padding:14px 14px 2px}
.card-body{padding:10px 14px 14px}
.chart-wrap{padding:4px 6px 10px}
svg.wide{display:none}svg.narrow{display:block}
svg text{font-size:10.5px}
.table-wrap{padding:0 4px 6px}
th{font-size:11.5px;padding:9px 6px;white-space:normal;vertical-align:bottom}
td{font-size:13px;padding:10px 6px}
.yr{display:none}
td .plpct{display:table;margin:3px 0 0 auto}
.spend{padding:14px}}
"""

JS = """
(function(){
  var full={day:'numeric',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit',timeZoneName:'short'};
  var short={weekday:'short',hour:'2-digit',minute:'2-digit'};
  function ago(ms){
    var m=Math.round(ms/60000); if(m<1) return 'just now'; if(m<60) return m+' min ago';
    var h=Math.round(m/60); if(h<24) return h+(h===1?' hour ago':' hours ago');
    var d=Math.round(h/24); return d+(d===1?' day ago':' days ago');
  }
  function times(){
    document.querySelectorAll('time[data-utc]').forEach(function(el){
      var d=new Date(el.getAttribute('data-utc')); if(isNaN(d)) return;
      if(el.hasAttribute('data-ago')){ el.textContent=ago(Date.now()-d); el.title=d.toLocaleString(undefined,full); }
      else el.textContent=d.toLocaleString(undefined, el.hasAttribute('data-short')?short:full);
    });
  }
  times(); setInterval(times,60000);

  var holder=document.getElementById('chart-data'), wrap=document.querySelector('.chart-wrap');
  if(!holder||!wrap) return;
  var pts=JSON.parse(holder.textContent), tip=wrap.querySelector('.tip');
  function money(v,signed){
    var s=v<0?'\\u2212':(signed&&v>0?'+':'');
    return s+'$'+Math.abs(v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
  }
  function row(color,label,value,signed,cls){
    var r=document.createElement('div'); r.className='r'+(cls?' '+cls:'');
    var s=document.createElement('span');
    if(color){ var i=document.createElement('i'); i.style.background=color; s.appendChild(i); }
    s.appendChild(document.createTextNode(label));
    var b=document.createElement('b'); b.textContent=money(value,signed);
    if(signed) b.style.color=value<0?'#BE2B2B':(value>0?'#15803D':'');
    r.appendChild(s); r.appendChild(b); return r;
  }
  function fill(p){
    tip.textContent='';
    var t=document.createElement('div'); t.className='t'; t.textContent=p.d; tip.appendChild(t);
    if(p.a!==null) tip.appendChild(row('#4A55D6','AI account',p.a));
    if(p.b!==null) tip.appendChild(row('#C2410C','Buy & hold',p.b));
    if(p.a!==null&&p.b!==null) tip.appendChild(row(null,'AI vs buy & hold',p.a-p.b,true,'diff'));
  }
  wrap.querySelectorAll('svg.chart').forEach(function(svg){
    function list(name){ return (svg.getAttribute(name)||'').split(',').map(function(s){ return s===''?null:+s; }); }
    var xs=list('data-xs'), ya=list('data-ya'), yb=list('data-yb'), vb=svg.viewBox.baseVal, last=-1;
    var cross=svg.querySelector('.cross'), dots=[[svg.querySelector('.hdot.ai'),ya],[svg.querySelector('.hdot.bh'),yb]];
    function move(e){
      var r=svg.getBoundingClientRect(); if(!r.width) return;
      var k=vb.width/r.width, x=(e.clientX-r.left)*k, i=0;
      for(var j=1;j<xs.length;j++) if(Math.abs(xs[j]-x)<Math.abs(xs[i]-x)) i=j;
      cross.setAttribute('x1',xs[i]); cross.setAttribute('x2',xs[i]);
      dots.forEach(function(d){
        var y=d[1][i]; if(y===null){ d[0].classList.remove('on'); return; }
        d[0].setAttribute('cx',xs[i]); d[0].setAttribute('cy',y); d[0].classList.add('on');
      });
      if(i!==last){ last=i; fill(pts[i]); }
      // beside the crosshair (right of it, or left near the right edge), level with the points, never over them
      var w=wrap.getBoundingClientRect(), ys=[ya[i],yb[i]].filter(function(v){ return v!==null; });
      var tw=tip.offsetWidth, th=tip.offsetHeight, px=r.left-w.left+xs[i]/k;
      var py=r.top-w.top+(Math.min.apply(null,ys)+Math.max.apply(null,ys))/2/k;
      var left=px+14; if(left+tw>w.width-4) left=px-tw-14; left=Math.max(4,left);
      var top=Math.max(4,Math.min(w.height-th-4,py-th/2));
      tip.style.transform='translate('+left+'px,'+top+'px)';
      wrap.classList.add('hovering');
    }
    svg.addEventListener('pointermove',move);
    svg.addEventListener('pointerdown',move);
    svg.addEventListener('pointerleave',function(){ wrap.classList.remove('hovering'); });
  });
})();
"""


def render(data: dict) -> str:
    h, m, spend, calls = data["headline"], data["market"], data["spend"], data["calls"]
    if m.get("is_open") is True:
        market = '<span class="pill live"><i class="live-dot"></i>Market open</span>'
    elif m.get("is_open") is False:
        nxt = (f' · opens <time data-utc="{m["next_open"]}" data-short>{utc_time(m["next_open"], "%a %H:%M UTC")}'
               '</time>') if m.get("next_open") else ""
        market = f'<span class="pill">US market closed{nxt}</span>'
    else:
        market = ""
    updated = data["generated_at"]
    n_stocks = len(data["stocks"])
    cap = f'${data["start_capital"]:,.0f}'
    eq_note = "Live" if m.get("is_open") else "At the last market close"
    if h["buy_hold"] is None:
        bh_note = "Available after the first run"
    else:
        when = "At live prices" if h["buy_hold_live"] else f'At the {nice_day(h["buy_hold_day"], year=False)} close'
        gap = h["vs_buy_hold"]
        verdict = ("AI level with it" if tone(gap) == "flat" else
                   f'AI <span class="{tone(gap)}">{money(abs(gap))}</span> {"ahead" if gap > 0 else "behind"}')
        bh_note = f"{when}<br>{verdict}"
    cash_share = h["cash"] / h["equity"] if h["equity"] else 0
    stocks = ", ".join(data["stocks"])
    budget = spend["budget"] or 0
    used = min(spend["usd"] / budget, 1) if budget else 0
    month_name = datetime.strptime(spend["month"], "%Y-%m").strftime("%B %Y")
    calls_sub = f' <span class="h2sub">· run of {nice_day(calls["date"])}</span>' if calls.get("date") else ""
    n_calls = len(calls.get("items") or [])

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<meta name="theme-color" content="#FAFAFB">
<title>TradingAgents demo · Vault board dashboard</title>
<style>{CSS}</style>
</head>
<body>
<main>
<header class="reveal" style="--i:0">
  <div class="brand">Vault · Board dashboard</div>
  <div class="titlerow">
    <h1>TradingAgents demo account</h1>
    <div class="pills"><span class="pill">Paper money</span>{market}</div>
  </div>
  <p class="lede">AI agents trade a simulated {cap} Alpaca paper account, started {nice_day(data["start_date"])}.
  {n_stocks} stocks ({esc(stocks)}), an equal slice each.</p>
  <p class="updated">Updated <time data-utc="{updated}" data-ago>{utc_time(updated)}</time></p>
</header>

<section class="stats reveal" style="--i:1">
  <div class="stat"><div class="label">Account value</div>
    <div class="value" aria-label="{money(h["equity"])}">{money_html(h["equity"])}</div>
    <div class="sub">{eq_note}</div></div>
  <div class="stat"><div class="label">Since the {cap} start</div>
    <div class="value {tone(h["change"])}">{money_html(h["change"], signed=True)}</div>
    <div class="sub"><span class="badge {tone(h["change"])}">{pct(h["change_pct"])}</span></div></div>
  <div class="stat"><div class="label">Buy &amp; hold, same {n_stocks} stocks</div>
    <div class="value">{money_html(h["buy_hold"])}</div><div class="sub">{bh_note}</div></div>
  <div class="stat"><div class="label">Cash</div><div class="value">{money_html(h["cash"])}</div>
    <div class="sub">{cash_share:.0%} of the account</div></div>
</section>

<section class="card reveal" style="--i:2">
  <div class="card-head"><h2>Account value vs buy &amp; hold</h2>
    <div class="legend"><span><i class="sw ai"></i>AI account</span><span><i class="sw bh"></i>Buy &amp; hold</span>
    <span><i class="sw start"></i>{cap} start</span></div></div>
  {chart_html(data["chart"], data["start_capital"])}
</section>

<section class="card reveal" style="--i:3">
  <div class="card-head"><h2>Positions</h2></div>
  {_positions_html(data["positions"])}
</section>

<section class="card reveal" style="--i:4">
  <div class="card-head"><h2>Recent trades <span class="h2sub">· fills</span></h2></div>
  {_fills_html(data["fills"])}
</section>

<section>
  <div class="section-head reveal" style="--i:5"><h2>Latest AI calls{calls_sub}</h2></div>
  <p class="section-note reveal" style="--i:5">The bar shows how much of each stock's slice the AI wants in the
  stock after its call. Orders go in after the US close and fill at the next open.</p>
  {_calls_html(calls, first=6)}
</section>

<footer class="reveal" style="--i:{6 + n_calls}">
  <div class="card spend">
    <div class="spend-top"><div><div class="label">Claude spend · {esc(month_name)}</div>
      <div class="big">{money(spend["usd"])} <span class="of">of {money(budget).replace(".00", "")} budget</span>
      </div></div><div class="calls-n">{spend["decisions"]} AI calls this month</div></div>
    <div class="meter" role="img" aria-label="{used:.0%} of the monthly budget used"><span style="--w:{used:.4f}">
    </span></div>
  </div>
  <div class="banner">{INFO}<span>{esc(BANNER)}</span></div>
  <p class="fine">Updates after each nightly run and hourly while the US market is open.
  Data: Alpaca paper account and the bot's run reports.</p>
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

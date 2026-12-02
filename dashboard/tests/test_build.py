"""Tests for the dashboard's data shaping. No network, no keys: run with `python -m pytest -q dashboard/tests`."""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from dashboard import build as b

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "dashboard" / "sample_data.json"
NOW = datetime(2026, 12, 2, 16, 5, tzinfo=timezone.utc)

LEDGER_HEADER = ("date,ticker,mode,rating,price,current_weight,target_weight,action,notional,qty,sleeve_value,"
                 "order_id,cost_usd,minutes,note\n")

REPORT = """# TradingAgents demo · {day} · {mode}

Cadence: daily · Claude spend this run $2.65 · this month $2.65 of $100

| Stock | Call | In stock before → after | Order | Sleeve value | Claude cost |
|---|---|---|---|---|---|
| NVDA | Overweight | 0% → 75% | buy $150.00 | $200.00 | $0.52 |
| KO | Hold | 0% → 0% | none | $200.00 | $0.49 |

- **NVDA** – Initiate a scaled-in long position near $152.55 (RSI 39.32 recovering) vs. the 50-SMA. Deploy 30-40% now
- **KO** – Since the portfolio holds no KO shares there is nothing to trim.
"""


def make_state(tmp_path, equity="", ledger="", reports=None, usage=None, sleeves=None):
    state = tmp_path / "state"
    (state / "reports").mkdir(parents=True)
    (state / "equity.csv").write_text(equity, encoding="utf-8")
    (state / "ledger.csv").write_text(LEDGER_HEADER + ledger, encoding="utf-8")
    for day, text in (reports or {}).items():
        (state / "reports" / f"{day}.md").write_text(text, encoding="utf-8")
    (state / "usage.json").write_text(json.dumps(usage or {}), encoding="utf-8")
    (state / "sleeves.json").write_text(json.dumps(sleeves or {
        "start_date": "2026-11-30", "alloc": {"NVDA": 200.0, "KO": 200.0},
        "start_prices": {"NVDA": 150.0, "KO": 100.0}}), encoding="utf-8")
    config = tmp_path / "config.yaml"
    config.write_text("start_capital: 1000  # USD\ntickers: [NVDA, KO]\nmonthly_budget_usd: 100\n", encoding="utf-8")
    return b.load_state(state, config)


def raw_account(equity="1000.00", cash="1000.00", **extra):
    return {"account": {"account_number": "PA123SECRETISH", "equity": equity, "cash": cash}, **extra}


# ---------------------------------------------------------------- state files

def test_equity_csv_keeps_the_later_row_for_a_repeated_date(tmp_path):
    path = tmp_path / "equity.csv"
    path.write_text("2026-11-30,1000.00,1000.00\n2026-11-30,1001.50,1000.25\n\nnot,a,row\n"
                    "2026-12-01,998.29,1020.62\n", encoding="utf-8")
    assert b.read_equity(path) == {"2026-11-30": (1001.5, 1000.25), "2026-12-01": (998.29, 1020.62)}


def test_ledger_ignores_dry_run_rows(tmp_path):
    path = tmp_path / "ledger.csv"
    path.write_text(LEDGER_HEADER +
                    "2026-11-30,NVDA,dry run,Hold,150.49,0.0,0.0,none,0.0,0.0,200.0,,0.531,6.4,no change\n"
                    "2026-11-30,NVDA,paper,Overweight,152.55,0.0,0.75,buy,150.0,0.0,200.0,x,0.517,6.8,\n",
                    encoding="utf-8")
    rows = b.read_ledger(path)
    assert [r["mode"] for r in rows] == ["paper"]


def test_report_gives_call_share_after_order_and_first_sentence():
    parsed = b.parse_report(REPORT.format(day="2026-12-01", mode="Alpaca paper account"))
    assert parsed["dry_run"] is False
    nvda, ko = parsed["items"]
    assert (nvda["ticker"], nvda["call"], nvda["share_after"], nvda["order"]) == ("NVDA", "Overweight", 0.75,
                                                                                  "buy $150.00")
    assert nvda["summary"] == ("Initiate a scaled-in long position near $152.55 (RSI 39.32 recovering) "
                               "vs. the 50-SMA.")
    assert nvda["detail"] == "Deploy 30-40% now…"  # the rest after the first sentence; cut off by the bot
    assert ko["share_after"] == 0.0 and ko["order"] == "none"
    assert ko["detail"] == ""  # one sentence only: nothing more to expand


def test_dry_run_report_is_flagged():
    assert b.parse_report(REPORT.format(day="2026-12-01", mode="DRY RUN – no orders"))["dry_run"] is True


def test_newest_report_wins_and_ledger_is_the_fallback(tmp_path):
    state = make_state(tmp_path, reports={
        "2026-11-30": REPORT.format(day="2026-11-30", mode="Alpaca paper account").replace("Overweight", "Sell"),
        "2026-12-01": REPORT.format(day="2026-12-01", mode="Alpaca paper account")})
    assert state["calls"]["date"] == "2026-12-01"
    assert state["calls"]["items"][0]["call"] == "Overweight"

    state = make_state(tmp_path / "noreports", ledger=(
        "2026-11-30,NVDA,paper,Overweight,152.55,0.0,0.75,buy,150.0,0.0,200.0,x,0.5,6.8,\n"
        "2026-12-01,NVDA,paper,Hold,156.67,0.75,0.75,none,0.0,0.0,198.83,,0.5,7.1,no change\n"
        "2026-12-02,NVDA,dry run,Sell,150.00,0.75,0.0,sell_all,0.0,0.0,190.0,,0.5,7.0,\n"))
    calls = state["calls"]
    assert calls["date"] == "2026-12-01"  # the dry-run row of 2 Dec is ignored
    assert [(i["ticker"], i["call"], i["share_after"], i["order"]) for i in calls["items"]] == [
        ("NVDA", "Hold", 0.75, "none")]


@pytest.mark.parametrize("text, expected", [
    ("Hold JPM. Watch $315.", "Hold JPM."),
    ("Buy U.S. Steel exposure later. Not now.", "Buy U.S. Steel exposure later."),
    ("Price ~$156.67 holds; RSI 44.38 below 50. Next.", "Price ~$156.67 holds; RSI 44.38 below 50."),
    ("No full stop and cut off mid", "No full stop and cut off mid…"),
    ("", ""),
])
def test_first_sentence(text, expected):
    assert b.first_sentence(text) == expected


def test_first_sentence_is_capped():
    out = b.first_sentence("word " * 100 + ".", limit=50)
    assert len(out) <= 51 and out.endswith("…")


# ---------------------------------------------------------------- Alpaca responses

def test_partial_fills_are_merged_and_newest_comes_first():
    acts = [
        {"activity_type": "FILL", "transaction_time": "2026-12-01T14:30:01.1Z", "symbol": "NVDA", "side": "buy",
         "qty": "0.5", "price": "100", "order_id": "a"},
        {"activity_type": "FILL", "transaction_time": "2026-12-01T14:30:02.123456789Z", "symbol": "NVDA",
         "side": "buy", "qty": "0.5", "price": "102", "order_id": "a"},
        {"activity_type": "FILL", "transaction_time": "2026-12-02T14:31:00Z", "symbol": "KO", "side": "sell",
         "qty": "2", "price": "95", "order_id": "b"},
    ]
    assert b.shape_fills(acts) == [
        {"date": "2026-12-02", "symbol": "KO", "side": "Sell", "qty": 2.0, "price": 95.0, "value": 190.0},
        {"date": "2026-12-01", "symbol": "NVDA", "side": "Buy", "qty": 1.0, "price": 101.0, "value": 101.0},
    ]


def test_history_skips_unfunded_days_and_uses_new_york_dates():
    hist = {"timestamp": [1795755600, 1796014800, 1796101200], "equity": [0, 1000.0, 998.29]}
    assert b.history_points(hist, "2026-11-30") == {"2026-11-30": 1000.0, "2026-12-01": 998.29}


def test_buy_hold_uses_live_prices_only_when_newer_than_the_nightly_run(tmp_path):
    trades = {"trades": {"NVDA": {"t": "2026-12-02T16:00:00Z", "p": 165.0}, "KO": {"t": "2026-12-02T16:00:00Z",
                                                                                     "p": 90.0}}}
    state = make_state(tmp_path, equity="2026-11-30,1000.00,1000.00\n2026-12-01,998.00,1010.00\n")
    data = b.shape(raw_account("997.00", "850.00", latest_trades=trades, clock={
        "timestamp": "2026-12-02T11:00:00-05:00", "is_open": True}), state, NOW)
    h = data["headline"]
    assert (h["buy_hold"], h["buy_hold_live"], h["buy_hold_day"]) == (400.0, True, "2026-12-02")  # 220 + 180
    assert data["chart"][-1] == {"date": "2026-12-02", "account": 997.0, "buy_hold": 400.0, "live": True}

    # after the nightly run has written today's row, its official figure is used
    state = make_state(tmp_path / "later", equity="2026-12-02,996.00,1009.00\n")
    h = b.shape(raw_account("996.00", latest_trades=trades), state, NOW)["headline"]
    assert (h["buy_hold"], h["buy_hold_live"]) == (1009.0, False)


def test_headline_numbers_and_spend(tmp_path):
    state = make_state(tmp_path, equity="2026-11-30,1000.00,1000.00\n",
                       usage={"2026-11": {"usd": 4.9, "decisions": 10}, "2026-12": {"usd": 2.6514, "decisions": 5}})
    data = b.shape(raw_account("996.77", "850.01"), state, NOW)
    h = data["headline"]
    assert (h["equity"], h["change"], h["cash"], h["vs_buy_hold"]) == (996.77, -3.23, 850.01, -3.23)
    assert data["spend"] == {"month": "2026-12", "usd": 2.65, "decisions": 5, "budget": 100.0}
    assert "PA123SECRETISH" not in json.dumps(data)  # the account number never reaches the page


# ---------------------------------------------------------------- page

def test_empty_states_render_when_nothing_has_happened_yet(tmp_path):
    state = make_state(tmp_path)
    data = b.shape(raw_account(clock={"is_open": False, "timestamp": "2026-12-05T10:00:00-05:00",
                                      "next_open": "2026-12-07T09:30:00-05:00"}), state, NOW)
    page = b.render(data)
    assert "No open positions" in page
    assert "No trades yet" in page
    assert "No AI calls yet" in page
    assert "The chart starts after the first run" in page
    assert "US market closed" in page
    assert b.BANNER in page


def test_a_secret_is_never_written(tmp_path):
    state = make_state(tmp_path)
    data = b.shape(raw_account(), state, NOW)
    data["calls"] = {"date": "2026-12-01", "dry_run": False,
                     "items": [{"ticker": "KO", "call": "Hold", "share_after": 0, "order": "none",
                                "summary": "leaked not-a-real-key-0001", "detail": ""}]}
    with pytest.raises(SystemExit):
        b.write_site(data, tmp_path / "site", ["not-a-real-key-0001"])
    assert not (tmp_path / "site" / "index.html").exists()


def test_sample_file_builds_the_whole_page(tmp_path, monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "not-a-real-key-0001")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "fakeSecretValueThatMustNotLeak")
    assert b.main(["--fake", str(SAMPLE), "--out", str(tmp_path / "site")]) == 0
    page = (tmp_path / "site" / "index.html").read_text(encoding="utf-8")
    data = (tmp_path / "site" / "data.json").read_text(encoding="utf-8")
    for text in (page, data):
        assert "not-a-real-key-0001" not in text and "fakeSecretValueThatMustNotLeak" not in text
        assert "PA0000FAKE" not in text and "fake-order-1" not in text
    assert "$996.77" in page and "NVDA" in page and b.BANNER in page
    assert "<script src" not in page and "<link" not in page  # self-contained
    assert "vault" not in page.lower()  # no company name on the public page


def test_call_tracker_marks_each_weekday_and_pads_with_upcoming_days():
    ledger = [{"date": "2026-11-30", "ticker": "NVDA", "rating": "Overweight"},
              {"date": "2026-12-01", "ticker": "NVDA", "rating": "Hold"},
              {"date": "2026-12-01", "ticker": "KO", "rating": "Sell"}]
    tr = b.call_tracker(ledger, ["NVDA", "KO"], "2026-11-30", "2026-12-02", slots=6)
    # Mon 30 Nov to Wed 2 Dec, then Thu, Fri and the next Monday (weekends skipped)
    assert tr["days"] == ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"]
    assert tr["rows"] == [{"ticker": "NVDA", "calls": {"2026-11-30": "Overweight", "2026-12-01": "Hold"}},
                          {"ticker": "KO", "calls": {"2026-12-01": "Sell"}}]
    # a long run keeps only the newest days
    long = b.call_tracker([], ["KO"], "2026-01-05", "2026-12-02", slots=5)
    assert long["days"] == ["2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02"]


def test_slices_show_how_much_of_each_stock_slice_is_invested(tmp_path):
    state = make_state(tmp_path, equity="2026-11-30,1000.00,1000.00\n")
    pos = [{"symbol": "NVDA", "qty": "1", "avg_entry_price": "150", "market_value": "150",
            "unrealized_pl": "0", "unrealized_plpc": "0"}]
    data = b.shape(raw_account("1000.00", "850.00", positions=pos), state, NOW)
    assert data["slices"] == [{"ticker": "NVDA", "alloc": 200.0, "value": 150.0, "share": 0.75},
                              {"ticker": "KO", "alloc": 200.0, "value": 0.0, "share": 0.0}]
    page = b.render(data)
    assert "75%" in page and "85% of the account uninvested" in page


def test_tracker_and_reasoning_render_from_the_ledger_and_report(tmp_path):
    state = make_state(tmp_path, equity="2026-11-30,1000.00,1000.00\n",
                       ledger="2026-12-01,NVDA,paper,Overweight,152.55,0.0,0.75,buy,150.0,0.0,200.0,x,0.5,6.8,\n",
                       reports={"2026-12-01": REPORT.format(day="2026-12-01", mode="Alpaca paper account")})
    page = b.render(b.shape(raw_account(), state, NOW))
    assert 'title="1 Dec 2026: Overweight"' in page
    assert 'title="30 Nov 2026: no run"' in page and 'title="3 Dec 2026: upcoming"' in page
    assert "2 Dec 2026: runs after today&#x27;s US close" in page
    # phones show the first 12 days while the run is young, so the days with calls stay visible
    assert '<i class="up" title="1 Dec 2026' in page and page.count(' ph" title=') == 2 * 10
    assert "75% of its slice · order: buy $150.00" in page
    assert "Read more" in page and "Deploy 30-40% now…" in page

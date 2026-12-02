"""End-to-end dry run with a fake AI and fake broker: no keys, no network, no cost.

Uses its own fixed test config, so changing the live config.yaml (stocks, capital, budget) never breaks this test.
"""
import bot.run as run

TEST_CONFIG = """\
enabled: true
dry_run: true
start_capital: 1000
tickers: [NVDA, NBIS, JPM, XOM, KO]
cadence: auto
monthly_budget_usd: 100
llm:
  provider: anthropic
  quick_model: claude-haiku-4-5
  deep_model: claude-sonnet-5
limits:
  max_order_usd: 250
  min_trade_usd: 5
"""


class FakeGraph:
    calls = ["Overweight", "Underweight", "Hold", "Sell", "Buy"]

    def propagate(self, ticker, date, portfolio=None):
        rating = self.calls[len(self.calls) - len(FakeGraph.calls_left)]
        FakeGraph.calls_left.pop()
        return {"final_trade_decision": f"**Rating**: {rating}\n**Executive Summary**: test call for {ticker}."}, rating


def test_dry_run_writes_report(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "config.yaml").write_text(TEST_CONFIG)
    state = tmp_path / "state"
    FakeGraph.calls_left = list(FakeGraph.calls)
    monkeypatch.setattr(run, "ROOT", root)
    monkeypatch.setattr(run, "STATE", state)
    monkeypatch.setattr(run, "build_graph", lambda cfg: FakeGraph())
    monkeypatch.setattr(run, "last_close", lambda t: 100.0)
    monkeypatch.delenv("ALPACA_API_KEY", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)  # keep test output out of the run summary
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("FORCE", "true")
    assert run.main() == 0
    reports = list((state / "reports").glob("*.md"))
    assert len(reports) == 1
    text = reports[0].read_text()
    assert "DRY RUN" in text and "| NVDA | Overweight | 0% → 75% | buy $150.00 |" in text
    assert not (state / "sleeves.json").exists()  # dry runs never start the live ledger
    assert (state / "ledger.csv").read_text().count("\n") == 6  # header + 5 stocks

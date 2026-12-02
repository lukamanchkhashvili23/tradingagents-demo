# Vault · TradingAgents demo account

TradingAgents (v0.7.1) analyses a small basket of US stocks with Claude and trades a **$1,000 Alpaca paper account**
(simulated money). It runs by itself on GitHub after each US market close and saves a report every time.

**Paper only.** The code connects to Alpaca's paper endpoint and refuses to run on any account that is not a paper
account. No real money can move.

---

## How it decides

Each stock gets an equal slice of the $1,000 (5 stocks = $200 each). The AI team's final call sets how much of that
slice sits in the stock – the same rules as our November test:

| Call | Share of the slice in the stock |
|---|---|
| Buy | 100% |
| Overweight | at least 75% |
| Hold | no change |
| Underweight | at most 25% |
| Sell | 0% |

Orders are sent after the close and fill at the next market open. Single buys are capped at $250 (`config.yaml`).

## One-time setup (about 1 hour, once the Claude credits are claimed)

### 1 · Claude API key
1. A Vault Team **Owner** claims the plan's monthly API credits (claude.ai → Organization settings → Billing →
   API credits), links them to a Console organization and invites you as **Developer**.
2. At **platform.claude.com** → API keys → **Create key** (in the "TradingAgents demo" workspace if one was made).
3. Copy the key straight into GitHub in step 3 – don't paste it anywhere else.

### 2 · Alpaca paper account ($1,000)
1. Sign up at **alpaca.markets** (a paper-only account needs just an email; it works from Georgia).
2. In the dashboard, switch to **Paper**, open the paper account menu and **reset / create** a paper account with
   **$1,000** starting cash.
3. Still in the paper view, **generate API keys** (Key ID + Secret). Generate them *after* the reset – a reset makes
   a new account with new keys.

### 3 · GitHub
1. Create a free GitHub account if you don't have one, then a **private** repository, e.g. `vault-tradingagents-demo`.
2. **Add file → Upload files** and drag in everything from this folder, including the `.github` folder
   (on Windows, enable "Show hidden items" to see it). Commit.
3. **Settings → Secrets and variables → Actions → New repository secret**, three times:
   - `ANTHROPIC_API_KEY` – the Claude key
   - `ALPACA_API_KEY` – the Alpaca Key ID
   - `ALPACA_SECRET_KEY` – the Alpaca Secret

### 4 · First run (check, no orders)
**Actions → TradingAgents demo → Run workflow** with *Dry run* and *Force* ticked. Five stocks take ~40–50 minutes.
The run page shows a summary table; the full report is saved in `state/reports/`.

### 5 · Switch on
Edit `config.yaml`, set `dry_run: false`, commit. From then on it runs automatically on its run days at 21:30 UTC
(01:30 Tbilisi).

## Cost and how often it runs

About **$0.85 of Claude credits per stock per call** (Haiku 4.5 for the analysts, Sonnet 5 for the final call –
estimated from our test; the bot measures the real figure and adjusts).

| Cadence | Calls / month (5 stocks) | Claude cost / month |
|---|---|---|
| weekly (Fri) | ~22 | ~$18 |
| every 2 days (Mon/Wed/Fri) | ~65 | ~$55 |
| daily | ~105 | ~$90 |

With `cadence: auto` it picks the most frequent option that fits `monthly_budget_usd` (default $50 → weekly at
first). Raise the budget to ~$60 for Mon/Wed/Fri or ~$95 for daily. Once the month's budget is reached it pauses until
the next month. Alpaca paper trading is free; GitHub's free plan includes 2,000 minutes a month, enough even for daily.

## Watching it
- `state/reports/YYYY-MM-DD.md` – each run: calls, orders, the agents' one-paragraph reasoning, cost
- `state/equity.csv` – account value vs buy & hold of the same basket
- `state/ledger.csv` – every decision and order
- Alpaca dashboard (paper) for positions; Claude Console → Usage for real spend

## Board dashboard

**Link:** https://lukamanchkhashvili23.github.io/vault-tradingagents-demo/ – a read-only page, no login. Anyone with
the link sees the account value, buy & hold, the chart, positions, recent fills, the latest AI calls and the Claude
spend.

- **Updates** after every trading run (about 22:00–22:30 UTC on weekdays) and hourly on weekdays from 13:15 to
  21:15 UTC, which covers US market hours. GitHub can start scheduled runs a few minutes late.
- **How it works:** `.github/workflows/dashboard.yml` runs `dashboard/build.py`, which reads the Alpaca paper account
  (GET requests only, plus Alpaca's latest prices for a live buy & hold figure) and the `state/` files, then publishes
  `index.html` and `data.json` to GitHub Pages. It never places orders and never commits to the repo. The Alpaca keys
  stay in GitHub secrets; the page holds only the finished numbers, and the workflow checks that before publishing.
- **Pause:** Actions → **Board dashboard** → "…" → **Disable workflow**. The page stays up with its last numbers.
  Turn it back on the same way (**Enable workflow**). To take the page offline: Settings → Pages → **Unpublish site**.
- **Update now:** Actions → **Board dashboard** → **Run workflow**.
- **Local preview with fake data** (no keys, no network):
  ```
  pip install pytest tzdata
  python -m pytest -q dashboard/tests
  python -m dashboard.build --fake dashboard/sample_data.json
  ```
  then open `site/index.html` in a browser. `site/` is not committed.

## Stopping or changing it
- Pause: `enabled: false` in `config.yaml` (or Actions → disable workflow)
- Change stocks, budget, models, limits: `config.yaml`
- Start over: reset the Alpaca paper account, update the two Alpaca secrets, delete `state/sleeves.json`

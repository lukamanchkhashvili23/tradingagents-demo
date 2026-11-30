"""Pure decision logic: no network, no keys. Unit-tested in tests/test_policy.py.

Each stock gets an equal "sleeve" of the account (e.g. $1,000 / 5 = $200).
The agents' final rating sets how much of that sleeve sits in the stock:

    Buy          -> 100% of the sleeve in the stock
    Overweight   -> at least 75%   (raise to 75% if below, otherwise keep)
    Hold         -> no change
    Underweight  -> at most 25%    (cut to 25% if above, otherwise keep)
    Sell         -> 0%             (exit)

These are the same rules as the Nov-2026 paper test in the one-pager.
"""
from __future__ import annotations

import math

# Weekday numbers: Monday=0 ... Friday=4
CADENCE_DAYS = {"daily": {0, 1, 2, 3, 4}, "every_2_days": {0, 2, 4}, "weekly": {4}}
RUNS_PER_MONTH = {"daily": 21.0, "every_2_days": 13.0, "weekly": 4.3}
FREQUENCY_ORDER = ["daily", "every_2_days", "weekly"]  # most to least frequent

# USD per million tokens (input, output). Used only to *estimate* spend for the budget guard;
# the Claude Console usage page is the source of truth.
PRICES = {
    "claude-haiku-4-5": (1.0, 5.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-opus-5-5": (4.0, 20.0),
    "deepseek-flash": (0.30, 1.20),
    "deepseek-v4-pro": (1.32, 3.96),
}
FALLBACK_PRICE = (5.0, 25.0)  # unknown model: assume expensive, so the guard errs on the safe side
DEFAULT_COST_PER_DECISION = 0.85  # estimate before we have measured runs (Haiku 4.5 + Sonnet 5)


def target_weight(rating: str, current: float, ow_min: float = 0.75, uw_max: float = 0.25) -> float:
    if rating == "Buy":
        return 1.0
    if rating == "Overweight":
        return max(current, ow_min)
    if rating == "Underweight":
        return min(current, uw_max)
    if rating == "Sell":
        return 0.0
    return current  # Hold, or an unparseable rating: do nothing


def plan_order(rating: str, qty: float, price: float, sleeve_cash: float, *, max_order_usd: float,
               min_trade_usd: float, fractionable: bool = True, ow_min: float = 0.75,
               uw_max: float = 0.25) -> dict:
    """Turn a rating into one order for this stock's sleeve (or no order)."""
    held = qty * price
    sleeve_value = sleeve_cash + held
    current = held / sleeve_value if sleeve_value > 0 else 0.0
    target = target_weight(rating, current, ow_min, uw_max)
    delta = target * sleeve_value - held
    plan = {"rating": rating, "price": round(price, 4), "sleeve_value": round(sleeve_value, 2),
            "current_weight": round(current, 4), "target_weight": round(target, 4),
            "action": "none", "notional": 0.0, "qty": 0.0, "note": ""}
    if abs(delta) < min_trade_usd:
        plan["note"] = "no change" if abs(target - current) < 1e-9 else "change below minimum trade size"
        return plan
    if delta > 0:
        notional = min(delta, sleeve_cash, max_order_usd)
        if notional < min_trade_usd:
            plan["note"] = "not enough sleeve cash"
            return plan
        if fractionable:
            plan.update(action="buy", notional=round(math.floor(notional * 100) / 100, 2))
        else:
            shares = math.floor(notional / price)
            if shares < 1:
                plan["note"] = "less than one whole share (stock not fractionable)"
                return plan
            plan.update(action="buy", qty=float(shares), notional=round(shares * price, 2))
        if delta > notional:
            plan["note"] = "capped by cash or max order size"
        return plan
    # selling: never capped, because it reduces risk
    if target == 0.0:
        plan.update(action="sell_all", qty=qty, notional=round(held, 2))
        return plan
    sell_qty = (-delta) / price
    sell_qty = math.floor(sell_qty * 1e4) / 1e4 if fractionable else float(math.floor(sell_qty))
    if sell_qty <= 0:
        plan["note"] = "less than one whole share to sell (stock not fractionable)"
        return plan
    plan.update(action="sell", qty=min(sell_qty, qty), notional=round(min(sell_qty, qty) * price, 2))
    return plan


def price_for(model: str) -> tuple[float, float]:
    for name, price in PRICES.items():
        if model.startswith(name):
            return price
    return FALLBACK_PRICE


def cost_usd(usage_metadata: dict) -> float:
    """Estimated USD cost from LangChain usage metadata {model: {input_tokens, output_tokens}}."""
    total = 0.0
    for model, u in usage_metadata.items():
        pin, pout = price_for(model)
        total += (u.get("input_tokens") or 0) / 1e6 * pin + (u.get("output_tokens") or 0) / 1e6 * pout
    return total


def choose_cadence(mode: str, n_tickers: int, budget: float, cost_per_decision: float) -> str:
    """'auto' picks the most frequent cadence whose projected monthly cost fits the budget."""
    if mode != "auto":
        return mode
    for cadence in FREQUENCY_ORDER:
        if RUNS_PER_MONTH[cadence] * n_tickers * cost_per_decision <= budget:
            return cadence
    return "weekly"


def is_run_day(cadence: str, weekday: int) -> bool:
    return weekday in CADENCE_DAYS[cadence]

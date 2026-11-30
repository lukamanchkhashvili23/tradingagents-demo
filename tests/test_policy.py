from bot.policy import choose_cadence, cost_usd, is_run_day, plan_order, target_weight

LIM = dict(max_order_usd=250, min_trade_usd=5)


def test_target_weight_rules():
    assert target_weight("Buy", 0.3) == 1.0
    assert target_weight("Overweight", 0.2) == 0.75
    assert target_weight("Overweight", 0.9) == 0.9
    assert target_weight("Hold", 0.4) == 0.4
    assert target_weight("Underweight", 0.8) == 0.25
    assert target_weight("Underweight", 0.1) == 0.1
    assert target_weight("Sell", 0.6) == 0.0
    assert target_weight("REVIEW", 0.6) == 0.6


def test_first_buy_from_cash():
    p = plan_order("Overweight", 0, 150.0, 200.0, **LIM)
    assert p["action"] == "buy" and p["notional"] == 150.0 and p["target_weight"] == 0.75


def test_buy_capped_by_max_order():
    p = plan_order("Buy", 0, 100.0, 1000.0, **LIM)
    assert p["action"] == "buy" and p["notional"] == 250.0 and "capped" in p["note"]


def test_underweight_trims_to_quarter():
    # 1 share at $150 + $50 cash = $200 sleeve, 75% in -> cut to 25% = $50 held -> sell $100 = 0.6667 sh
    p = plan_order("Underweight", 1.0, 150.0, 50.0, **LIM)
    assert p["action"] == "sell" and abs(p["qty"] - 0.6666) < 1e-4


def test_sell_all_and_hold():
    assert plan_order("Sell", 1.2, 100.0, 80.0, **LIM)["action"] == "sell_all"
    assert plan_order("Hold", 1.2, 100.0, 80.0, **LIM)["action"] == "none"


def test_tiny_changes_ignored():
    p = plan_order("Overweight", 1.0, 148.0, 52.0, **LIM)  # 74% -> 75% is a ~$2 change
    assert p["action"] == "none"


def test_non_fractionable_whole_shares():
    p = plan_order("Buy", 0, 90.0, 200.0, fractionable=False, **LIM)
    assert p["action"] == "buy" and p["qty"] == 2.0


def test_cadence_auto_fits_budget():
    assert choose_cadence("auto", 5, 50, 0.85) == "weekly"
    assert choose_cadence("auto", 5, 60, 0.85) == "every_2_days"
    assert choose_cadence("auto", 5, 100, 0.85) == "daily"
    assert choose_cadence("weekly", 5, 1000, 0.85) == "weekly"


def test_run_days():
    assert is_run_day("every_2_days", 0) and not is_run_day("every_2_days", 1)
    assert is_run_day("weekly", 4) and not is_run_day("weekly", 0)


def test_cost_estimate():
    usage = {"claude-haiku-4-5-20251001": {"input_tokens": 1_000_000, "output_tokens": 100_000},
             "claude-sonnet-5": {"input_tokens": 0, "output_tokens": 100_000}}
    assert abs(cost_usd(usage) - (1.0 + 0.5 + 1.0)) < 1e-9

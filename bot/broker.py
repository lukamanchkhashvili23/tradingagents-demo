"""Alpaca *paper* broker wrapper. Live trading is deliberately impossible from this code."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


@dataclass
class Position:
    qty: float = 0.0
    avg_price: float | None = None


class AlpacaPaper:
    def __init__(self):
        from alpaca.trading.client import TradingClient

        key, secret = os.environ.get("ALPACA_API_KEY"), os.environ.get("ALPACA_SECRET_KEY")
        if not key or not secret:
            raise RuntimeError("ALPACA_API_KEY / ALPACA_SECRET_KEY are not set")
        self.client = TradingClient(key, secret, paper=True)  # hard-coded: paper only
        acct = self.client.get_account()
        if not str(acct.account_number).startswith("PA"):
            raise RuntimeError("Refusing to run: this is not an Alpaca paper account")
        self.account = acct

    # --- account state ---
    def equity(self) -> float:
        return float(self.client.get_account().equity)

    def buying_power(self) -> float:
        return float(self.client.get_account().buying_power)

    def market_open_today(self, day: date) -> bool:
        from alpaca.trading.requests import GetCalendarRequest

        return bool(self.client.get_calendar(GetCalendarRequest(start=day, end=day)))

    def position(self, symbol: str) -> Position:
        try:
            p = self.client.get_open_position(symbol)
            return Position(float(p.qty), float(p.avg_entry_price))
        except Exception:
            return Position()

    def fractionable(self, symbol: str) -> bool:
        try:
            return bool(self.client.get_asset(symbol).fractionable)
        except Exception:
            return False

    def net_filled_cash(self, symbol: str, since: date) -> float:
        """Cash that left the sleeve: filled buys minus filled sells since `since`."""
        from alpaca.trading.enums import OrderSide, QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest

        after = datetime.combine(since, time(0, 0), tzinfo=NY)
        orders = self.client.get_orders(GetOrdersRequest(status=QueryOrderStatus.CLOSED, symbols=[symbol],
                                                         after=after, limit=500))
        spent = 0.0
        for o in orders:
            if not o.filled_qty or not o.filled_avg_price:
                continue
            value = float(o.filled_qty) * float(o.filled_avg_price)
            spent += value if o.side == OrderSide.BUY else -value
        return spent

    def cancel_open_orders(self, symbol: str) -> int:
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest

        open_orders = self.client.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, symbols=[symbol]))
        for o in open_orders:
            self.client.cancel_order_by_id(o.id)
        return len(open_orders)

    # --- orders (queued for the next market open when sent after the close) ---
    def submit(self, symbol: str, plan: dict) -> str:
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest

        if plan["action"] == "buy":
            req = (MarketOrderRequest(symbol=symbol, qty=plan["qty"], side=OrderSide.BUY, time_in_force=TimeInForce.DAY)
                   if plan["qty"] else
                   MarketOrderRequest(symbol=symbol, notional=plan["notional"], side=OrderSide.BUY,
                                      time_in_force=TimeInForce.DAY))
            return str(self.client.submit_order(req).id)
        if plan["action"] == "sell_all":
            return str(self.client.close_position(symbol).id)
        if plan["action"] == "sell":
            req = MarketOrderRequest(symbol=symbol, qty=plan["qty"], side=OrderSide.SELL, time_in_force=TimeInForce.DAY)
            return str(self.client.submit_order(req).id)
        return ""


class FakeBroker:
    """Stand-in used for dry runs without Alpaca keys and for tests."""

    def __init__(self, positions: dict | None = None, filled: dict | None = None, equity: float = 1000.0):
        self.positions = positions or {}
        self.filled = filled or {}
        self._equity = equity
        self.submitted: list[tuple[str, dict]] = []

    def equity(self):
        return self._equity

    def buying_power(self):
        return self._equity

    def market_open_today(self, day):
        return day.weekday() < 5

    def position(self, symbol):
        return self.positions.get(symbol, Position())

    def fractionable(self, symbol):
        return True

    def net_filled_cash(self, symbol, since):
        return self.filled.get(symbol, 0.0)

    def cancel_open_orders(self, symbol):
        return 0

    def submit(self, symbol, plan):
        self.submitted.append((symbol, plan))
        return f"fake-{len(self.submitted)}"

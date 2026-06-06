from __future__ import annotations

import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient


class FakeMT5:
    TIMEFRAME_M1 = 1
    TIMEFRAME_M5 = 5
    TIMEFRAME_M15 = 15
    TIMEFRAME_H1 = 60
    TIMEFRAME_H4 = 240
    TIMEFRAME_D1 = 1440
    ORDER_FILLING_IOC = 1
    ORDER_FILLING_FOK = 2
    ORDER_FILLING_RETURN = 3
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    TRADE_ACTION_DEAL = 10
    TRADE_ACTION_SLTP = 11
    ORDER_TIME_GTC = 20

    def __init__(self):
        self.initialized = False
        self.sent = []

    def initialize(self, **kwargs):
        self.initialized = kwargs
        return True

    def shutdown(self):
        return None

    def last_error(self):
        return (0, "ok")

    def terminal_info(self):
        return SimpleNamespace(connected=True, trade_allowed=True, name="MetaTrader 5", build=5000)

    def account_info(self):
        return SimpleNamespace(
            login=12345678,
            server="Broker-Demo",
            name="Demo User",
            company="Broker",
            currency="USD",
            leverage=100,
            balance=10000.0,
            equity=9950.0,
            margin=150.0,
            margin_free=9800.0,
            margin_level=6633.33,
            trade_allowed=True,
        )

    def version(self):
        return (500, 5000, "test")

    def symbol_info_tick(self, symbol):
        return SimpleNamespace(bid=1.1, ask=1.1002, time=1716192000)

    def symbol_info(self, symbol):
        if symbol == "NOPE":
            return None
        return SimpleNamespace(
            volume_min=0.01,
            volume_max=500.0,
            volume_step=0.01,
            digits=5,
            point=0.00001,
            trade_tick_value=1.0,
            trade_tick_size=0.00001,
            trade_stops_level=0,
            trade_freeze_level=0,
            filling_mode=3,
        )

    def copy_rates_from_pos(self, symbol, timeframe, start, n):
        return [{"time": 1, "open": 1.0, "high": 1.2, "low": 0.9, "close": 1.1, "tick_volume": 10, "spread": 1}]

    def positions_get(self, **kwargs):
        return []

    def order_calc_margin(self, action, symbol, volume, open_price):
        return 12.5

    def order_send(self, request):
        self.sent.append(request)
        return SimpleNamespace(retcode=10009, order=42, comment="done", price=request.get("price", 0.0), volume=request.get("volume", 0.0))

    def symbol_info_session_trade(self, symbol, day, index):
        return None


def client(monkeypatch):
    fake = FakeMT5()
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake)
    monkeypatch.setenv("MT5_ALLOW_READ_ONLY", "1")
    from py_mt5_bridge.app import app

    with TestClient(app) as test_client:
        yield test_client, fake


def test_version_and_account(monkeypatch):
    test_client, _ = next(client(monkeypatch))

    assert test_client.get("/version").status_code == 200
    account = test_client.get("/account").json()
    assert account["login"] == 12345678
    assert account["currency"] == "USD"


def test_symbol_price_bars_and_margin(monkeypatch):
    test_client, _ = next(client(monkeypatch))

    assert test_client.get("/price/EURUSD").json()["ask"] == 1.1002
    assert test_client.get("/bars", params={"symbol": "EURUSD", "timeframe": "H1", "n": 1}).json()["bars"][0]["close"] == 1.1
    assert test_client.get("/symbol/EURUSD").json()["volume_min"] == 0.01
    assert test_client.post("/margin_check", json={"symbol": "EURUSD", "order_type": "buy", "volume": 0.01, "open_price": 1.1}).json()["ok"] is True


def test_place_order(monkeypatch):
    test_client, fake = next(client(monkeypatch))

    response = test_client.post("/order", params={"symbol": "EURUSD", "order_type": "buy", "lot": 0.01})

    assert response.status_code == 200
    assert response.json()["ticket"] == 42
    assert fake.sent[0]["symbol"] == "EURUSD"


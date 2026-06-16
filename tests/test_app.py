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
    COPY_TICKS_ALL = 0
    COPY_TICKS_INFO = 1
    COPY_TICKS_TRADE = 2

    def __init__(self):
        self.initialized = False
        self.sent = []
        self.order_send_call_shapes = []
        self.order_check_requests = []
        self.order_check_call_shapes = []
        self.selected = {}
        self.error = (0, "ok")

    def initialize(self, **kwargs):
        self.initialized = kwargs
        return True

    def shutdown(self):
        return None

    def last_error(self):
        return self.error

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
            name=symbol,
            visible=self.selected.get(symbol, False),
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

    def copy_rates_from(self, symbol, timeframe, date_from, count):
        return self.copy_rates_from_pos(symbol, timeframe, 0, count)

    def copy_rates_range(self, symbol, timeframe, date_from, date_to):
        return self.copy_rates_from_pos(symbol, timeframe, 0, 1)

    def copy_ticks_from(self, symbol, date_from, count, flags):
        return [SimpleNamespace(time=1716192000, bid=1.1, ask=1.1002, last=0.0, volume=0, flags=flags, time_msc=1716192000000, volume_real=0.0)]

    def copy_ticks_range(self, symbol, date_from, date_to, flags):
        if symbol == "MANYTICKS":
            return [
                SimpleNamespace(time=1716192000 + i, bid=1.1, ask=1.1002, last=0.0, volume=0, flags=flags, time_msc=1716192000000 + i, volume_real=0.0)
                for i in range(3)
            ]
        return self.copy_ticks_from(symbol, date_from, 1, flags)

    def symbols_total(self):
        return 2

    def symbols_get(self, group=None):
        return [self.symbol_info("EURUSD"), self.symbol_info("GBPUSD")]

    def symbol_select(self, symbol, select):
        self.selected[symbol] = select
        return True

    def positions_total(self):
        return 0

    def positions_get(self, **kwargs):
        return []

    def orders_total(self):
        return 0

    def orders_get(self, **kwargs):
        return []

    def history_orders_total(self, date_from, date_to):
        return 0

    def history_orders_get(self, *args, **kwargs):
        return []

    def history_deals_total(self, date_from, date_to):
        return 0

    def history_deals_get(self, *args, **kwargs):
        return []

    def market_book_add(self, symbol):
        return True

    def market_book_get(self, symbol):
        if symbol == "NO_DOM":
            self.error = (-2, "Terminal: Invalid params")
            return None
        return [SimpleNamespace(type=0, price=1.1, volume=1, volume_dbl=1.0)]

    def market_book_release(self, symbol):
        return True

    def order_calc_margin(self, action, symbol, volume, open_price):
        return 12.5

    def order_calc_profit(self, action, symbol, volume, price_open, price_close):
        return 1.25

    def order_check(self, *args, **kwargs):
        request = kwargs["request"] if "request" in kwargs else args[0]
        self.order_check_requests.append(request)
        self.order_check_call_shapes.append({"args": len(args), "kwargs": sorted(kwargs)})
        return SimpleNamespace(retcode=0, comment="checked")

    def order_send(self, *args, **kwargs):
        request = kwargs["request"] if "request" in kwargs else args[0]
        self.order_send_call_shapes.append({"args": len(args), "kwargs": sorted(kwargs)})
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


def test_sdk_bridge_endpoints(monkeypatch):
    test_client, _ = next(client(monkeypatch))

    assert test_client.get("/symbols/total").json()["total"] == 2
    assert test_client.post("/symbol/EURUSD/select", json={"select": True}).json()["visible"] is True
    assert test_client.get("/rates/from_pos", params={"symbol": "EURUSD", "timeframe": "H1", "count": 1}).json()["rates"][0]["close"] == 1.1
    assert test_client.get("/ticks/from", params={"symbol": "EURUSD", "date_from": "2024-01-01T00:00:00", "count": 1}).json()["ticks"][0]["ask"] == 1.1002
    assert test_client.post("/order/check", json={"symbol": "EURUSD"}).json()["comment"] == "checked"


def test_ticks_range_rejects_large_windows(monkeypatch):
    test_client, _ = next(client(monkeypatch))

    response = test_client.get("/ticks/range", params={
        "symbol": "EURUSD",
        "date_from": "2026-06-01T00:00:00Z",
        "date_to": "2026-06-02T00:00:01Z",
    })

    assert response.status_code == 413
    assert "split /ticks/range" in response.json()["detail"]


def test_ticks_range_limit_truncates_response(monkeypatch):
    test_client, _ = next(client(monkeypatch))

    response = test_client.get("/ticks/range", params={
        "symbol": "MANYTICKS",
        "date_from": "2026-06-05T23:55:00Z",
        "date_to": "2026-06-05T23:58:30Z",
        "limit": 2,
    })

    body = response.json()
    assert response.status_code == 200
    assert body["count"] == 3
    assert body["returned"] == 2
    assert body["truncated"] is True
    assert len(body["ticks"]) == 2


def test_raw_order_wrappers_use_keyword_request(monkeypatch):
    test_client, fake = next(client(monkeypatch))

    check = test_client.post("/order/check", json={"request": {"symbol": "EURUSD", "volume": 0.01}})
    send = test_client.post("/order/send", json={"symbol": "EURUSD", "price": 1.2, "volume": 0.01})

    assert check.status_code == 200
    assert send.status_code == 200
    assert fake.order_check_requests[-1] == {"symbol": "EURUSD", "volume": 0.01}
    assert fake.order_check_call_shapes[-1] == {"args": 0, "kwargs": ["request"]}
    assert fake.sent[-1]["symbol"] == "EURUSD"
    assert fake.order_send_call_shapes[-1] == {"args": 0, "kwargs": ["request"]}


def test_market_book_unsupported_is_explicit_422(monkeypatch):
    test_client, _ = next(client(monkeypatch))

    response = test_client.get("/market_book/NO_DOM")

    assert response.status_code == 422
    body = response.json()["detail"]
    assert body["symbol"] == "NO_DOM"
    assert body["last_error"] == [-2, "Terminal: Invalid params"]


def test_generic_sdk_call(monkeypatch):
    test_client, _ = next(client(monkeypatch))

    functions = test_client.get("/sdk/functions").json()
    assert "symbol_select" in functions
    response = test_client.post("/sdk/call/symbol_select", json={"args": ["EURUSD", True]})

    assert response.status_code == 200
    assert response.json()["result"] is True


class _FakeRecord:
    """模擬 numpy structured-array 的單筆 record：支援 record[name]。"""

    def __init__(self, data):
        self._data = data

    def __getitem__(self, name):
        return self._data[name]


class _FakeStructArray:
    """模擬 numpy structured array：有 dtype.names、可迭代出 record，
    且 size-1 時 .item() 會回傳『扁平 tuple』——重現舊序列化順序錯誤。"""

    def __init__(self, records, names):
        self._records = [_FakeRecord(r) for r in records]
        self.dtype = SimpleNamespace(names=names)

    def __iter__(self):
        return iter(self._records)

    def item(self):
        if len(self._records) == 1:
            return tuple(self._records[0]._data.values())
        raise ValueError("can only convert an array of size 1 to a Python scalar")


def test_serialize_size_one_structured_array_keeps_field_names():
    """回歸：size-1 rates 視窗須序列化為 [{...}] 而非扁平 [time, open, ...]。"""
    from py_mt5_bridge.app import serialize

    arr = _FakeStructArray([{"time": 100, "open": 1.1, "close": 1.2}],
                           names=("time", "open", "close"))
    assert serialize(arr) == [{"time": 100, "open": 1.1, "close": 1.2}]


def test_serialize_multi_row_structured_array():
    from py_mt5_bridge.app import serialize

    arr = _FakeStructArray(
        [{"time": 100, "open": 1.1}, {"time": 200, "open": 1.2}],
        names=("time", "open"),
    )
    assert serialize(arr) == [{"time": 100, "open": 1.1}, {"time": 200, "open": 1.2}]

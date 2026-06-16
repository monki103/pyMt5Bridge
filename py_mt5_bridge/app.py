from __future__ import annotations

import datetime as dt
import threading
from contextlib import contextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .preflight import PreflightError, initialize_terminal, mt5_module, shutdown_terminal


app = FastAPI(title="pyMt5Bridge", version="0.1.0")
_MT5_LOCK = threading.RLock()
MAX_TICKS_FROM_COUNT = 100_000
MAX_TICK_RANGE_SECONDS = 3_600
DEFAULT_TICK_RANGE_LIMIT = 50_000


class ModifyRequest(BaseModel):
    sl: float | None = None
    tp: float | None = None


class MarginCheckRequest(BaseModel):
    symbol: str
    order_type: str
    volume: float
    open_price: float


class LoginRequest(BaseModel):
    login: int
    password: str
    server: str
    timeout: int | None = None


class SymbolSelectRequest(BaseModel):
    select: bool = True


class SDKCallRequest(BaseModel):
    args: list[Any] = Field(default_factory=list)
    kwargs: dict[str, Any] = Field(default_factory=dict)


class OrderCalcProfitRequest(BaseModel):
    order_type: int | str
    symbol: str
    volume: float
    price_open: float
    price_close: float


class OrderCalcMarginRequest(BaseModel):
    order_type: int | str
    symbol: str
    volume: float
    price: float


class MarketBookAddRequest(BaseModel):
    subscribe: bool = True


def mt5():
    return mt5_module()


@contextmanager
def locked_mt5():
    with _MT5_LOCK:
        yield mt5()


def mt5_call(name: str, *args: Any, **kwargs: Any) -> Any:
    with locked_mt5() as module:
        target = getattr(module, name, None)
        if not callable(target):
            raise HTTPException(status_code=404, detail=f"MT5 callable {name!r} not found")
        return target(*args, **kwargs)


def last_error() -> Any:
    with locked_mt5() as module:
        return serialize(module.last_error())


def timeframe_value(name: str) -> int:
    module = mt5()
    mapping = {
        key.removeprefix("TIMEFRAME_"): value
        for key in dir(module)
        if key.startswith("TIMEFRAME_") and isinstance((value := getattr(module, key)), int)
    }
    if name not in mapping:
        raise HTTPException(status_code=400, detail=f"timeframe must be one of {sorted(mapping)}")
    return mapping[name]


def probe_filling_mode(symbol: str) -> int:
    info = mt5_call("symbol_info", symbol)
    module = mt5()
    if info is None:
        return module.ORDER_FILLING_IOC
    filling_modes = getattr(info, "filling_mode", 0)
    if filling_modes & 2:
        return module.ORDER_FILLING_IOC
    if filling_modes & 1:
        return module.ORDER_FILLING_FOK
    if filling_modes & 4:
        return module.ORDER_FILLING_RETURN
    return module.ORDER_FILLING_IOC


def serialize(value: Any) -> Any:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    # 結構化陣列（如 copy_rates_*）須先於 .item() 判定：size-1 陣列的 .item()
    # 會回傳扁平 tuple、丟失欄位名，使下游收到 [time, open, ...] 而非 [{...}]。
    dtype = getattr(value, "dtype", None)
    dtype_names = getattr(dtype, "names", None)
    if dtype_names:
        return [
            {name: serialize(row[name]) for name in dtype_names}
            for row in value
        ]
    if hasattr(value, "item") and callable(value.item):
        try:
            return serialize(value.item())
        except Exception:
            pass
    if hasattr(value, "_asdict"):
        return {key: serialize(item) for key, item in value._asdict().items()}
    if isinstance(value, dict):
        return {key: serialize(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set):
        return [serialize(item) for item in value]
    if hasattr(value, "tolist") and callable(value.tolist):
        return serialize(value.tolist())
    return {
        key: serialize(getattr(value, key))
        for key in dir(value)
        if not key.startswith("_") and not callable(getattr(value, key))
    }


def as_dict(value: Any) -> dict[str, Any]:
    data = serialize(value)
    if not isinstance(data, dict):
        raise TypeError(f"Expected object serializable as dict, got {type(value).__name__}")
    return data


def parse_tick_flags(flags: str | int) -> int:
    if isinstance(flags, int):
        return flags
    module = mt5()
    mapping = {
        "ALL": module.COPY_TICKS_ALL,
        "INFO": module.COPY_TICKS_INFO,
        "TRADE": module.COPY_TICKS_TRADE,
    }
    value = mapping.get(flags.upper())
    if value is None:
        raise HTTPException(status_code=400, detail="flags must be ALL, INFO, TRADE, or an integer")
    return value


def parse_order_type(order_type: int | str) -> int:
    if isinstance(order_type, int):
        return order_type
    module = mt5()
    key = f"ORDER_TYPE_{order_type.upper()}"
    value = getattr(module, key, None)
    if not isinstance(value, int):
        raise HTTPException(status_code=400, detail=f"Unknown order type: {order_type}")
    return value


def compact_kwargs(**kwargs: Any) -> dict[str, Any]:
    return {key: value for key, value in kwargs.items() if value is not None}


def utc_datetime(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)


def order_request(payload: dict[str, Any]) -> dict[str, Any]:
    request = payload.get("request")
    if isinstance(request, dict) and set(payload) == {"request"}:
        return request
    return payload


def sdk_callable_names() -> list[str]:
    module = mt5()
    return sorted(
        name
        for name in dir(module)
        if not name.startswith("_") and callable(getattr(module, name))
    )


def sdk_constant_names() -> list[str]:
    module = mt5()
    return sorted(
        name
        for name in dir(module)
        if not name.startswith("_") and not callable(getattr(module, name))
    )


@app.on_event("startup")
def startup() -> None:
    with _MT5_LOCK:
        try:
            initialize_terminal()
        except PreflightError as exc:
            raise RuntimeError(str(exc)) from exc


@app.on_event("shutdown")
def shutdown() -> None:
    with _MT5_LOCK:
        shutdown_terminal()


@app.get("/health")
def health() -> dict[str, Any]:
    with locked_mt5() as module:
        info = module.terminal_info()
        account = module.account_info()
    return {
        "status": "ok",
        "connected": bool(info and getattr(info, "connected", False)),
        "trade_allowed": bool(info and getattr(info, "trade_allowed", False)),
        "account_login": getattr(account, "login", None) if account else None,
        "balance": getattr(account, "balance", None) if account else None,
    }


@app.get("/version")
def version() -> dict[str, Any]:
    with locked_mt5() as module:
        info = module.terminal_info()
        version_info = module.version()
    return {
        "status": "ok",
        "mt5_version": list(version_info) if isinstance(version_info, tuple) else version_info,
        "terminal_name": getattr(info, "name", None) if info else None,
        "terminal_build": getattr(info, "build", None) if info else None,
        "connected": bool(info and getattr(info, "connected", False)),
    }


@app.get("/price/{symbol}")
def get_price(symbol: str) -> dict[str, Any]:
    tick = mt5_call("symbol_info_tick", symbol)
    if tick is None:
        raise HTTPException(status_code=404, detail=f"Symbol {symbol} not found")
    return {"symbol": symbol, "bid": tick.bid, "ask": tick.ask, "time": tick.time}


@app.get("/bars")
def get_bars(symbol: str, timeframe: str, n: int) -> dict[str, Any]:
    if n < 1 or n > 5000:
        raise HTTPException(status_code=400, detail="n must be in 1..5000")
    with locked_mt5() as module:
        tf = timeframe_value(timeframe)
        if module.symbol_info(symbol) is None:
            raise HTTPException(status_code=404, detail=f"Symbol {symbol} not found")
        rates = module.copy_rates_from_pos(symbol, tf, 1, n)
        if rates is None:
            raise HTTPException(status_code=500, detail=str(module.last_error()))
    bars = [
        {
            "time": int(row["time"]),
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "tick_volume": int(row["tick_volume"]),
            "spread": int(row["spread"]),
        }
        for row in rates
    ]
    return {"symbol": symbol, "timeframe": timeframe, "bars": bars}


@app.post("/order")
def place_order(
    symbol: str,
    lot: float,
    order_type: str,
    sl: float = 0.0,
    tp: float = 0.0,
    comment: str = "python order",
    magic: int = 123456,
    filling_mode: str | None = None,
) -> dict[str, Any]:
    with locked_mt5() as module:
        if order_type not in ("buy", "sell"):
            raise HTTPException(status_code=400, detail="order_type must be 'buy' or 'sell'")
        action = module.ORDER_TYPE_BUY if order_type == "buy" else module.ORDER_TYPE_SELL
        tick = module.symbol_info_tick(symbol)
        if tick is None:
            raise HTTPException(status_code=404, detail=f"Symbol {symbol} not found")
        price = tick.ask if order_type == "buy" else tick.bid

        if filling_mode is not None:
            modes = {
                "IOC": module.ORDER_FILLING_IOC,
                "FOK": module.ORDER_FILLING_FOK,
                "RETURN": module.ORDER_FILLING_RETURN,
            }
            fill = modes.get(filling_mode.upper())
            if fill is None:
                raise HTTPException(status_code=400, detail="filling_mode must be IOC, FOK, or RETURN")
        else:
            fill = probe_filling_mode(symbol)

        request = {
            "action": module.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": lot,
            "type": action,
            "price": price,
            "sl": sl,
            "tp": tp,
            "deviation": 10,
            "magic": magic,
            "comment": comment[:31],
            "type_time": module.ORDER_TIME_GTC,
            "type_filling": fill,
        }
        result = module.order_send(request)
        if result is None:
            raise HTTPException(status_code=500, detail=str(module.last_error()))
    return {
        "retcode": result.retcode,
        "order": result.order,
        "comment": result.comment,
        "ticket": result.order,
        "price": result.price,
        "volume": result.volume,
    }


@app.get("/positions")
def get_positions() -> list[dict[str, Any]]:
    positions = mt5_call("positions_get")
    if positions is None:
        return []
    return [as_dict(position) for position in positions]


@app.patch("/position/{ticket}")
def modify_position(ticket: int, body: ModifyRequest) -> dict[str, Any]:
    with locked_mt5() as module:
        if body.sl is None and body.tp is None:
            raise HTTPException(status_code=400, detail="at least one of sl/tp must be set")
        positions = module.positions_get(ticket=ticket)
        if not positions:
            raise HTTPException(status_code=404, detail=f"Position {ticket} not found")
        pos = positions[0]
        new_sl = body.sl if body.sl is not None else pos.sl
        new_tp = body.tp if body.tp is not None else pos.tp
        result = module.order_send({
            "action": module.TRADE_ACTION_SLTP,
            "symbol": pos.symbol,
            "position": ticket,
            "sl": new_sl,
            "tp": new_tp,
        })
        if result is None:
            raise HTTPException(status_code=500, detail=str(module.last_error()))
    return {"retcode": result.retcode, "comment": result.comment, "ticket": ticket, "sl": new_sl, "tp": new_tp}


@app.delete("/position/{ident}")
def close_position(ident: str) -> dict[str, Any]:
    with locked_mt5() as module:
        by_ticket = ident.isdigit()
        positions = module.positions_get(ticket=int(ident)) if by_ticket else module.positions_get(symbol=ident)
        if not positions:
            detail = f"Position {ident} not found" if by_ticket else "No position found"
            raise HTTPException(status_code=404, detail=detail)
        pos = positions[0]
        close_type = module.ORDER_TYPE_SELL if pos.type == 0 else module.ORDER_TYPE_BUY
        tick = module.symbol_info_tick(pos.symbol)
        if tick is None:
            raise HTTPException(status_code=404, detail=f"Symbol {pos.symbol} not found")
        price = tick.bid if close_type == module.ORDER_TYPE_SELL else tick.ask
        result = module.order_send({
            "action": module.TRADE_ACTION_DEAL,
            "symbol": pos.symbol,
            "volume": pos.volume,
            "type": close_type,
            "position": pos.ticket,
            "price": price,
            "deviation": 10,
            "magic": 123456,
            "comment": "close order",
            "type_time": module.ORDER_TIME_GTC,
            "type_filling": probe_filling_mode(pos.symbol),
        })
        if result is None:
            raise HTTPException(status_code=500, detail=str(module.last_error()))
        response = {"retcode": result.retcode, "comment": result.comment}
        if by_ticket:
            response.update({"ticket": pos.ticket, "close_price": result.price, "volume": result.volume})
    return response


@app.get("/symbol/{symbol}")
def get_symbol_spec(symbol: str) -> dict[str, Any]:
    info = mt5_call("symbol_info", symbol)
    if info is None:
        raise HTTPException(status_code=404, detail=f"Symbol {symbol} not found")
    return {
        "symbol": symbol,
        "volume_min": float(info.volume_min),
        "volume_max": float(info.volume_max),
        "volume_step": float(info.volume_step),
        "digits": int(info.digits),
        "point": float(info.point),
        "tick_value": float(info.trade_tick_value),
        "tick_size": float(info.trade_tick_size),
        "stops_level": int(info.trade_stops_level),
        "freeze_level": int(info.trade_freeze_level),
        "filling_modes": int(info.filling_mode),
    }


@app.post("/margin_check")
def margin_check(body: MarginCheckRequest) -> dict[str, Any]:
    with locked_mt5() as module:
        if body.order_type not in ("buy", "sell"):
            raise HTTPException(status_code=400, detail="order_type must be 'buy' or 'sell'")
        if module.symbol_info(body.symbol) is None:
            raise HTTPException(status_code=404, detail=f"Symbol {body.symbol} not found")
        action = module.ORDER_TYPE_BUY if body.order_type == "buy" else module.ORDER_TYPE_SELL
        required = module.order_calc_margin(action, body.symbol, body.volume, body.open_price)
        if required is None:
            raise HTTPException(status_code=500, detail=str(module.last_error()))
        account = module.account_info()
        if account is None:
            raise HTTPException(status_code=500, detail="Cannot retrieve account info")
    free_margin = float(account.margin_free)
    equity = float(account.equity)
    return {"required_margin": float(required), "free_margin": free_margin, "equity": equity, "ok": float(required) <= free_margin}


@app.get("/account")
def get_account() -> dict[str, Any]:
    account = mt5_call("account_info")
    if account is None:
        raise HTTPException(status_code=500, detail="Cannot retrieve account info")
    return {
        "login": int(account.login),
        "server": getattr(account, "server", None),
        "name": getattr(account, "name", None),
        "company": getattr(account, "company", None),
        "currency": getattr(account, "currency", None),
        "leverage": getattr(account, "leverage", None),
        "balance": float(account.balance),
        "equity": float(account.equity),
        "margin": float(getattr(account, "margin", 0.0)),
        "free_margin": float(account.margin_free),
        "margin_level": float(getattr(account, "margin_level", 0.0)),
    }


@app.get("/terminal")
def get_terminal() -> dict[str, Any]:
    info = mt5_call("terminal_info")
    if info is None:
        raise HTTPException(status_code=500, detail=f"Cannot retrieve terminal info: {last_error()}")
    return as_dict(info)


@app.get("/last_error")
def get_last_error() -> Any:
    return last_error()


@app.post("/login")
def login(body: LoginRequest) -> dict[str, Any]:
    kwargs = {"password": body.password, "server": body.server}
    if body.timeout is not None:
        kwargs["timeout"] = body.timeout
    ok = mt5_call("login", body.login, **kwargs)
    return {"ok": bool(ok), "last_error": last_error()}


@app.get("/symbols/total")
def get_symbols_total() -> dict[str, int]:
    return {"total": int(mt5_call("symbols_total"))}


@app.get("/symbols")
def get_symbols(group: str | None = None) -> list[dict[str, Any]]:
    symbols = mt5_call("symbols_get", group=group) if group is not None else mt5_call("symbols_get")
    if symbols is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    return [as_dict(symbol) for symbol in symbols]


@app.get("/symbol/{symbol}/tick")
def get_symbol_tick(symbol: str) -> dict[str, Any]:
    tick = mt5_call("symbol_info_tick", symbol)
    if tick is None:
        raise HTTPException(status_code=404, detail=f"Symbol {symbol} tick not found")
    return as_dict(tick)


@app.post("/symbol/{symbol}/select")
def select_symbol(symbol: str, body: SymbolSelectRequest) -> dict[str, Any]:
    ok = mt5_call("symbol_select", symbol, body.select)
    info = mt5_call("symbol_info", symbol)
    return {
        "symbol": symbol,
        "selected": bool(ok),
        "visible": getattr(info, "visible", None) if info else None,
        "last_error": last_error(),
    }


@app.get("/rates/from_pos")
def get_rates_from_pos(symbol: str, timeframe: str, start_pos: int = 0, count: int = 100) -> dict[str, Any]:
    rates = mt5_call("copy_rates_from_pos", symbol, timeframe_value(timeframe), start_pos, count)
    if rates is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    return {"symbol": symbol, "timeframe": timeframe, "rates": serialize(rates)}


@app.get("/rates/from")
def get_rates_from(symbol: str, timeframe: str, date_from: dt.datetime, count: int = 100) -> dict[str, Any]:
    rates = mt5_call("copy_rates_from", symbol, timeframe_value(timeframe), date_from, count)
    if rates is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    return {"symbol": symbol, "timeframe": timeframe, "rates": serialize(rates)}


@app.get("/rates/range")
def get_rates_range(symbol: str, timeframe: str, date_from: dt.datetime, date_to: dt.datetime) -> dict[str, Any]:
    rates = mt5_call("copy_rates_range", symbol, timeframe_value(timeframe), date_from, date_to)
    if rates is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    return {"symbol": symbol, "timeframe": timeframe, "rates": serialize(rates)}


@app.get("/ticks/from")
def get_ticks_from(symbol: str, date_from: dt.datetime, count: int = 100, flags: str | int = "ALL") -> dict[str, Any]:
    if count < 1 or count > MAX_TICKS_FROM_COUNT:
        raise HTTPException(status_code=400, detail=f"count must be in 1..{MAX_TICKS_FROM_COUNT}")
    ticks = mt5_call("copy_ticks_from", symbol, utc_datetime(date_from), count, parse_tick_flags(flags))
    if ticks is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    return {"symbol": symbol, "count": len(ticks), "ticks": serialize(ticks)}


@app.get("/ticks/range")
def get_ticks_range(
    symbol: str,
    date_from: dt.datetime,
    date_to: dt.datetime,
    flags: str | int = "ALL",
    limit: int = DEFAULT_TICK_RANGE_LIMIT,
) -> dict[str, Any]:
    if limit < 1 or limit > MAX_TICKS_FROM_COUNT:
        raise HTTPException(status_code=400, detail=f"limit must be in 1..{MAX_TICKS_FROM_COUNT}")
    date_from_utc = utc_datetime(date_from)
    date_to_utc = utc_datetime(date_to)
    if date_to_utc <= date_from_utc:
        raise HTTPException(status_code=400, detail="date_to must be after date_from")
    span_seconds = (date_to_utc - date_from_utc).total_seconds()
    if span_seconds > MAX_TICK_RANGE_SECONDS:
        raise HTTPException(
            status_code=413,
            detail=(
                f"tick range too large: maximum span is {MAX_TICK_RANGE_SECONDS} seconds; "
                "use /ticks/from with count or split /ticks/range into smaller windows"
            ),
        )

    ticks = mt5_call("copy_ticks_range", symbol, date_from_utc, date_to_utc, parse_tick_flags(flags))
    if ticks is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    total = len(ticks)
    returned_ticks = ticks[:limit] if total > limit else ticks
    return {
        "symbol": symbol,
        "count": total,
        "returned": len(returned_ticks),
        "limit": limit,
        "truncated": total > limit,
        "ticks": serialize(returned_ticks),
    }


@app.get("/positions/total")
def get_positions_total() -> dict[str, int]:
    return {"total": int(mt5_call("positions_total"))}


@app.get("/positions/query")
def query_positions(symbol: str | None = None, group: str | None = None, ticket: int | None = None) -> list[dict[str, Any]]:
    positions = mt5_call("positions_get", **compact_kwargs(symbol=symbol, group=group, ticket=ticket))
    if positions is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    return [as_dict(position) for position in positions]


@app.get("/orders/total")
def get_orders_total() -> dict[str, int]:
    return {"total": int(mt5_call("orders_total"))}


@app.get("/orders")
def get_orders(symbol: str | None = None, group: str | None = None, ticket: int | None = None) -> list[dict[str, Any]]:
    orders = mt5_call("orders_get", **compact_kwargs(symbol=symbol, group=group, ticket=ticket))
    if orders is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    return [as_dict(order) for order in orders]


@app.get("/history/orders/total")
def get_history_orders_total(date_from: dt.datetime, date_to: dt.datetime) -> dict[str, int]:
    return {"total": int(mt5_call("history_orders_total", date_from, date_to))}


@app.get("/history/orders")
def get_history_orders(
    date_from: dt.datetime,
    date_to: dt.datetime,
    group: str | None = None,
    ticket: int | None = None,
    position: int | None = None,
) -> list[dict[str, Any]]:
    orders = mt5_call(
        "history_orders_get",
        date_from,
        date_to,
        **compact_kwargs(group=group, ticket=ticket, position=position),
    )
    if orders is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    return [as_dict(order) for order in orders]


@app.get("/history/deals/total")
def get_history_deals_total(date_from: dt.datetime, date_to: dt.datetime) -> dict[str, int]:
    return {"total": int(mt5_call("history_deals_total", date_from, date_to))}


@app.get("/history/deals")
def get_history_deals(
    date_from: dt.datetime,
    date_to: dt.datetime,
    group: str | None = None,
    ticket: int | None = None,
    position: int | None = None,
) -> list[dict[str, Any]]:
    deals = mt5_call(
        "history_deals_get",
        date_from,
        date_to,
        **compact_kwargs(group=group, ticket=ticket, position=position),
    )
    if deals is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    return [as_dict(deal) for deal in deals]


@app.post("/market_book/{symbol}/add")
def market_book_add(symbol: str, body: MarketBookAddRequest | None = None) -> dict[str, Any]:
    subscribe = True if body is None else body.subscribe
    ok = mt5_call("market_book_add", symbol) if subscribe else mt5_call("market_book_release", symbol)
    return {"symbol": symbol, "ok": bool(ok), "last_error": last_error()}


@app.get("/market_book/{symbol}")
def market_book_get(symbol: str) -> list[dict[str, Any]]:
    book = mt5_call("market_book_get", symbol)
    if book is None:
        raise HTTPException(
            status_code=422,
            detail={
                "symbol": symbol,
                "message": "market book is unavailable for this symbol or broker",
                "last_error": last_error(),
            },
        )
    return [as_dict(item) for item in book]


@app.delete("/market_book/{symbol}")
def market_book_release(symbol: str) -> dict[str, Any]:
    ok = mt5_call("market_book_release", symbol)
    return {"symbol": symbol, "ok": bool(ok), "last_error": last_error()}


@app.post("/order/send")
def send_order(request: dict[str, Any]) -> dict[str, Any]:
    result = mt5_call("order_send", request=order_request(request))
    if result is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    return as_dict(result)


@app.post("/order/check")
def check_order(request: dict[str, Any]) -> dict[str, Any]:
    result = mt5_call("order_check", request=order_request(request))
    if result is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    return as_dict(result)


@app.post("/order/calc_margin")
def calc_margin(body: OrderCalcMarginRequest) -> dict[str, Any]:
    required = mt5_call("order_calc_margin", parse_order_type(body.order_type), body.symbol, body.volume, body.price)
    if required is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    return {"required_margin": float(required)}


@app.post("/order/calc_profit")
def calc_profit(body: OrderCalcProfitRequest) -> dict[str, Any]:
    profit = mt5_call(
        "order_calc_profit",
        parse_order_type(body.order_type),
        body.symbol,
        body.volume,
        body.price_open,
        body.price_close,
    )
    if profit is None:
        raise HTTPException(status_code=500, detail=str(last_error()))
    return {"profit": float(profit)}


@app.get("/sdk/functions")
def get_sdk_functions() -> list[str]:
    return sdk_callable_names()


@app.get("/sdk/constants")
def get_sdk_constants() -> dict[str, Any]:
    module = mt5()
    return {name: serialize(getattr(module, name)) for name in sdk_constant_names()}


@app.post("/sdk/call/{name}")
def call_sdk(name: str, body: SDKCallRequest) -> dict[str, Any]:
    if name.startswith("_") or name not in sdk_callable_names():
        raise HTTPException(status_code=404, detail=f"MT5 callable {name!r} not found")
    result = mt5_call(name, *body.args, **body.kwargs)
    return {"name": name, "result": serialize(result), "last_error": last_error()}


@app.get("/symbol/{symbol}/session")
def get_symbol_session(symbol: str) -> dict[str, Any]:
    with locked_mt5() as module:
        info = module.symbol_info(symbol)
        if info is None:
            raise HTTPException(status_code=404, detail=f"Symbol {symbol} not found")
        tick = module.symbol_info_tick(symbol)
        server_time = tick.time if tick is not None else 0
        is_trading = False
        try:
            server_dt = dt.datetime.fromtimestamp(server_time, tz=dt.timezone.utc)
            mt5_day = (server_dt.weekday() + 1) % 7
            secs_in_day = server_dt.hour * 3600 + server_dt.minute * 60 + server_dt.second
            session_index = 0
            while True:
                result = module.symbol_info_session_trade(symbol, mt5_day, session_index)
                if result is None:
                    break
                from_time, to_time = result
                if from_time <= secs_in_day < to_time:
                    is_trading = True
                    break
                session_index += 1
        except Exception:
            is_trading = True
    return {
        "symbol": symbol,
        "is_trading_session": is_trading,
        "server_time": int(server_time),
        "server_time_iso": dt.datetime.fromtimestamp(server_time, tz=dt.timezone.utc).isoformat() if server_time else None,
    }

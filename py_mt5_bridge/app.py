from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .preflight import PreflightError, initialize_terminal, mt5_module, shutdown_terminal


app = FastAPI(title="pyMt5Bridge", version="0.1.0")


class ModifyRequest(BaseModel):
    sl: float | None = None
    tp: float | None = None


class MarginCheckRequest(BaseModel):
    symbol: str
    order_type: str
    volume: float
    open_price: float


def mt5():
    return mt5_module()


def timeframe_value(name: str) -> int:
    module = mt5()
    mapping = {
        "M1": module.TIMEFRAME_M1,
        "M5": module.TIMEFRAME_M5,
        "M15": module.TIMEFRAME_M15,
        "H1": module.TIMEFRAME_H1,
        "H4": module.TIMEFRAME_H4,
        "D1": module.TIMEFRAME_D1,
    }
    if name not in mapping:
        raise HTTPException(status_code=400, detail=f"timeframe must be one of {sorted(mapping)}")
    return mapping[name]


def probe_filling_mode(symbol: str) -> int:
    module = mt5()
    info = module.symbol_info(symbol)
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


def as_dict(value: Any) -> dict[str, Any]:
    if hasattr(value, "_asdict"):
        return value._asdict()
    if isinstance(value, dict):
        return value
    return {
        key: getattr(value, key)
        for key in dir(value)
        if not key.startswith("_") and not callable(getattr(value, key))
    }


@app.on_event("startup")
def startup() -> None:
    try:
        initialize_terminal()
    except PreflightError as exc:
        raise RuntimeError(str(exc)) from exc


@app.on_event("shutdown")
def shutdown() -> None:
    shutdown_terminal()


@app.get("/health")
def health() -> dict[str, Any]:
    module = mt5()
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
    module = mt5()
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
    tick = mt5().symbol_info_tick(symbol)
    if tick is None:
        raise HTTPException(status_code=404, detail=f"Symbol {symbol} not found")
    return {"symbol": symbol, "bid": tick.bid, "ask": tick.ask, "time": tick.time}


@app.get("/bars")
def get_bars(symbol: str, timeframe: str, n: int) -> dict[str, Any]:
    module = mt5()
    tf = timeframe_value(timeframe)
    if n < 1 or n > 5000:
        raise HTTPException(status_code=400, detail="n must be in 1..5000")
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
    module = mt5()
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
    positions = mt5().positions_get()
    if positions is None:
        return []
    return [as_dict(position) for position in positions]


@app.patch("/position/{ticket}")
def modify_position(ticket: int, body: ModifyRequest) -> dict[str, Any]:
    module = mt5()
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
    module = mt5()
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
    info = mt5().symbol_info(symbol)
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
    module = mt5()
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
    account = mt5().account_info()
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


@app.get("/symbol/{symbol}/session")
def get_symbol_session(symbol: str) -> dict[str, Any]:
    module = mt5()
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


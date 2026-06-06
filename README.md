# pyMt5Bridge

Standalone HTTP bridge for MetaTrader 5.

The bridge exposes a small FastAPI surface over the official `MetaTrader5`
Python package so other Python processes or remote hosts can use MT5 through
HTTP instead of importing the SDK directly.

## Runtime Model

```text
client / strategy
  -> HTTP pyMt5Bridge
  -> MetaTrader5 Python package
  -> local MT5 terminal
  -> broker server
```

`MetaTrader5` is a local terminal SDK. It does not connect to a remote raw MT5
terminal by IP. Run this bridge on the same Windows runtime that can initialize
the MT5 terminal. On macOS/Linux with Wine, run Windows Python inside the same
Wine prefix as MT5 and start this bridge from that Windows Python.

## Install

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .
```

For Wine, use the Wine Windows Python executable instead of native macOS/Linux
Python.

## Configure

Environment variables:

- `MT5_PATH`: optional path to `terminal64.exe`.
- `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER`: optional credentials. Set all
  three to force login, or leave all three empty to use the terminal's current
  logged-in account.
- `MT5_ALLOW_READ_ONLY=1`: allow startup when the account is read-only or does
  not permit trading.

## Run

```powershell
python -m py_mt5_bridge --host 127.0.0.1 --port 8000
```

Smoke test:

```powershell
curl http://127.0.0.1:8000/version
curl http://127.0.0.1:8000/account
```

## API

- `GET /health`
- `GET /version`
- `GET /account`
- `GET /price/{symbol}`
- `GET /bars?symbol=EURUSD&timeframe=H1&n=100`
- `GET /positions`
- `POST /order`
- `PATCH /position/{ticket}`
- `DELETE /position/{ticket_or_symbol}`
- `GET /symbol/{symbol}`
- `GET /symbol/{symbol}/session`
- `POST /margin_check`


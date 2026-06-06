from __future__ import annotations

import importlib
import os
from pathlib import Path
from types import ModuleType
from typing import Any


DEFAULT_MT5_PATH = r"C:\Program Files\MetaTrader 5\terminal64.exe"


class PreflightError(RuntimeError):
    """Raised when the MT5 terminal cannot be initialized safely."""


def load_env_file(path: str | Path = ".env") -> None:
    env_path = Path(path)
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def mt5_module() -> ModuleType:
    try:
        return importlib.import_module("MetaTrader5")
    except ModuleNotFoundError as exc:
        raise PreflightError(
            "MetaTrader5 package is not installed in this Python runtime. "
            "Use Windows Python, or Wine Windows Python in the MT5 Wine prefix."
        ) from exc


def _initialize_kwargs() -> dict[str, Any]:
    path = os.environ.get("MT5_PATH", "").strip() or DEFAULT_MT5_PATH
    login = os.environ.get("MT5_LOGIN", "").strip()
    password = os.environ.get("MT5_PASSWORD", "")
    server = os.environ.get("MT5_SERVER", "").strip()
    supplied = [bool(login), bool(password), bool(server)]

    if any(supplied) and not all(supplied):
        missing = [
            name
            for name, present in (
                ("MT5_LOGIN", bool(login)),
                ("MT5_PASSWORD", bool(password)),
                ("MT5_SERVER", bool(server)),
            )
            if not present
        ]
        raise PreflightError(f"Partial MT5 credentials; missing: {', '.join(missing)}")

    kwargs: dict[str, Any] = {"path": path}
    if all(supplied):
        try:
            kwargs["login"] = int(login)
        except ValueError as exc:
            raise PreflightError(f"MT5_LOGIN must be an integer: {login!r}") from exc
        kwargs["password"] = password
        kwargs["server"] = server
    return kwargs


def initialize_terminal() -> ModuleType:
    load_env_file(os.environ.get("MT5_ENV_FILE", ".env"))
    mt5 = mt5_module()
    kwargs = _initialize_kwargs()
    if not mt5.initialize(**kwargs):
        raise PreflightError(f"MT5 initialize failed: {mt5.last_error()}")

    terminal = mt5.terminal_info()
    if terminal is None:
        raise PreflightError("MT5 terminal_info is unavailable after initialize.")
    if not getattr(terminal, "connected", False):
        raise PreflightError("MT5 terminal is not connected to the broker server.")

    account = mt5.account_info()
    if account is None:
        raise PreflightError("MT5 account_info is unavailable after initialize.")
    if not getattr(account, "trade_allowed", True) and os.environ.get("MT5_ALLOW_READ_ONLY") != "1":
        raise PreflightError(
            "MT5 account does not allow trading. Set MT5_ALLOW_READ_ONLY=1 "
            "only when this bridge is intentionally read-only."
        )
    return mt5


def shutdown_terminal() -> None:
    try:
        mt5_module().shutdown()
    except Exception:
        pass


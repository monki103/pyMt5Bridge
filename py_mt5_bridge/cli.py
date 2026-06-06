from __future__ import annotations

import argparse

import uvicorn


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the MetaTrader 5 HTTP bridge.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host.")
    parser.add_argument("--port", default=8000, type=int, help="Bind port.")
    parser.add_argument("--reload", action="store_true", help="Enable uvicorn reload.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    uvicorn.run(
        "py_mt5_bridge.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
    )
    return 0


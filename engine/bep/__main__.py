"""CLI: python -m bep {worker|api|migrate|backtest|check}"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bep", description="Betting Edge Pro football engine (PAPER ONLY)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("worker", help="run the continuous monitoring worker + Telegram bot")
    a = sub.add_parser("api", help="run the HTTP API")
    a.add_argument("--host", default="0.0.0.0")
    a.add_argument("--port", type=int, default=8000)
    sub.add_parser("migrate", help="create tables (dev/sqlite only; use the SQL migration for Postgres)")
    b = sub.add_parser("backtest", help="event-driven replay backtest")
    b.add_argument("file")
    b.add_argument("--profile", default=None)
    b.add_argument("--monte-carlo", type=int, default=2000)
    sub.add_parser("check", help="print configuration status (no secrets)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from .config import get_settings, load_strategies
    s = get_settings()
    if args.cmd == "worker":
        from .worker import build_worker
        w = build_worker(s, load_strategies(s.strategy_profile))
        asyncio.run(w.run_forever())
    elif args.cmd == "api":
        import uvicorn
        from .api.app import create_app
        uvicorn.run(create_app(s), host=args.host, port=args.port)
    elif args.cmd == "migrate":
        from .db import create_all, make_engine
        if not s.database_url.startswith("sqlite"):
            print("Refusing: apply supabase/migrations/*football_engine.sql to Postgres instead.", file=sys.stderr)
            return 2
        create_all(make_engine(s.database_url))
        print("ok")
    elif args.cmd == "backtest":
        from .backtest.replay import run_backtest
        rep = run_backtest(args.file, load_strategies(args.profile or s.strategy_profile), s,
                           monte_carlo=args.monte_carlo)
        print(json.dumps(rep, indent=2, default=str))
    elif args.cmd == "check":
        from .providers.registry import build_providers
        _, _, notes = build_providers(s, None)
        st = load_strategies(s.strategy_profile)
        print(json.dumps({
            "paper_trading": s.paper_trading, "database": s.database_url.split("://")[0],
            "strategy_profile": s.strategy_profile,
            "strategies": {k: {"version": v.version, "enabled": v.enabled, "approved": v.get("approved")} for k, v in st.items()},
            "telegram_configured": bool(s.telegram_bot_token), "telegram_users": len(s.allowed_user_ids),
            "provider_notes": notes}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

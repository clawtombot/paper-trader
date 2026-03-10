"""
status_server.py — Lightweight FastAPI server for the paper trader status page.
Serves /api/status (portfolio + signals) and /api/trades (trade log).

Run: python status_server.py
Serves on port 8080.
"""

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent / ".env")

try:
    import uvicorn
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.staticfiles import StaticFiles
    from fastapi.responses import FileResponse
except ImportError:
    print("Install: pip install fastapi uvicorn")
    sys.exit(1)

app = FastAPI(title="PHANTOM Paper Trader Status")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


def get_portfolio_data() -> dict:
    """Fetch portfolio data from Alpaca paper account."""
    try:
        from alpaca.trading.client import TradingClient
        api_key = os.getenv("ALPACA_API_KEY")
        api_secret = os.getenv("ALPACA_API_SECRET")
        if not api_key or api_key == "PENDING":
            return {"equity": 500.0, "cash": 500.0, "unrealized_pnl": 0.0, "note": "Alpaca pending setup"}

        client = TradingClient(api_key, api_secret, paper=True)
        account = client.get_account()
        positions = client.get_all_positions()

        pos_list = [
            {
                "symbol": p.symbol,
                "qty": float(p.qty),
                "avg_entry": float(p.avg_entry_price),
                "market_value": float(p.market_value),
                "unrealized_pnl": float(p.unrealized_pl),
            }
            for p in positions
        ]

        return {
            "equity": float(account.equity),
            "cash": float(account.cash),
            "unrealized_pnl": sum(p["unrealized_pnl"] for p in pos_list),
            "positions": pos_list,
        }
    except Exception as e:
        return {"equity": 500.0, "cash": 500.0, "unrealized_pnl": 0.0, "error": str(e)}


def get_latest_signals() -> dict:
    """Run signal collection and return results."""
    try:
        sys.path.insert(0, str(Path(__file__).parent))
        from signals.macro import get_macro_signal
        from signals.sentiment import get_sentiment_signal

        macro = get_macro_signal(os.getenv("FRED_API_KEY"))
        sentiment = get_sentiment_signal()

        return {
            "macro": macro.__dict__,
            "sentiment": sentiment.__dict__,
        }
    except Exception as e:
        return {"error": str(e)}


@app.get("/api/status")
def status():
    """Full status: portfolio + signals + today stats."""
    from logger import get_today_trades, get_summary
    portfolio = get_portfolio_data()
    signals = get_latest_signals()
    today = get_today_trades()
    summary = get_summary()

    today_pnl = sum(t.get("pnl") or 0 for t in today)

    return {
        "portfolio": portfolio,
        "positions": portfolio.get("positions", []),
        "signals": signals,
        "today_trades": len(today),
        "today_pnl": today_pnl,
        "summary": summary,
    }


@app.get("/api/trades")
def trades():
    """Return recent trade log."""
    from logger import get_all_trades
    return get_all_trades(limit=50)


@app.get("/api/run")
def run_cycle_endpoint(dry_run: bool = True):
    """Trigger a trading cycle manually."""
    import threading
    from trader import run_cycle
    result_container = {}

    def _run():
        result_container["result"] = run_cycle(dry_run=dry_run)

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join(timeout=90)
    return result_container.get("result", {"error": "cycle timed out"})


# Serve status page UI
STATUS_DIR = Path(__file__).parent / "status"
if STATUS_DIR.exists():
    app.mount("/", StaticFiles(directory=str(STATUS_DIR), html=True), name="static")


if __name__ == "__main__":
    port = int(os.getenv("STATUS_PORT", "8080"))
    print(f"PHANTOM Paper Trader status server starting on port {port}")
    uvicorn.run(app, host="0.0.0.0", port=port)

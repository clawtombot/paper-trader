"""
trader.py — LLM-driven macro sector rotation trader
Strategy: reads macro + sentiment signals → Claude decides sector ETF rotation → places paper order via Alpaca

Usage:
    python trader.py             # run one cycle
    python trader.py --dry-run   # pull signals + LLM decision, no order placement
    python trader.py --loop 300  # run every 300 seconds
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

PAPER_CAPITAL = 500.0       # simulated starting capital
POSITION_SIZE = 0.20        # 20% of capital per trade
MAX_POSITIONS = 3           # max concurrent sector ETF positions

TRADEABLE_ETFS = {
    "XLK": "Technology Select Sector SPDR",
    "XLF": "Financial Select Sector SPDR",
    "XLE": "Energy Select Sector SPDR",
    "XLV": "Health Care Select Sector SPDR",
    "XLU": "Utilities Select Sector SPDR",
    "XLY": "Consumer Discretionary Select Sector SPDR",
}


# ---------------------------------------------------------------------------
# Signal aggregation
# ---------------------------------------------------------------------------

def collect_signals() -> dict:
    """Pull all signal modules and return a unified signal dict."""
    from signals.macro import get_macro_signal
    from signals.sentiment import get_sentiment_signal
    from signals.earnings import get_earnings_calendar

    print("[signals] Collecting macro signals...")
    macro = get_macro_signal(os.getenv("FRED_API_KEY"))

    print("[signals] Collecting sentiment signals...")
    sentiment = get_sentiment_signal()

    print("[signals] Collecting earnings calendar...")
    earnings = get_earnings_calendar(os.getenv("FINNHUB_API_KEY"), days_ahead=3, days_back=1)

    # Summarize earnings for LLM
    upcoming = [
        f"{e.symbol} reports {e.date} {e.hour}"
        + (f" (EPS surprise {e.eps_surprise_pct:+.1f}%)" if e.eps_surprise_pct else "")
        for e in earnings[:5]
    ]

    return {
        "macro": {
            "regime": macro.regime,
            "rate_direction": macro.rate_direction,
            "fed_tone": macro.fed_tone,
            "cpi_yoy": macro.cpi_latest,
            "unemployment": macro.unemployment,
            "sector_bias": macro.sector_bias,
            "confidence": macro.confidence,
            "trigger_events": macro.trigger_events[:3],
        },
        "sentiment": {
            "fear_greed_score": sentiment.fear_greed_score,
            "fear_greed_label": sentiment.fear_greed_label,
            "market_bias": sentiment.market_bias,
            "wsb_bullish": sentiment.wsb_top_bullish,
            "wsb_bearish": sentiment.wsb_top_bearish,
        },
        "earnings_upcoming": upcoming,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# LLM decision
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """You are a macro sector rotation trading agent managing a $500 paper trading portfolio.

You trade ONLY the following sector ETFs: XLK (Tech), XLF (Financials), XLE (Energy), XLV (Healthcare), XLU (Utilities), XLY (Consumer Discretionary).

Your strategy is macro sector rotation based on:
1. Fed policy tone (hawkish → favor XLF, XLE, XLU; dovish → favor XLK, XLY)
2. Economic regime (growth → risk-on ETFs; contraction → defensive ETFs)
3. Market sentiment (Fear & Greed, WSB flow)
4. Upcoming earnings catalysts

Rules:
- Max 3 open positions at once
- Max 20% of capital ($100) per trade
- Minimum confidence threshold: 0.5 before trading
- No day-trading: hold sectors for multi-day/week rotations
- If uncertain, hold cash — never force a trade

Output format — respond ONLY with valid JSON:
{
  "action": "buy" | "sell" | "hold",
  "symbol": "XLK" | "XLF" | "XLE" | "XLV" | "XLU" | "XLY" | null,
  "qty": <integer shares> | null,
  "reasoning": "<2-3 sentences explaining the decision based on signals>",
  "confidence": <0.0-1.0>,
  "hold_target_days": <integer> | null
}"""


def rule_based_decide(signals: dict, current_positions: list) -> dict:
    """
    Deterministic fallback decision when LLM is unavailable.
    Maps macro signals → sector ETF using the same rotation table as signals/macro.py.
    """
    macro = signals.get("macro", {})
    sentiment = signals.get("sentiment", {})

    regime = macro.get("regime", "uncertain")
    rate = macro.get("rate_direction", "neutral")
    sector = macro.get("sector_bias", "XLF")
    confidence = macro.get("confidence", 0.5)
    fg = sentiment.get("fear_greed_score", 50)
    market_bias = sentiment.get("market_bias", "neutral")

    # Don't trade in extreme fear (F&G < 20) — wait for stabilization
    if fg is not None and fg < 20:
        return {
            "action": "hold",
            "symbol": None,
            "qty": None,
            "reasoning": f"Fear & Greed at {fg} (Extreme Fear) — holding cash, waiting for stabilization before rotation.",
            "confidence": 0.3,
            "hold_target_days": None,
            "engine": "rule-based",
        }

    # Don't overtrade if already in this sector
    open_symbols = [p.get("symbol") for p in current_positions]
    if sector in open_symbols:
        return {
            "action": "hold",
            "symbol": sector,
            "qty": None,
            "reasoning": f"Already holding {sector} — regime={regime}, rate={rate}. No rotation needed.",
            "confidence": confidence,
            "hold_target_days": 5,
            "engine": "rule-based",
        }

    # Calculate share quantity from position size
    # Use a fixed estimate of $100 per share for ETFs (~$100 for XLK, XLF etc)
    budget = PAPER_CAPITAL * POSITION_SIZE
    qty = max(1, int(budget / 100))  # refined by actual price in placement step

    reasoning = (
        f"Macro regime: {regime}. Fed stance: {rate}. "
        f"Fear & Greed: {fg} ({sentiment.get('fear_greed_label','?')}). "
        f"Rotating into {sector} based on macro sector rotation table. "
        f"Confidence: {confidence:.0%}."
    )

    return {
        "action": "buy",
        "symbol": sector,
        "qty": qty,
        "reasoning": reasoning,
        "confidence": confidence,
        "hold_target_days": 7,
        "engine": "rule-based",
    }


def llm_decide(signals: dict, current_positions: list) -> dict:
    """Send signals to Claude and get a trading decision. Falls back to rule-based if LLM unavailable."""
    import anthropic

    client = anthropic.Anthropic(
        api_key=os.getenv("ANTHROPIC_API_KEY", "dummy"),
        base_url=os.getenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
    )

    positions_text = json.dumps(current_positions, indent=2) if current_positions else "None"

    user_message = f"""Current market signals:
{json.dumps(signals, indent=2)}

Current open positions:
{positions_text}

Available capital: ${PAPER_CAPITAL:.2f} paper
Max per trade: ${PAPER_CAPITAL * POSITION_SIZE:.2f}

Based on these signals, what is your trading decision?"""

    try:
        response = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=512,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_message}],
        )

        raw = response.content[0].text.strip()

        # Strip markdown code fences if present
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.strip()

        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            import re
            match = re.search(r'\{.*\}', raw, re.DOTALL)
            if match:
                return json.loads(match.group())
            raise ValueError(f"Could not parse LLM response as JSON: {raw}")

    except Exception as e:
        print(f"[llm] LLM call failed ({e}) — falling back to rule-based engine")
        result = rule_based_decide(signals, current_positions)
        result["engine"] = "rule-based-fallback"
        return result


# ---------------------------------------------------------------------------
# Alpaca order placement
# ---------------------------------------------------------------------------

def get_alpaca_client():
    """Return Alpaca TradingClient configured for paper trading."""
    from alpaca.trading.client import TradingClient
    api_key = os.getenv("ALPACA_API_KEY")
    api_secret = os.getenv("ALPACA_API_SECRET")
    if not api_key or not api_secret:
        raise ValueError("ALPACA_API_KEY and ALPACA_API_SECRET must be set in .env")
    return TradingClient(api_key, api_secret, paper=True)


def get_current_positions(client) -> list[dict]:
    """Return current open positions as list of dicts."""
    try:
        positions = client.get_all_positions()
        return [
            {
                "symbol": p.symbol,
                "qty": float(p.qty),
                "avg_entry": float(p.avg_entry_price),
                "market_value": float(p.market_value),
                "unrealized_pnl": float(p.unrealized_pl),
            }
            for p in positions
        ]
    except Exception as e:
        print(f"[alpaca] Could not fetch positions: {e}")
        return []


def place_order(client, symbol: str, qty: int, side: str) -> dict:
    """Place a market order on Alpaca paper account."""
    from alpaca.trading.requests import MarketOrderRequest
    from alpaca.trading.enums import OrderSide, TimeInForce

    order_side = OrderSide.BUY if side == "buy" else OrderSide.SELL

    order_data = MarketOrderRequest(
        symbol=symbol,
        qty=qty,
        side=order_side,
        time_in_force=TimeInForce.DAY,
    )

    order = client.submit_order(order_data)
    return {
        "order_id": str(order.id),
        "symbol": order.symbol,
        "side": str(order.side),
        "qty": float(order.qty),
        "status": str(order.status),
        "submitted_at": str(order.submitted_at),
    }


def get_latest_price(symbol: str) -> float | None:
    """Get latest price via Alpaca market data."""
    try:
        from alpaca.data.historical import StockHistoricalDataClient
        from alpaca.data.requests import StockLatestTradeRequest

        client = StockHistoricalDataClient(
            os.getenv("ALPACA_API_KEY"),
            os.getenv("ALPACA_API_SECRET"),
        )
        req = StockLatestTradeRequest(symbol_or_symbols=[symbol])
        trades = client.get_stock_latest_trade(req)
        return float(trades[symbol].price)
    except Exception as e:
        print(f"[price] Could not get price for {symbol}: {e}")
        return None


# ---------------------------------------------------------------------------
# Main cycle
# ---------------------------------------------------------------------------

def run_cycle(dry_run: bool = False) -> dict:
    """
    Full trading cycle:
    1. Collect signals
    2. Get current positions
    3. LLM decision
    4. Place order (if not dry_run)
    5. Log trade
    Returns result dict with all details.
    """
    from logger import log_trade, get_today_trades

    print(f"\n{'='*60}")
    print(f"[trader] Cycle start: {datetime.now(timezone.utc).isoformat()}")
    print(f"[trader] Mode: {'DRY RUN' if dry_run else 'LIVE PAPER'}")
    print('='*60)

    # Step 1: Signals
    signals = collect_signals()
    print(f"\n[signals] Macro regime: {signals['macro']['regime']}")
    print(f"[signals] Rate direction: {signals['macro']['rate_direction']}")
    print(f"[signals] Sector bias: {signals['macro']['sector_bias']}")
    print(f"[signals] Fear & Greed: {signals['sentiment']['fear_greed_score']} ({signals['sentiment']['fear_greed_label']})")

    # Step 2: Positions
    current_positions = []
    alpaca = None
    if not dry_run:
        try:
            alpaca = get_alpaca_client()
            current_positions = get_current_positions(alpaca)
            print(f"[alpaca] Open positions: {len(current_positions)}")
        except Exception as e:
            print(f"[alpaca] Connection failed: {e}")
            print("[alpaca] Falling back to dry-run mode")
            dry_run = True

    # Step 3: LLM decision
    print("\n[llm] Requesting trading decision from Claude...")
    decision = llm_decide(signals, current_positions)
    print(f"\n[llm] Decision: {decision.get('action', '?').upper()} {decision.get('symbol', '')}")
    print(f"[llm] Confidence: {decision.get('confidence', 0):.2f}")
    print(f"[llm] Reasoning: {decision.get('reasoning', '')}")

    result = {
        "signals": signals,
        "decision": decision,
        "order": None,
        "log_id": None,
        "dry_run": dry_run,
    }

    # Step 4: Place order
    action = decision.get("action", "hold")
    symbol = decision.get("symbol")
    qty = decision.get("qty")

    if action in ("buy", "sell") and symbol and qty:
        if symbol not in TRADEABLE_ETFS:
            print(f"[trader] {symbol} not in approved ETF list — holding")
        elif decision.get("confidence", 0) < 0.5:
            print(f"[trader] Confidence too low ({decision.get('confidence')}) — holding")
        elif dry_run:
            price = get_latest_price(symbol) if os.getenv("ALPACA_API_KEY") else None
            print(f"[trader] DRY RUN — would {action} {qty}x {symbol} @ ~${price}")
            result["order"] = {"dry_run": True, "symbol": symbol, "side": action, "qty": qty, "price": price}
        else:
            try:
                print(f"[alpaca] Placing {action} order: {qty}x {symbol}...")
                order = place_order(alpaca, symbol, qty, action)
                result["order"] = order
                print(f"[alpaca] Order placed: {order}")
            except Exception as e:
                print(f"[alpaca] Order failed: {e}")
                result["order"] = {"error": str(e)}
    else:
        print(f"[trader] Action: HOLD — no order placed")

    # Step 5: Log trade
    price = result["order"].get("price") if result["order"] else None
    log_id = log_trade(
        symbol=symbol or "HOLD",
        side=action,
        qty=qty or 0,
        price=price,
        signal=signals,
        reasoning=decision.get("reasoning", ""),
        order_id=result["order"].get("order_id") if result["order"] else None,
    )
    result["log_id"] = log_id
    print(f"\n[logger] Trade logged (id={log_id})")

    # Step 6: Write static status snapshot for offline dashboard
    dump_status_json(signals, decision, result.get("order"))

    return result


def dump_status_json(signals: dict, decision: dict, order: dict | None = None):
    """Write status/last_status.json so the dashboard has data even when the API server is offline."""
    from logger import get_today_trades, get_all_trades
    try:
        today = get_today_trades()
        trades = get_all_trades(limit=20)
        today_pnl = sum(t.get("pnl") or 0 for t in today)
        summary = {"total_trades": len(trades), "today_trades": len(today), "today_pnl": today_pnl}

        payload = {
            "portfolio": {
                "equity": 500.0,
                "cash": 500.0,
                "unrealized_pnl": 0.0,
                "note": "Static snapshot — connect Alpaca for live data",
            },
            "positions": [],
            "signals": {
                "macro": signals.get("macro", {}),
                "sentiment": signals.get("sentiment", {}),
            },
            "today_trades": len(today),
            "today_pnl": today_pnl,
            "summary": summary,
            "last_decision": decision,
            "last_order": order,
            "snapshot_time": datetime.now(timezone.utc).isoformat(),
            "trades": trades,
        }

        out = Path(__file__).parent / "status" / "last_status.json"
        out.write_text(json.dumps(payload, indent=2, default=str))
        print(f"[snapshot] Written → {out}")
    except Exception as e:
        print(f"[snapshot] Failed to write status snapshot: {e}")


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="PHANTOM Paper Trader — LLM macro sector rotation")
    parser.add_argument("--dry-run", action="store_true", help="Pull signals + LLM decision, no order placement")
    parser.add_argument("--loop", type=int, default=0, help="Run every N seconds (0 = single cycle)")
    args = parser.parse_args()

    if args.loop > 0:
        print(f"[trader] Running in loop mode every {args.loop}s. Ctrl+C to stop.")
        while True:
            try:
                run_cycle(dry_run=args.dry_run)
            except Exception as e:
                print(f"[trader] Cycle error: {e}")
            print(f"\n[trader] Sleeping {args.loop}s...")
            time.sleep(args.loop)
    else:
        result = run_cycle(dry_run=args.dry_run)
        print(f"\n[trader] Cycle complete. Log ID: {result['log_id']}")
        return result


if __name__ == "__main__":
    main()

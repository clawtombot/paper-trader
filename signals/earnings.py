"""
signals/earnings.py — Earnings calendar + EPS surprise detection
Source: Finnhub free tier (60 calls/min)
Returns upcoming earnings events and historical EPS surprise data.
"""

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone


@dataclass
class EarningsEvent:
    symbol: str
    date: str
    hour: str          # "bmo" (before market open) | "amc" (after close) | "dmh"
    eps_estimate: float | None
    eps_actual: float | None
    eps_surprise_pct: float | None   # (actual - estimate) / abs(estimate) * 100
    revenue_estimate: float | None
    revenue_actual: float | None
    days_until: int


def get_earnings_calendar(
    finnhub_key: str | None = None,
    days_ahead: int = 7,
    days_back: int = 2,
) -> list[EarningsEvent]:
    """
    Fetch upcoming and recent earnings from Finnhub.
    Returns sorted list of EarningsEvent, nearest first.
    """
    key = finnhub_key or os.getenv("FINNHUB_API_KEY", "")
    if not key:
        return _mock_earnings()

    try:
        import finnhub
        client = finnhub.Client(api_key=key)

        from_date = (datetime.now() - timedelta(days=days_back)).strftime("%Y-%m-%d")
        to_date = (datetime.now() + timedelta(days=days_ahead)).strftime("%Y-%m-%d")

        data = client.earnings_calendar(_from=from_date, to=to_date, symbol="")
        earnings_list = data.get("earningsCalendar", [])

        today = datetime.now().date()
        events = []

        for e in earnings_list:
            symbol = e.get("symbol", "")
            date_str = e.get("date", "")
            if not symbol or not date_str:
                continue

            try:
                event_date = datetime.strptime(date_str, "%Y-%m-%d").date()
            except ValueError:
                continue

            days_until = (event_date - today).days

            eps_est = e.get("epsEstimate")
            eps_act = e.get("epsActual")
            surprise_pct = None
            if eps_est is not None and eps_act is not None and eps_est != 0:
                surprise_pct = round((eps_act - eps_est) / abs(eps_est) * 100, 2)

            events.append(EarningsEvent(
                symbol=symbol,
                date=date_str,
                hour=e.get("hour", ""),
                eps_estimate=eps_est,
                eps_actual=eps_act,
                eps_surprise_pct=surprise_pct,
                revenue_estimate=e.get("revenueEstimate"),
                revenue_actual=e.get("revenueActual"),
                days_until=days_until,
            ))

        return sorted(events, key=lambda x: x.days_until)

    except Exception as e:
        print(f"[earnings] Finnhub error: {e} — using mock data")
        return _mock_earnings()


def get_big_movers(events: list[EarningsEvent], surprise_threshold: float = 5.0) -> list[EarningsEvent]:
    """Filter for events with large EPS surprises (potential gap plays)."""
    return [
        e for e in events
        if e.eps_surprise_pct is not None and abs(e.eps_surprise_pct) >= surprise_threshold
    ]


def _mock_earnings() -> list[EarningsEvent]:
    """Mock data for when Finnhub key is unavailable."""
    today = datetime.now().date()
    return [
        EarningsEvent(
            symbol="AAPL", date=(today + timedelta(days=3)).isoformat(),
            hour="amc", eps_estimate=1.60, eps_actual=None,
            eps_surprise_pct=None, revenue_estimate=95e9, revenue_actual=None,
            days_until=3,
        ),
        EarningsEvent(
            symbol="NVDA", date=(today + timedelta(days=5)).isoformat(),
            hour="amc", eps_estimate=0.85, eps_actual=None,
            eps_surprise_pct=None, revenue_estimate=24e9, revenue_actual=None,
            days_until=5,
        ),
        EarningsEvent(
            symbol="JPM", date=(today - timedelta(days=1)).isoformat(),
            hour="bmo", eps_estimate=4.10, eps_actual=4.44,
            eps_surprise_pct=8.3, revenue_estimate=41e9, revenue_actual=43.1e9,
            days_until=-1,
        ),
    ]


if __name__ == "__main__":
    events = get_earnings_calendar()
    print(f"Found {len(events)} earnings events")
    for e in events[:10]:
        surprise = f"surprise={e.eps_surprise_pct:.1f}%" if e.eps_surprise_pct else "pending"
        print(f"  {e.symbol:6} {e.date} {e.hour:3} {surprise} ({e.days_until}d)")

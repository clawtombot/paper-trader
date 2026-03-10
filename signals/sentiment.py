"""
signals/sentiment.py — Market sentiment signals
Sources:
  - Alternative.me Fear & Greed Index (free, no key)
  - Tradestie WSB sentiment (free, no key)
  - ApeWisdom trending (free, no key)
"""

import json
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class SentimentSignal:
    fear_greed_score: int | None        # 0 (extreme fear) to 100 (extreme greed)
    fear_greed_label: str               # "Extreme Fear" | "Fear" | "Neutral" | "Greed" | "Extreme Greed"
    wsb_top_bullish: list[str]          # top WSB bullish tickers
    wsb_top_bearish: list[str]          # top WSB bearish tickers
    wsb_trending: list[str]             # trending on ApeWisdom
    market_bias: str                    # "risk_on" | "risk_off" | "neutral"
    timestamp: str = ""

    def __post_init__(self):
        if not self.timestamp:
            self.timestamp = datetime.now(timezone.utc).isoformat()


def _fetch(url: str, timeout: int = 8) -> dict | list | None:
    """Simple JSON fetch with timeout."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception as e:
        print(f"[sentiment] fetch failed {url}: {e}")
        return None


def get_fear_greed() -> tuple[int | None, str]:
    """Fetch Alternative.me Fear & Greed Index. Returns (score, label)."""
    data = _fetch("https://api.alternative.me/fng/?limit=1")
    if data and "data" in data and data["data"]:
        entry = data["data"][0]
        score = int(entry.get("value", 50))
        label = entry.get("value_classification", "Neutral")
        return score, label
    return None, "Unknown"


def get_wsb_sentiment() -> dict:
    """
    Fetch WSB bullish/bearish sentiment from ApeWisdom (Tradestie fallback).
    Returns {"bullish": [...symbols], "bearish": [...symbols]}
    """
    result = {"bullish": [], "bearish": []}

    # Try ApeWisdom first (more reliable, no auth required)
    data = _fetch("https://apewisdom.io/api/v1.0/filter/wallstreetbets/page/1")
    if data and "results" in data:
        for item in data["results"][:20]:
            symbol = item.get("ticker", "")
            upvotes = item.get("upvotes", 0)
            mentions = item.get("mentions", 0)
            rank = item.get("rank", 99)
            if not symbol:
                continue
            # Heuristic: top 10 ranked + high upvotes = bullish signal
            if rank <= 10 and upvotes > 50:
                result["bullish"].append(symbol)
            elif rank > 10 and mentions < 5:
                result["bearish"].append(symbol)
        return result

    # Fallback: Tradestie
    data = _fetch("https://tradestie.com/api/v1/apps/reddit")
    if not data or not isinstance(data, list):
        return result

    for item in sorted(data, key=lambda x: x.get("no_of_comments", 0), reverse=True)[:20]:
        symbol = item.get("ticker", "")
        sentiment = item.get("sentiment", "").lower()
        if not symbol:
            continue
        if sentiment == "bullish":
            result["bullish"].append(symbol)
        elif sentiment == "bearish":
            result["bearish"].append(symbol)

    return result


def get_apewisdom_trending() -> list[str]:
    """Fetch ApeWisdom trending tickers (WSB mention velocity)."""
    data = _fetch("https://apewisdom.io/api/v1.0/filter/all-stocks/page/1")
    if not data or "results" not in data:
        return []

    return [
        item["ticker"]
        for item in data["results"][:10]
        if item.get("ticker")
    ]


def get_sentiment_signal() -> SentimentSignal:
    """Composite sentiment signal from all free sources."""
    fg_score, fg_label = get_fear_greed()
    wsb = get_wsb_sentiment()
    trending = get_apewisdom_trending()

    # Market bias from Fear & Greed
    if fg_score is not None:
        if fg_score >= 60:
            market_bias = "risk_on"
        elif fg_score <= 35:
            market_bias = "risk_off"
        else:
            market_bias = "neutral"
    else:
        market_bias = "neutral"

    return SentimentSignal(
        fear_greed_score=fg_score,
        fear_greed_label=fg_label,
        wsb_top_bullish=wsb["bullish"][:5],
        wsb_top_bearish=wsb["bearish"][:5],
        wsb_trending=trending[:5],
        market_bias=market_bias,
    )


if __name__ == "__main__":
    sig = get_sentiment_signal()
    print(f"Fear & Greed: {sig.fear_greed_score} — {sig.fear_greed_label}")
    print(f"Market bias: {sig.market_bias}")
    print(f"WSB bullish: {sig.wsb_top_bullish}")
    print(f"WSB bearish: {sig.wsb_top_bearish}")
    print(f"ApeWisdom trending: {sig.wsb_trending}")

"""
signals/macro.py — Macro regime signals
Sources: FRED API, Fed RSS, BLS (via FRED proxy), WhiteHouse RSS
Returns a MacroSignal dataclass with regime + rate direction + trigger events
"""

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import feedparser


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

@dataclass
class MacroSignal:
    regime: str                          # "growth" | "contraction" | "uncertain"
    rate_direction: str                  # "hawkish" | "dovish" | "neutral"
    fed_tone: str                        # raw Fed tone summary
    cpi_latest: float | None             # latest CPI YoY %
    unemployment: float | None           # latest unemployment rate %
    trigger_events: list[str] = field(default_factory=list)   # recent high-impact events
    sector_bias: str = "neutral"         # XLK | XLF | XLE | XLU | XLV | neutral
    confidence: float = 0.5             # 0.0–1.0
    timestamp: str = ""

    def __post_init__(self):
        if not self.timestamp:
            self.timestamp = datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# FRED — CPI + Unemployment
# ---------------------------------------------------------------------------

def get_fred_signals(fred_api_key: str | None = None) -> dict:
    """Fetch latest CPI and unemployment from FRED."""
    key = fred_api_key or os.getenv("FRED_API_KEY", "")
    result = {"cpi_yoy": None, "unemployment": None, "error": None}

    if not key:
        result["error"] = "FRED_API_KEY not set"
        return result

    try:
        from fredapi import Fred
        fred = Fred(api_key=key)

        # CPI YoY — CPIAUCSL is monthly, get last 13 months for YoY
        cpi = fred.get_series("CPIAUCSL", observation_start=(
            datetime.now() - timedelta(days=400)
        ).strftime("%Y-%m-%d"))
        if len(cpi) >= 13:
            cpi_yoy = ((cpi.iloc[-1] / cpi.iloc[-13]) - 1) * 100
            result["cpi_yoy"] = round(cpi_yoy, 2)

        # Unemployment rate — UNRATE
        unemp = fred.get_series("UNRATE", observation_start=(
            datetime.now() - timedelta(days=60)
        ).strftime("%Y-%m-%d"))
        if len(unemp) > 0:
            result["unemployment"] = round(float(unemp.iloc[-1]), 1)

    except Exception as e:
        result["error"] = str(e)

    return result


# ---------------------------------------------------------------------------
# Fed RSS — parse FOMC statements for hawk/dove tone
# ---------------------------------------------------------------------------

HAWKISH_TERMS = [
    "inflation remains elevated", "committed to returning to 2%", "restrictive",
    "upside risks to inflation", "rate increase", "tightening", "reduce the balance sheet",
    "persistent", "above target", "further increases"
]
DOVISH_TERMS = [
    "inflation has eased", "risks are balanced", "labor market has cooled",
    "rate cut", "accommodative", "easing", "below target", "supports growth",
    "downside risks", "slowing", "soften"
]


def parse_fed_rss() -> dict:
    """Parse Fed RSS feed for FOMC decisions and tone signals."""
    result = {"tone": "neutral", "latest_title": None, "latest_date": None, "events": []}

    try:
        feed = feedparser.parse("https://www.federalreserve.gov/feeds/press_all.xml")
        hawk_score = 0
        dove_score = 0

        for entry in feed.entries[:10]:
            title = entry.get("title", "").lower()
            summary = entry.get("summary", "").lower()
            full_text = title + " " + summary

            if not result["latest_title"]:
                result["latest_title"] = entry.get("title")
                result["latest_date"] = entry.get("published")

            # Score tone from content
            for term in HAWKISH_TERMS:
                if term in full_text:
                    hawk_score += 1

            for term in DOVISH_TERMS:
                if term in full_text:
                    dove_score += 1

            # Capture rate-decision events
            if any(w in title for w in ["federal funds", "fomc", "discount rate", "monetary policy"]):
                result["events"].append(entry.get("title", ""))

        if hawk_score > dove_score:
            result["tone"] = "hawkish"
        elif dove_score > hawk_score:
            result["tone"] = "dovish"
        else:
            result["tone"] = "neutral"

        result["hawk_score"] = hawk_score
        result["dove_score"] = dove_score

    except Exception as e:
        result["error"] = str(e)

    return result


# ---------------------------------------------------------------------------
# WhiteHouse RSS — executive orders, tariffs, sanctions
# ---------------------------------------------------------------------------

MARKET_TRIGGER_WORDS = [
    "tariff", "sanction", "china", "trade", "ban", "executive order",
    "energy", "oil", "tech", "semiconductor", "defense", "infrastructure",
    "tax", "stimulus", "budget"
]

SECTOR_MAP = {
    "energy": "XLE", "oil": "XLE", "gas": "XLE",
    "tech": "XLK", "semiconductor": "XLK", "ai": "XLK",
    "defense": "XLI", "infrastructure": "XLI",
    "bank": "XLF", "financial": "XLF", "interest rate": "XLF",
    "health": "XLV", "pharma": "XLV", "drug": "XLV",
    "utility": "XLU", "grid": "XLU", "power": "XLU",
}


def parse_whitehouse_rss() -> dict:
    """Parse WhiteHouse.gov RSS for market-relevant executive actions."""
    result = {"events": [], "sector_signals": {}, "error": None}

    try:
        feed = feedparser.parse("https://www.whitehouse.gov/feed/")
        cutoff = datetime.now(timezone.utc) - timedelta(days=7)

        for entry in feed.entries[:20]:
            title = entry.get("title", "")
            published = entry.get("published", "")
            text_lower = title.lower()

            # Filter for market-relevant content
            if not any(w in text_lower for w in MARKET_TRIGGER_WORDS):
                continue

            event = {
                "title": title,
                "published": published,
                "link": entry.get("link", ""),
                "sector_hit": None,
            }

            # Map to sector
            for keyword, etf in SECTOR_MAP.items():
                if keyword in text_lower:
                    event["sector_hit"] = etf
                    result["sector_signals"][etf] = result["sector_signals"].get(etf, 0) + 1
                    break

            result["events"].append(event)

    except Exception as e:
        result["error"] = str(e)

    return result


# ---------------------------------------------------------------------------
# Composite signal builder
# ---------------------------------------------------------------------------

SECTOR_ROTATION = {
    # (regime, rate_direction) → recommended sector ETF
    ("growth",      "hawkish"):  "XLF",   # rising rates → financials
    ("growth",      "dovish"):   "XLK",   # easy money → tech
    ("growth",      "neutral"):  "XLK",   # growth default → tech
    ("contraction", "hawkish"):  "XLU",   # defensive + rate play
    ("contraction", "dovish"):   "XLV",   # healthcare defensive
    ("contraction", "neutral"):  "XLU",   # pure defensive
    ("uncertain",   "hawkish"):  "XLE",   # inflation hedge
    ("uncertain",   "dovish"):   "XLK",   # risk-on
    ("uncertain",   "neutral"):  "XLF",   # neutral
}


def get_macro_signal(fred_api_key: str | None = None) -> MacroSignal:
    """
    Pull all macro sources and return a composite MacroSignal.
    Safe to call even when APIs are unavailable — returns uncertain/neutral fallback.
    """
    fred = get_fred_signals(fred_api_key)
    fed = parse_fed_rss()
    wh = parse_whitehouse_rss()

    # Regime classification from FRED data
    cpi = fred.get("cpi_yoy")
    unemp = fred.get("unemployment")

    if cpi is not None and unemp is not None:
        if cpi < 3.0 and unemp < 4.5:
            regime = "growth"
        elif cpi > 4.0 or unemp > 5.5:
            regime = "contraction"
        else:
            regime = "uncertain"
    else:
        regime = "uncertain"

    rate_direction = fed.get("tone", "neutral")

    # Collect trigger events
    triggers = [e.get("title", "") for e in wh.get("events", [])[:5]]
    if fed.get("events"):
        triggers = fed["events"][:2] + triggers

    # Sector bias from rotation table + whitehouse sector hits
    base_sector = SECTOR_ROTATION.get((regime, rate_direction), "XLF")
    wh_signals = wh.get("sector_signals", {})
    if wh_signals:
        top_wh_sector = max(wh_signals, key=wh_signals.get)
        sector_bias = top_wh_sector  # whitehouse signal overrides rotation table
    else:
        sector_bias = base_sector

    # Confidence: higher if more data sources available
    data_sources = sum([
        cpi is not None,
        unemp is not None,
        fed.get("tone") != "neutral",
        bool(wh_signals),
    ])
    confidence = min(0.4 + (data_sources * 0.15), 0.95)

    return MacroSignal(
        regime=regime,
        rate_direction=rate_direction,
        fed_tone=f"{rate_direction} (hawk:{fed.get('hawk_score',0)} dove:{fed.get('dove_score',0)})",
        cpi_latest=cpi,
        unemployment=unemp,
        trigger_events=triggers,
        sector_bias=sector_bias,
        confidence=confidence,
    )


if __name__ == "__main__":
    import json
    sig = get_macro_signal()
    print(json.dumps(sig.__dict__, indent=2))

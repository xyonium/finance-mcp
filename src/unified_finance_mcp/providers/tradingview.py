"""TradingView TA ratings (sync lib -> anyio.to_thread).

2026-12-02: the `tradingview_screener` package this module used for
`screener()` was deleted from PyPI (its GitHub repo disappeared the same day),
so the screener path is gone and `run_screener` now routes to Yahoo's
Equity Screener (FMP remains an explicit paid legacy path). Only the
TA ratings path (tradingview_ta) remains here; the filter vocabulary below is
kept because `tools/screener.py` still validates user-supplied field names
against it.
"""
from __future__ import annotations

import anyio
from tradingview_ta import Interval, TA_Handler

from ..errors import ProviderError
from ..symbols import ParsedSymbol
from .base import Provider

_INTERVAL = {"1m": Interval.INTERVAL_1_MINUTE, "5m": Interval.INTERVAL_5_MINUTES,
             "15m": Interval.INTERVAL_15_MINUTES, "1h": Interval.INTERVAL_1_HOUR,
             "4h": Interval.INTERVAL_4_HOURS, "1d": Interval.INTERVAL_1_DAY,
             "1wk": Interval.INTERVAL_1_WEEK, "1mo": Interval.INTERVAL_1_MONTH}

# Public filter vocabulary for run_screener. The values are the canonical
# TradingView column names; only the keys are used now (FMP maps its own
# subset and raises NotFound for the rest — see providers/fmp.py::screener).
FILTER_COLUMNS = {"price": "close", "market_cap": "market_cap_basic",
                  "pe_ratio": "price_earnings_ttm", "change_percent": "change",
                  "volume": "volume", "dividend_yield": "dividend_yield_current",
                  "rsi": "RSI"}
SORT_COLUMNS = {**FILTER_COLUMNS, "name": "name"}

# tradingview exchange -> tradingview_ta screener slug. Slugs mirror the scanner
# country names; "egypt" (not "cfd") serves EGX, "america" (not "nasdaq") serves
# NASDAQ/NYSE/AMEX. Verified live against scanner.tradingview.com (see Task 5
# report).
EXCHANGE_TO_TV_SCREENER = {
    "NASDAQ": "america", "NYSE": "america", "AMEX": "america", "HKEX": "hongkong",
    "SSE": "china", "SZSE": "china", "EGX": "egypt", "TSE": "japan", "LSE": "uk",
    "TSX": "canada", "ASX": "australia", "XETR": "germany", "EURONEXT": "france",
    "KRX": "korea", "TWSE": "taiwan", "TPEX": "taiwan", "NSE": "india",
    "SGX": "singapore", "MYX": "malaysia", "BIST": "turkey",
}


def _get_analysis(exchange: str, symbol: str, interval: str):
    h = TA_Handler(symbol=symbol, exchange=exchange,
                   screener=EXCHANGE_TO_TV_SCREENER.get(exchange, exchange.lower()),
                   interval=_INTERVAL.get(interval, Interval.INTERVAL_1_DAY))
    return h.get_analysis()


class TradingViewProvider(Provider):
    name = "tradingview"
    markets = None  # global; TA works for any market code

    def covers(self, market: str) -> bool:
        return True

    async def technicals(self, parsed: ParsedSymbol, interval: str = "1d") -> dict:
        exchange, symbol = parsed.tv()
        if exchange == "HKEX":
            # Task 3 gap: tv() keeps futu's 5-digit HK local (00700); TradingView
            # expects the unpadded code (700). Normalize here, not in symbols.py.
            symbol = symbol.lstrip("0") or symbol
        try:
            a = await anyio.to_thread.run_sync(_get_analysis, exchange, symbol, interval)
        except Exception as e:
            raise ProviderError(f"tradingview TA: {e}") from e
        return {"symbol": symbol, "exchange": exchange, "interval": interval,
                "summary": a.summary, "oscillators": a.oscillators,
                "moving_averages": a.moving_averages,
                "indicators": {k: v for k, v in a.indicators.items() if v is not None},
                "source": self.name}

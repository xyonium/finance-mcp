"""TradingView provider tests: TA ratings only (libs mocked; no network).

2026-12-02: the screener half was removed with the tradingview_screener
package; run_screener now routes to FMP (see tests/test_tools_screener.py).
"""
from unittest.mock import MagicMock

import pytest

from unified_finance_mcp.config import get_settings
from unified_finance_mcp.errors import ProviderError
from unified_finance_mcp.providers.tradingview import TradingViewProvider
from unified_finance_mcp.symbols import parse_symbol


def make_provider():
    return TradingViewProvider(get_settings())


def analysis_stub(**indicators):
    a = MagicMock()
    a.summary = {}
    a.oscillators = {}
    a.moving_averages = {}
    a.indicators = indicators
    return a


async def test_technicals_summary(monkeypatch):
    analysis = MagicMock()
    analysis.summary = {"RECOMMENDATION": "BUY", "BUY": 12, "SELL": 3, "NEUTRAL": 11}
    analysis.oscillators = {"RECOMMENDATION": "NEUTRAL"}
    analysis.moving_averages = {"RECOMMENDATION": "BUY"}
    analysis.indicators = {"RSI": 55.0, "close": 100.0, "open": None}
    monkeypatch.setattr(
        "unified_finance_mcp.providers.tradingview._get_analysis",
        lambda exch, sym, interval: analysis)
    p = make_provider()
    out = await p.technicals(parse_symbol("EGX:COMI"))
    assert out["summary"]["RECOMMENDATION"] == "BUY" and out["exchange"] == "EGX"
    assert out["oscillators"]["RECOMMENDATION"] == "NEUTRAL"
    assert out["moving_averages"]["RECOMMENDATION"] == "BUY"
    assert out["source"] == "tradingview"
    assert out["interval"] == "1d"
    assert out["indicators"] == {"RSI": 55.0, "close": 100.0}  # None values dropped
    assert out["symbol"] == "COMI"


async def test_technicals_hk_strips_zero_padding(monkeypatch):
    # HK.00700 -> tv() gives HKEX:00700; TradingView expects 700 (Task 3 known gap).
    captured = {}

    def fake(exch, sym, interval):
        captured.update(exch=exch, sym=sym, interval=interval)
        return analysis_stub()

    monkeypatch.setattr("unified_finance_mcp.providers.tradingview._get_analysis", fake)
    p = make_provider()
    await p.technicals(parse_symbol("HK.00700"))
    assert captured == {"exch": "HKEX", "sym": "700", "interval": "1d"}


async def test_technicals_non_hk_local_passthrough(monkeypatch):
    captured = {}

    def fake(exch, sym, interval):
        captured.update(exch=exch, sym=sym)
        return analysis_stub()

    monkeypatch.setattr("unified_finance_mcp.providers.tradingview._get_analysis", fake)
    p = make_provider()
    await p.technicals(parse_symbol("AAPL"))
    assert captured == {"exch": "NASDAQ", "sym": "AAPL"}


async def test_technicals_custom_interval(monkeypatch):
    captured = {}

    def fake(exch, sym, interval):
        captured.update(interval=interval)
        return analysis_stub()

    monkeypatch.setattr("unified_finance_mcp.providers.tradingview._get_analysis", fake)
    p = make_provider()
    await p.technicals(parse_symbol("AAPL"), interval="4h")
    assert captured["interval"] == "4h"


async def test_technicals_error_wraps_as_provider_error(monkeypatch):
    def boom(exch, sym, interval):
        raise RuntimeError("boom")

    monkeypatch.setattr("unified_finance_mcp.providers.tradingview._get_analysis", boom)
    p = make_provider()
    with pytest.raises(ProviderError):
        await p.technicals(parse_symbol("AAPL"))

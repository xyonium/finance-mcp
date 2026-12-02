"""run_screener: filter validation, fmp-only routing, sanitized output.

2026-12-02: the TradingView screener backend was removed after its PyPI package
(tradingview_screener) was deleted upstream, so CHAIN is now ["fmp"] and every
test here stubs the fmp provider only.
"""
import json
from unittest.mock import AsyncMock

import pytest

from unified_finance_mcp.config import get_settings
from unified_finance_mcp.errors import ProviderError
from unified_finance_mcp.providers import build_providers
from unified_finance_mcp.providers.tradingview import FILTER_COLUMNS
from unified_finance_mcp.tools import screener as screener_mod


def _capture(results):
    class FakeMCP:
        def tool(self):
            def deco(fn):
                results[fn.__name__] = fn
                return fn
            return deco
    return FakeMCP()


def _set_available(providers, names, value=True):
    """Force env-dependent availability at provider-instance level."""
    for name in names:
        providers[name].available = lambda v=value: v


async def test_screener_calls_fmp_with_all_kwargs():
    providers = build_providers(get_settings())
    rows = [{"symbol": "AAPL", "marketCap": 2.9e12}]
    providers["fmp"].screener = AsyncMock(return_value=rows)
    _set_available(providers, ("fmp",))
    results = {}
    screener_mod.register(_capture(results), providers, get_settings())
    out = await results["run_screener"](market="US", filters={"price": {"min": 10}},
                                        sort="market_cap", order="desc", limit=5)
    assert out == {"data": rows}
    assert providers["fmp"].screener.await_args.kwargs == {
        "market": "US", "filters": {"price": {"min": 10}},
        "sort": "market_cap", "order": "desc", "limit": 5}


async def test_screener_fmp_error_surfaces_without_raising():
    providers = build_providers(get_settings())
    providers["fmp"].screener = AsyncMock(side_effect=ProviderError("fmp: US-only"))
    _set_available(providers, ("fmp",))
    results = {}
    screener_mod.register(_capture(results), providers, get_settings())
    out = await results["run_screener"](market="EG")
    assert "error" in out and "data" not in out


async def test_screener_rejects_unknown_filter_field():
    providers = build_providers(get_settings())
    providers["fmp"].screener = AsyncMock(
        side_effect=AssertionError("must not be called"))
    results = {}
    screener_mod.register(_capture(results), providers, get_settings())
    out = await results["run_screener"](market="US", filters={"nope": {"min": 1}})
    assert "error" in out and "FILTER" in out["hint"].upper()
    for field in FILTER_COLUMNS:
        assert field in out["hint"]


async def test_screener_rejects_invalid_order():
    providers = build_providers(get_settings())
    results = {}
    screener_mod.register(_capture(results), providers, get_settings())
    out = await results["run_screener"](order="sideways")
    assert "error" in out and "order" in out["hint"]


async def test_screener_sanitizes_output(monkeypatch):
    np = pytest.importorskip("numpy")
    providers = build_providers(get_settings())
    rows = [{"name": "Apple", "close": np.float64(189.5),
             "volume": np.int64(50_000_000), "bad": np.float64(np.nan)}]
    providers["fmp"].screener = AsyncMock(return_value=rows)
    _set_available(providers, ("fmp",))
    results = {}
    screener_mod.register(_capture(results), providers, get_settings())
    out = await results["run_screener"](market="US")
    json.dumps(out)  # must not raise
    assert out["data"][0]["close"] == 189.5
    assert out["data"][0]["volume"] == 50_000_000
    assert out["data"][0]["bad"] is None

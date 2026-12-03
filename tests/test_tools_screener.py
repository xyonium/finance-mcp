"""run_screener: validation, Yahoo-first routing, sanitized output.

2026-12-02: TradingView screener and FMP's paid company-screener were replaced
by the keyless Yahoo Equity Screener, so CHAIN is ["yahoo"] and `source="fmp"`
survives only as an explicit legacy path.
"""
import inspect
import json
from unittest.mock import AsyncMock

import pytest

from unified_finance_mcp.config import get_settings
from unified_finance_mcp.errors import NotFound, UpstreamDrift
from unified_finance_mcp.providers import build_providers
from unified_finance_mcp.providers.yahoo import SCREENER_FILTERS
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


def _register(providers):
    results = {}
    screener_mod.register(_capture(results), providers, get_settings())
    return results["run_screener"]


async def test_screener_auto_calls_yahoo_with_all_kwargs_and_skips_fmp():
    providers = build_providers(get_settings())
    rows = [{"symbol": "AAPL", "market_cap": 2.9e12}]
    providers["yahoo"].screener = AsyncMock(return_value=rows)
    providers["fmp"].screener = AsyncMock(
        side_effect=AssertionError("fmp must not be in the auto chain"))
    _set_available(providers, ("fmp",))
    out = await _register(providers)(market="US", filters={"price": {"min": 10}},
                                     sort="market_cap", order="desc", limit=5)
    assert out == {"data": rows}
    assert providers["yahoo"].screener.await_args.kwargs == {
        "market": "US", "filters": {"price": {"min": 10}},
        "sort": "market_cap", "order": "desc", "limit": 5}
    providers["fmp"].screener.assert_not_called()


async def test_screener_explicit_fmp_legacy_path_still_works():
    providers = build_providers(get_settings())
    rows = [{"symbol": "MSFT"}]
    providers["fmp"].screener = AsyncMock(return_value=rows)
    providers["yahoo"].screener = AsyncMock(
        side_effect=AssertionError("yahoo must not be called for source=fmp"))
    _set_available(providers, ("fmp",))
    out = await _register(providers)(source="fmp", filters={"price": {"min": 5}},
                                     sort="price", order="asc", limit=3)
    assert out == {"data": rows}
    assert providers["fmp"].screener.await_args.kwargs == {
        "market": "US", "filters": {"price": {"min": 5}},
        "sort": "price", "order": "asc", "limit": 3}
    providers["yahoo"].screener.assert_not_called()


@pytest.mark.parametrize("bad", [[], "", 0])
async def test_screener_rejects_falsy_non_dict_filters(bad):
    providers = build_providers(get_settings())
    providers["yahoo"].screener = AsyncMock(
        side_effect=AssertionError("must not be called"))
    out = await _register(providers)(filters=bad)
    assert "error" in out and "dict" in out["error"]


async def test_screener_non_list_provider_result_is_tool_error():
    providers = build_providers(get_settings())
    providers["yahoo"].screener = AsyncMock(return_value=None)
    out = await _register(providers)()
    assert "error" in out and "NoneType" in out["error"]


async def test_screener_rejects_unknown_source():
    providers = build_providers(get_settings())
    providers["yahoo"].screener = AsyncMock(
        side_effect=AssertionError("must not be called"))
    out = await _register(providers)(source="tradingview")
    assert "error" in out and "unknown source" in out["error"]


@pytest.mark.parametrize("rng", [{}, {"min": None}, {"max": None},
                                {"min": None, "max": None}])
async def test_screener_rejects_empty_range(rng):
    providers = build_providers(get_settings())
    providers["yahoo"].screener = AsyncMock(
        side_effect=AssertionError("must not be called"))
    out = await _register(providers)(filters={"price": rng})
    assert "error" in out and "empty range" in out["error"]


async def test_screener_rejects_non_us_before_routing():
    providers = build_providers(get_settings())
    providers["yahoo"].screener = AsyncMock(
        side_effect=AssertionError("must not be called"))
    providers["fmp"].screener = AsyncMock(
        side_effect=AssertionError("must not be called"))
    _set_available(providers, ("fmp",))
    out = await _register(providers)(market="HK")
    assert "error" in out and out["market"] == "HK"


@pytest.mark.parametrize("limit", [0, -1, 251, True, 1.5, "25"])
async def test_screener_validates_limit_including_yahoo_cap(limit):
    providers = build_providers(get_settings())
    providers["yahoo"].screener = AsyncMock(
        side_effect=AssertionError("must not be called"))
    out = await _register(providers)(limit=limit)
    assert "error" in out and "250" in out["hint"]


@pytest.mark.parametrize("rng", [
    {"min": float("nan")}, {"max": float("inf")}, {"min": float("-inf")},
    {"min": 20, "max": 10}, {"min": True},
])
async def test_screener_rejects_non_finite_or_inverted_bounds(rng):
    providers = build_providers(get_settings())
    providers["yahoo"].screener = AsyncMock(
        side_effect=AssertionError("must not be called"))
    out = await _register(providers)(filters={"price": rng})
    assert "error" in out


async def test_screener_rejects_unknown_filter_field():
    providers = build_providers(get_settings())
    providers["yahoo"].screener = AsyncMock(
        side_effect=AssertionError("must not be called"))
    out = await _register(providers)(filters={"nope": {"min": 1}})
    assert "error" in out and "FILTER" in out["hint"].upper()
    for field in SCREENER_FILTERS:
        assert field in out["hint"]
    assert "rsi" not in out["hint"]


@pytest.mark.parametrize("kwargs", [
    {"filters": {"rsi": {"min": 70}}},
    {"sort": "rsi"},
])
async def test_screener_rejects_rsi_before_routing(kwargs):
    providers = build_providers(get_settings())
    providers["yahoo"].screener = AsyncMock(
        side_effect=AssertionError("must not be called"))
    providers["fmp"].screener = AsyncMock(
        side_effect=AssertionError("must not be called"))
    _set_available(providers, ("fmp",))
    out = await _register(providers)(**kwargs)
    assert "error" in out and "rsi" in out["error"]


async def test_screener_rejects_invalid_order():
    providers = build_providers(get_settings())
    out = await _register(providers)(order="sideways")
    assert "error" in out and "order" in out["hint"]


async def test_screener_yahoo_error_surfaces_without_raising():
    providers = build_providers(get_settings())
    providers["yahoo"].screener = AsyncMock(side_effect=NotFound("no rows"))
    out = await _register(providers)()
    assert "error" in out and "data" not in out


async def test_screener_yahoo_drift_returns_contact_admin():
    providers = build_providers(get_settings())
    providers["yahoo"].screener = AsyncMock(
        side_effect=UpstreamDrift("quotes list missing"))
    out = await _register(providers)()
    assert "error" in out and out.get("action") == "contact_admin"
    assert out.get("drifted_sources") == ["yahoo"]


async def test_screener_public_signature_unchanged():
    providers = build_providers(get_settings())
    fn = _register(providers)
    sig = inspect.signature(fn)
    assert list(sig.parameters) == ["market", "filters", "sort", "order",
                                    "limit", "source"]
    assert sig.parameters["market"].default == "US"
    assert sig.parameters["sort"].default == "market_cap"
    assert sig.parameters["order"].default == "desc"
    assert sig.parameters["limit"].default == 25
    assert sig.parameters["source"].default == "auto"


async def test_screener_sanitizes_output(monkeypatch):
    np = pytest.importorskip("numpy")
    providers = build_providers(get_settings())
    rows = [{"symbol": "AAPL", "price": np.float64(189.5),
             "volume": np.int64(50_000_000), "bad": np.float64(np.nan)}]
    providers["yahoo"].screener = AsyncMock(return_value=rows)
    out = await _register(providers)()
    json.dumps(out)  # must not raise
    assert out["data"][0]["price"] == 189.5
    assert out["data"][0]["volume"] == 50_000_000
    assert out["data"][0]["bad"] is None

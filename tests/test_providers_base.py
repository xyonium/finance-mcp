from unified_finance_mcp.config import get_settings
from unified_finance_mcp.providers import build_providers


def test_registry_keys():
    ps = build_providers(get_settings())
    assert set(ps) == {"yahoo", "tradingview", "fmp", "alphavantage", "marketaux",
                       "futu", "eastmoney", "kimi", "macro", "cex", "fred",
                       "edgar", "treasury", "assetfeed"}


def test_cex_absent_when_disabled(monkeypatch):
    """FINANCE_MCP_CEX=0 must keep cex out of the registry (Task 5 container
    gate reads the same flag; this pins build_providers)."""
    monkeypatch.setenv("FINANCE_MCP_CEX", "0")
    assert "cex" not in build_providers(get_settings())


def test_keyless_available_and_coverage():
    ps = build_providers(get_settings())
    assert ps["yahoo"].available() and ps["tradingview"].available()
    assert ps["yahoo"].covers("EG")           # global fallback
    assert not ps["futu"].covers("EG")        # futu: no Egypt
    assert ps["futu"].covers("HK")
    assert not ps["alphavantage"].covers("EG")


def test_eastmoney_keyless_cn_only():
    """R19: eastmoney is keyless (available() always True) and CN-gated."""
    ps = build_providers(get_settings())
    assert ps["eastmoney"].available()
    assert ps["eastmoney"].covers("CN")
    assert not ps["eastmoney"].covers("US") and not ps["eastmoney"].covers("HK")


def test_macro_keyless_always_available():
    """R18: macro is keyless-first (world_bank/imf), so available() is True
    even with no FRED_API_KEY — fred is merely skipped without a key."""
    ps = build_providers(get_settings())
    assert ps["macro"].available()
    assert ps["macro"].markets is None       # macro series: global, never gated
    assert ps["macro"].covers("US") and ps["macro"].covers("EG")


def test_fmp_unavailable_without_key(monkeypatch):
    monkeypatch.delenv("FMP_API_KEY", raising=False)
    monkeypatch.delenv("FMP_BASE_URL", raising=False)
    ps = build_providers(get_settings())
    assert not ps["fmp"].available()


def test_fmp_available_via_rotator_base_url(monkeypatch):
    monkeypatch.delenv("FMP_API_KEY", raising=False)
    monkeypatch.setenv("FMP_BASE_URL", "http://api-key-rotator:8788/fmp")
    ps = build_providers(get_settings())
    assert ps["fmp"].available()  # rotator injects the key upstream

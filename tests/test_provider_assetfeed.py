"""AssetFeed provider tests. Hermetic: respx mocks every request, values are invented."""
import httpx
import pytest
import respx

from unified_finance_mcp.config import DEFAULT_ASSETFEED_BASE_URL, get_settings
from unified_finance_mcp.errors import AuthError, NotFound, RateLimited, UpstreamDrift
from unified_finance_mcp.providers.assetfeed import AssetFeedProvider
from unified_finance_mcp.symbols import parse_symbol

URL = f"{DEFAULT_ASSETFEED_BASE_URL}/get_chart_data"

# 7 days, Wednesday .. Tuesday (the 19th and 20th are a weekend). A delayed key
# asking on Thursday the 24th gets nothing newer than the day before yesterday.
DAYS = [f"2026-12-{d}" for d in range(16, 23)]


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("ASSETFEED_API_KEY", "test-key")
    monkeypatch.setenv("FINANCE_MCP_MIN_HOST_DELAY", "0")
    monkeypatch.setenv("FINANCE_MCP_MAX_RETRIES", "0")


def _provider():
    return AssetFeedProvider(get_settings())


def _ok(asset_class, identifier, values, days=DAYS):
    return httpx.Response(200, json={"success": True, "data": {
        "asset": {"class": asset_class, "identifier": identifier, "name": "Example"},
        "days": 7,
        "series": [{"date": d, "value": v} for d, v in zip(days, values, strict=True)],
    }, "meta": None})


def _unavailable():
    return httpx.Response(422, json={"success": False, "error": {
        "code": "unavailable", "message": "No asset found"}})


def _serve(mentions, index=None, asset_class="stock", identifier="NVDA", days=DAYS):
    """Answer get_chart_data by its `kind`; returns the respx route."""
    index = index if index is not None else [50] * len(days)

    def handler(request):
        values = mentions if request.url.params["kind"] == "mentions" else index
        return _ok(asset_class, identifier, values, days)

    return respx.get(URL).mock(side_effect=handler)


@respx.mock
async def test_weekday_is_compared_with_weekdays_only():
    route = _serve([100, 120, 110, 10, 12, 130, 230], [40, 41, 42, 43, 44, 45, 61])
    out = await _provider().social(parse_symbol("NVDA"))
    assert out["date"] == "2026-12-22"
    assert out["mentions"] == 230
    assert out["usual_mentions"] == 115  # median of 100, 120, 110, 130
    assert out["times_usual"] == 2.0
    assert out["compared_with"] == "previous weekdays"
    assert out["sentiment_index"] == 61
    assert out["series"][0] == {"date": "2026-12-16", "mentions": 100, "sentiment_index": 40}
    assert out["source"] == "assetfeed"
    sent = [dict(c.request.url.params) for c in route.calls]
    assert sent == [
        {"class": "stock", "identifier": "NVDA", "kind": "mentions", "days": "7"},
        {"class": "stock", "identifier": "NVDA", "kind": "index", "days": "7"},
    ]
    assert route.calls[0].request.headers["X-Api-Token"] == "test-key"


@pytest.mark.parametrize("end", [f"2026-12-{d}" for d in range(16, 23)])
@respx.mock
async def test_weekend_drop_is_not_a_signal_on_any_end_day(end):
    """A flat stock with quiet weekends, window ending on each day of the week."""
    from datetime import date, timedelta

    days = [date.fromisoformat(end) - timedelta(days=n) for n in range(6, -1, -1)]
    values = [20 if d.weekday() >= 5 else 100 for d in days]
    _serve(values, days=[d.isoformat() for d in days])
    out = await _provider().social(parse_symbol("NVDA"))
    if days[-1].weekday() >= 5:
        # only one other weekend day fits in 7 days: say nothing
        assert out["times_usual"] is None and out["usual_mentions"] is None
        assert "too few" in out["note"]
    else:
        assert out["times_usual"] == 1.0


@respx.mock
async def test_crypto_uses_the_coin_symbol_and_all_previous_days():
    route = _serve([10, 20, 30, 40, 50, 60, 70], asset_class="crypto", identifier="bitcoin")
    out = await _provider().social(parse_symbol("BTC-USD"))
    assert out["usual_mentions"] == 35
    assert out["compared_with"] == "previous days"
    assert out["asset"]["class"] == "crypto"
    assert {c.request.url.params["identifier"] for c in route.calls} == {"BTC"}
    assert {c.request.url.params["class"] for c in route.calls} == {"crypto"}


@respx.mock
async def test_null_sentiment_stays_null():
    _serve([5] * 7, [50, 50, 50, None, 50, 50, None])
    out = await _provider().social(parse_symbol("NVDA"))
    assert out["sentiment_index"] is None
    assert "too few posts" in out["sentiment_note"]
    assert [r["sentiment_index"] for r in out["series"]] == [50, 50, 50, None, 50, 50, None]


@respx.mock
async def test_no_ratio_when_usual_is_zero():
    _serve([0, 0, 0, 0, 0, 0, 4])
    out = await _provider().social(parse_symbol("NVDA"))
    assert out["usual_mentions"] == 0 and out["times_usual"] is None


@respx.mock
async def test_ticker_not_listed_as_stock_is_looked_up_as_etf():
    def handler(request):
        if request.url.params["class"] == "stock":
            return _unavailable()
        return _ok("etf", "SPY", [5] * 7)

    respx.get(URL).mock(side_effect=handler)
    out = await _provider().social(parse_symbol("SPY"))
    assert out["asset"] == {"class": "etf", "identifier": "SPY", "name": "Example"}


@respx.mock
async def test_name_match_on_another_ticker_is_not_returned():
    """The API may match a long ticker against a company name."""
    _serve([5] * 7, identifier="OTHER")
    with pytest.raises(NotFound):
        await _provider().social(parse_symbol("NVDA"))


@respx.mock
async def test_unknown_symbol_is_not_found():
    respx.get(URL).mock(return_value=_unavailable())
    with pytest.raises(NotFound):
        await _provider().social(parse_symbol("ZZZZ"))


@respx.mock
async def test_rejected_key_is_auth_error_without_the_key():
    respx.get(URL).mock(return_value=httpx.Response(401, json={"success": False}))
    with pytest.raises(AuthError) as e:
        await _provider().social(parse_symbol("NVDA"))
    assert "test-key" not in str(e.value)


@respx.mock
async def test_missing_series_is_drift():
    respx.get(URL).mock(return_value=httpx.Response(
        200, json={"success": True, "data": {"asset": {"identifier": "NVDA"}}}))
    with pytest.raises(UpstreamDrift):
        await _provider().social(parse_symbol("NVDA"))


@pytest.mark.parametrize(("asked", "sent"), [("30", "30"), ("20", "30"), ("999", "365")])
@respx.mock
async def test_days_can_be_raised(monkeypatch, asked, sent):
    monkeypatch.setenv("ASSETFEED_DAYS", asked)
    route = _serve([5] * 7)
    await _provider().social(parse_symbol("NVDA"))
    assert {c.request.url.params["days"] for c in route.calls} == {sent}


@respx.mock
async def test_window_the_key_does_not_include_is_explained(monkeypatch):
    monkeypatch.setenv("ASSETFEED_DAYS", "30")
    respx.get(URL).mock(return_value=httpx.Response(403, json={
        "success": False, "error": {"code": "tier_restricted", "message": "x"}}))
    with pytest.raises(AuthError, match="does not include 30 days.*ASSETFEED_DAYS"):
        await _provider().social(parse_symbol("NVDA"))


@pytest.mark.parametrize("status", [402, 429])
@respx.mock
async def test_exhausted_limit_is_said_in_words(status):
    respx.get(URL).mock(return_value=httpx.Response(status, json={"success": False}))
    with pytest.raises(RateLimited, match="rate or monthly limit reached"):
        await _provider().social(parse_symbol("NVDA"))


@respx.mock
async def test_server_outage_is_not_called_a_limit():
    respx.get(URL).mock(return_value=httpx.Response(503))
    with pytest.raises(RateLimited) as e:
        await _provider().social(parse_symbol("NVDA"))
    assert "limit reached" not in str(e.value)


def test_off_without_key(monkeypatch):
    monkeypatch.delenv("ASSETFEED_API_KEY")
    assert not _provider().available()

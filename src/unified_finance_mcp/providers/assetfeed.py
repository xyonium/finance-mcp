"""AssetFeed provider: daily mention counts and a sentiment index per stock, ETF or coin.

Serves get_symbol_intel(kind="social"). Auth: `X-Api-Token` header from
ASSETFEED_API_KEY; without the key the provider is unavailable. API reference:
https://assetfeed.com/market-data/api?utm_source=github&utm_medium=pr&utm_campaign=integrations&utm_content=finance-mcp

Endpoint: GET /get_chart_data (class, identifier, kind=mentions|index, days=7, or ASSETFEED_DAYS).
The newest days can be missing depending on the key, so every figure is dated by
the latest day that arrived, never by today.

Symbols: a ticker is looked up as a stock, then as an ETF. Coins are written in
the yahoo form BTC-USD, so that a coin is never confused with a ticker.

Weekends: stock mentions drop sharply on Saturday and Sunday, so for stocks and
ETFs the latest day is only compared with days of the same type.
"""
from __future__ import annotations

from datetime import date
from statistics import median

from ..config import DEFAULT_ASSETFEED_BASE_URL, Settings
from ..errors import AuthError, NotFound, RateLimited, UpstreamDrift, UpstreamError
from ..http import PoliteClient
from ..symbols import ParsedSymbol
from .base import Provider

_DAY_CHOICES = (3, 7, 14, 30, 90, 180, 365)  # the windows the API accepts
_MIN_PEERS = 2  # fewer earlier days of the same type is not a "usual level"


class AssetFeedProvider(Provider):
    name = "assetfeed"
    markets = frozenset({"US"})

    def __init__(self, settings: Settings):
        super().__init__(settings)
        self._client: PoliteClient | None = None
        self._days = next((d for d in _DAY_CHOICES if d >= settings.assetfeed_days),
                          _DAY_CHOICES[-1])

    def available(self) -> bool:
        return bool(self.settings.assetfeed_api_key)

    def _get_client(self) -> PoliteClient:
        if self._client is None:
            self._client = PoliteClient(timeout=self.settings.request_timeout,
                                        max_retries=self.settings.max_retries,
                                        min_host_delay=self.settings.min_host_delay)
        return self._client

    async def _chart(self, asset_class: str, identifier: str, kind: str) -> tuple[dict, dict]:
        """One series as (asset, {date: value})."""
        limit_reached = "assetfeed: rate or monthly limit reached, try again later"
        try:
            resp = await self._get_client().get_response(
                f"{DEFAULT_ASSETFEED_BASE_URL}/get_chart_data",
                params={"class": asset_class, "identifier": identifier,
                        "kind": kind, "days": self._days},
                headers={"X-Api-Token": self.settings.assetfeed_api_key})
        except RateLimited as e:
            if "HTTP 429" not in str(e):  # the client reports 503 the same way
                raise
            raise RateLimited(f"{limit_reached} ({e})") from e
        status = resp.status_code
        if status == 402:
            raise RateLimited(limit_reached)
        try:
            body = resp.json()
        except ValueError:
            body = None
        error = body.get("error") if isinstance(body, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        if status == 403 and code == "tier_restricted":
            raise AuthError(f"assetfeed: this key does not include {self._days} days "
                            "of history, lower ASSETFEED_DAYS")
        if status in (401, 403):
            raise AuthError(f"assetfeed: HTTP {status}, check ASSETFEED_API_KEY")
        if status == 422 and code == "unavailable":
            raise NotFound(f"assetfeed: no {asset_class} data for {identifier}")
        if status != 200 or body is None:
            raise UpstreamError(f"assetfeed: HTTP {status} without usable data")
        try:
            data = body["data"]
            asset = data["asset"]
            series = {str(row["date"]): row["value"] for row in data["series"]}
            for day in series:
                date.fromisoformat(day)
        except (KeyError, TypeError, ValueError) as e:
            raise UpstreamDrift("assetfeed: unexpected get_chart_data shape") from e
        if not isinstance(asset, dict):
            raise UpstreamDrift("assetfeed: unexpected get_chart_data shape")
        return asset, series

    async def _mentions(self, symbol: str) -> tuple[str, str, dict, dict]:
        if symbol.endswith("-USD"):
            coin = symbol.removesuffix("-USD")
            return ("crypto", coin, *await self._chart("crypto", coin, "mentions"))
        for asset_class in ("stock", "etf"):
            try:
                asset, series = await self._chart(asset_class, symbol, "mentions")
            except NotFound:
                continue
            # A long ticker that is not listed can be matched against a
            # company or fund name; never answer with another asset.
            if str(asset.get("identifier", "")).upper() == symbol:
                return asset_class, symbol, asset, series
        raise NotFound(f"assetfeed: no stock or ETF with ticker {symbol} "
                       "(write coins as BTC-USD)")

    async def social(self, parsed: ParsedSymbol) -> dict:
        """Latest day's mentions next to the usual level, plus the sentiment index."""
        asset_class, identifier, asset, mentions = await self._mentions(parsed.local)
        _, index = await self._chart(asset_class, identifier, "index")
        days = sorted(d for d, v in mentions.items() if v is not None)
        if not days:
            raise NotFound(f"assetfeed: no mention counts for {parsed.local}")
        last = days[-1]
        usual, compared_with = _usual(mentions, days, asset_class)
        out = {
            "symbol": parsed.local,
            "asset": {"class": asset_class,
                      "identifier": asset.get("identifier"),
                      "name": asset.get("name")},
            "date": last,
            "mentions": mentions[last],
            "usual_mentions": usual,
            "times_usual": round(mentions[last] / usual, 2) if usual else None,
            "compared_with": compared_with,
            "sentiment_index": index.get(last),
            "sentiment_scale": "0 = very bearish, 100 = very bullish",
            "series": [{"date": d, "mentions": mentions[d],
                        "sentiment_index": index.get(d)} for d in sorted(mentions)],
            "source": self.name,
        }
        if usual is None:
            out["note"] = (f"too few {compared_with} in the last {self._days} days "
                           "to tell what is usual")
        if out["sentiment_index"] is None:
            out["sentiment_note"] = ("no sentiment value for this day (too few "
                                     "posts to tell); this is not zero")
        return out


def _usual(mentions: dict, days: list[str], asset_class: str) -> tuple[float | None, str]:
    """Median of the earlier days that the latest one can fairly be compared with."""
    earlier = days[:-1]
    label = "previous days"
    if asset_class != "crypto":
        weekend = date.fromisoformat(days[-1]).weekday() >= 5
        earlier = [d for d in earlier if (date.fromisoformat(d).weekday() >= 5) == weekend]
        label = "previous weekend days" if weekend else "previous weekdays"
    if len(earlier) < _MIN_PEERS:
        return None, label
    return median(mentions[d] for d in earlier), label

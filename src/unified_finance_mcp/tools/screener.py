"""run_screener: Yahoo Equity Screener (US only, keyless).

filters is {"field": {"min": x, "max": y}}; served fields are price,
market_cap, pe_ratio, change_percent, volume and dividend_yield. `rsi` used to
be part of the public vocabulary but no backend serves it (it is not a Yahoo
screener field), so it is rejected before routing. At most 250 rows per
request (Yahoo cap).

History: the original TradingView screener backend was removed on 2026-12-02
after its PyPI package (tradingview_screener) was deleted upstream; FMP's
company-screener turned out to be a paid endpoint (HTTP 402 on free keys), so
the chain moved to Yahoo. `source="fmp"` remains available as an explicit
legacy path and is no longer part of the automatic chain.
"""
from __future__ import annotations

import math

from ..errors import tool_error
from ..providers.yahoo import SCREENER_FILTERS, SCREENER_MAX, SCREENER_SORT
from ._routing import route_and_call
from ._sanitize import sanitize

CHAIN = ["yahoo"]

# Legacy public vocabulary entries that no backend serves any more. Kept only
# so the tool can explain *why* they are rejected instead of calling them
# "unknown".
LEGACY_UNSERVED = frozenset({"rsi"})


def _bad_bound(value) -> bool:
    """Bounds must be finite real numbers; bool is not a number here."""
    return (value is not None
            and (isinstance(value, bool) or not isinstance(value, (int, float))
                 or not math.isfinite(value)))


def register(mcp, providers, settings) -> None:
    @mcp.tool()
    async def run_screener(market: str = "US", filters: dict | None = None,
                           sort: str = "market_cap", order: str = "desc",
                           limit: int = 25, source: str = "auto") -> dict:
        """Screen US stocks by market and numeric filters.

        `filters` is {"field": {"min": x, "max": y}}; available fields:
        price, market_cap, pe_ratio, change_percent, volume, dividend_yield.
        `rsi` is part of the legacy vocabulary but no backend serves it: it is
        rejected before any network call. `sort` may be any served field or
        "name"; `order` is asc | desc. `limit` is 1..250 (Yahoo's per-request
        cap). `source` may be auto | yahoo | fmp (fmp is the paid legacy
        backend: its company screener needs a subscription and is never used
        by auto). Values are pass-through: change_percent/dividend_yield are
        Yahoo's percent numbers (0.44 = 0.44%), and region=us includes
        OTC/ADR, `sort="name"` really sorts by ticker (Yahoo has no name sort),
        a `pe_ratio` max keeps loss-making rows whose PE is reported as 0, and
        only real upstream fields are returned (missing values stay null, never
        inferred). Returns {"data": [row, ...]} on success, or the routing
        error dict at the top level on failure — callers check `"error" in out`.
        """
        if filters is None:
            filters = {}
        if not isinstance(filters, dict):
            return tool_error(f"filters must be a dict, got {type(filters).__name__}",
                              hint="格式: {\"field\": {\"min\": x, \"max\": y}}")
        for field, rng in filters.items():
            if field not in SCREENER_FILTERS:
                served = ", ".join(sorted(SCREENER_FILTERS))
                if field in LEGACY_UNSERVED:
                    # rsi is a legacy vocabulary entry that no backend
                    # serves: say so instead of routing a guaranteed failure.
                    return tool_error(
                        f"filter field {field!r} is not served by the Yahoo screener",
                        hint=f"可用 FILTER 字段: {served}（{field} 无可用数据源）")
                return tool_error(f"unknown filter field {field!r}",
                                  hint=f"可用 FILTER 字段: {served}")
            if not isinstance(rng, dict) or not (set(rng) <= {"min", "max"}):
                return tool_error(f"invalid range for {field!r}: {rng!r}",
                                  hint="range 用 {\"min\": x, \"max\": y}")
            lo, hi = rng.get("min"), rng.get("max")
            if lo is None and hi is None:
                # Covers both {} and {"min": None}/{"max": None}: an empty
                # range must not silently degrade into an unfiltered screen.
                return tool_error(f"empty range for {field!r}",
                                  hint="至少要给 min 或 max；不加过滤就不要传该字段")
            if _bad_bound(lo) or _bad_bound(hi):
                return tool_error(f"invalid bound for {field!r}: {rng!r}",
                                  hint="min/max 必须是有限数字，不能是 NaN/Inf/bool")
            if lo is not None and hi is not None and lo > hi:
                return tool_error(f"invalid range for {field!r}: min {lo} > max {hi}",
                                  hint="min 必须 <= max")
        if sort not in SCREENER_SORT:
            return tool_error(f"unknown or unserved sort field {sort!r}",
                              hint="sort 可用: " + ", ".join(sorted(SCREENER_SORT)))
        if order not in ("asc", "desc"):
            return tool_error(f"invalid order {order!r}", hint="order 用 asc|desc")
        if (not isinstance(limit, int) or isinstance(limit, bool)
                or not 1 <= limit <= SCREENER_MAX):
            return tool_error(f"invalid limit {limit!r}",
                              hint=f"limit 为 1..{SCREENER_MAX} 的整数（Yahoo 单次上限）")
        if source not in ("auto", "yahoo", "fmp"):
            return tool_error(f"unknown source {source!r}",
                              hint="source 可用: auto, yahoo, fmp")
        if market != "US":
            return tool_error(f"unsupported market {market!r}",
                              hint="筛选器目前只支持 US（Yahoo Equity Screener）",
                              market=market)

        rows = await route_and_call(
            market=market, chain=CHAIN, providers=providers,
            call=lambda p: p.screener(market=market, filters=filters, sort=sort,
                                      order=order, limit=limit),
            explicit_source=source)
        if isinstance(rows, dict) and "error" in rows:
            return rows
        if not isinstance(rows, list):
            return tool_error(f"provider returned {type(rows).__name__}, expected rows",
                              hint="请检查上游源", source=source)
        return {"data": sanitize(rows)}

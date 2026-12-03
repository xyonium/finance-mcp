"""Yahoo Finance via yfinance (sync lib -> anyio.to_thread). Keyless, global."""
from __future__ import annotations

import os
import threading
from time import monotonic, sleep

import anyio.to_thread
import pandas as pd
import yfinance as yf

from ..errors import NotFound, ProviderError, UpstreamDrift
from ..symbols import ParsedSymbol
from .base import Provider

_STMT = {"income": "get_income_stmt", "balance": "get_balance_sheet",
         "cashflow": "get_cashflow"}
# Yahoo Equity Screener (yfinance >= 1.8 `yf.screen` + EquityQuery); keyless,
# US only. Field names verified against yfinance 1.8.0
# const.EQUITY_SCREENER_FIELDS: `dividendyield` has no ".lasttwelvemonths"
# suffix, and `rsi` is not a screener field at all.
SCREENER_FILTERS = {
    "price": "intradayprice",
    "market_cap": "intradaymarketcap",
    "pe_ratio": "peratio.lasttwelvemonths",
    "change_percent": "percentchange",
    "volume": "dayvolume",
    "dividend_yield": "dividendyield",
}
SCREENER_SORT = {**SCREENER_FILTERS, "name": "ticker"}
SCREENER_MAX = 250  # Yahoo caps `size` at 250 per request

# Yahoo equity exchanges that are NOT OTC/pink-sheet: Nasdaq Global Select /
# Global / Capital, NYSE, NYSE American (AMEX) and NYSE Arca. The screener's
# `region=us` gate otherwise lets OTC/ADR/PINK listings in — live sampling on
# 2026-12-03 put ~40% of a 250-row large-cap sample on PNK/OQX/OID. Set
# FINANCE_MCP_SCREENER_INCLUDE_OTC=1 to get the unfiltered region=us pool.
MAJOR_US_EXCHANGES = ("NMS", "NGM", "NCM", "NYQ", "ASE", "PCX")
_INCLUDE_OTC_ENV = "FINANCE_MCP_SCREENER_INCLUDE_OTC"


def _include_otc() -> bool:
    return os.environ.get(_INCLUDE_OTC_ENV, "").strip().lower() in {
        "1", "true", "yes", "on"}


def _screener_query(filters: dict | None):
    """AND of the region gate plus one EquityQuery per supported filter field.

    A single-operand AND is invalid in yfinance (QueryBase raises), so the
    region-only case returns that query directly.
    """
    from yfinance.screener.query import EquityQuery

    conditions = [EquityQuery("EQ", ["region", "us"])]
    if not _include_otc():
        conditions.append(EquityQuery("IS-IN", ["exchange", *MAJOR_US_EXCHANGES]))
    for field, rng in (filters or {}).items():
        yahoo_field = SCREENER_FILTERS.get(field)
        if yahoo_field is None:
            raise NotFound(f"yahoo screener: filter field {field!r} is not supported "
                           f"(served: {sorted(SCREENER_FILTERS)})")
        if not isinstance(rng, dict):
            raise ProviderError(f"yahoo screener: filter {field!r} must be a dict")
        lo, hi = rng.get("min"), rng.get("max")
        if lo is not None and hi is not None:
            conditions.append(EquityQuery("BTWN", [yahoo_field, lo, hi]))
        elif lo is not None:
            conditions.append(EquityQuery("GTE", [yahoo_field, lo]))
        elif hi is not None:
            conditions.append(EquityQuery("LTE", [yahoo_field, hi]))

    # A single-operand AND is invalid in yfinance, so keep the bare query
    # when both the exchange filter and the user filters are absent.
    if len(conditions) == 1:
        return conditions[0]
    return EquityQuery("AND", conditions)


def _screener_row(quote) -> dict:
    """Normalize one Yahoo quote. Only upstream fields, missing stays None."""
    if (not isinstance(quote, dict) or not isinstance(quote.get("symbol"), str)
            or not quote["symbol"].strip()):
        raise UpstreamDrift("yahoo screener: quote row without a symbol")

    def num(key):
        value = quote.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise UpstreamDrift(f"yahoo screener: {key} is "
                                f"{type(value).__name__}, not a number")
        return value

    def text(key):
        value = quote.get(key)
        if value is None or isinstance(value, str):
            return value
        raise UpstreamDrift(f"yahoo screener: {key} is {type(value).__name__}, not a string")

    return {
        "symbol": quote["symbol"].strip(),
        "name": text("shortName") or text("longName"),
        "exchange": text("fullExchangeName") or text("exchange"),
        "currency": text("currency"),
        "price": num("regularMarketPrice"),
        "market_cap": num("marketCap"),
        "pe_ratio": num("trailingPE"),
        "change_percent": num("regularMarketChangePercent"),
        "volume": num("regularMarketVolume"),
        "dividend_yield": num("dividendYield"),
        "source": "yahoo",
    }


_HOLDER = {"major": "major_holders", "institutional": "institutional_holders",
           "mutualfund": "mutualfund_holders",
           "insider_transactions": "insider_transactions",
           "insider_roster": "insider_roster_holders",
           "insider_summary": "insider_summary"}  # handled separately, not a df property


class YahooProvider(Provider):
    name = "yahoo"
    markets = None  # global fallback

    def __init__(self, settings):
        super().__init__(settings)
        # yfinance bypasses PoliticsClient (it uses curl_cffi); pace screener
        # calls in-process instead. Kept per instance so tests stay isolated.
        self._screen_lock = threading.Lock()
        self._screen_last = 0.0

    def _pace_screen(self) -> None:
        """Serialize + space yf.screen calls by settings.min_host_delay.

        Runs inside the worker thread (never on the event loop).
        """
        delay = float(getattr(self.settings, "min_host_delay", 0.5) or 0.0)
        with self._screen_lock:
            wait = delay - (monotonic() - self._screen_last)
            if wait > 0:
                sleep(wait)
            self._screen_last = monotonic()

    async def _ticker(self, parsed: ParsedSymbol):
        return yf.Ticker(parsed.yahoo())

    @staticmethod
    async def _run(fn, *args, **kwargs):
        try:
            return await anyio.to_thread.run_sync(lambda: fn(*args, **kwargs))
        except Exception as e:  # yfinance raises bare Exception subclasses
            raise ProviderError(f"yahoo: {e}") from e

    async def quote(self, parsed: ParsedSymbol) -> dict:
        t = await self._ticker(parsed)
        # Read every key inside the worker thread: FastInfo fetches lazily per key, so
        # iterating/indexing it on the event loop would block. FastInfo.get() exposes
        # camelCase keys; snake_case is read too for dict-shaped / older yfinance results.
        keys = ("lastPrice", "last_price", "currency", "marketCap", "market_cap")
        info = await self._run(lambda: {k: t.fast_info.get(k) for k in keys})
        return {"symbol": parsed.yahoo(),
                "price": info.get("lastPrice") or info.get("last_price"),
                "currency": info.get("currency"),
                "market_cap": info.get("marketCap") or info.get("market_cap"),
                "source": self.name}

    async def history(self, parsed, interval="1d", start=None, end=None) -> list[dict]:
        t = await self._ticker(parsed)
        df = await self._run(t.history, interval=interval, start=start, end=end)
        if df is None or df.empty:
            return []
        df = df.reset_index()
        df.columns = [str(c).lower() for c in df.columns]
        # yfinance names the index Date (daily) or Datetime (intraday); "index" if unnamed.
        date_col = next((c for c in ("date", "datetime", "index") if c in df.columns), None)
        if date_col is None:
            raise UpstreamDrift("yahoo: history frame has no date column")
        df[date_col] = df[date_col].astype(str).str[:10]
        keep = [date_col, "open", "high", "low", "close", "volume"]
        out = df[[c for c in keep if c in df.columns]].rename(columns={date_col: "date"})
        return out.to_dict("records")

    async def company_info(self, parsed) -> dict:
        t = await self._ticker(parsed)
        return dict(await self._run(lambda: t.info))

    async def financial_report(self, parsed, statement, period) -> list[dict]:
        t = await self._ticker(parsed)
        if statement not in _STMT:
            raise ProviderError(f"yahoo: unknown statement {statement!r}")
        fn = getattr(t, _STMT[statement])
        df = await self._run(fn, freq="yearly" if period == "annual" else "quarterly")
        if df is None or df.empty:
            return []
        return [dict({"date": str(c)[:10]}, **{str(k): v for k, v in df[c].dropna().items()})
                for c in df.columns]

    async def news(self, parsed, limit=10) -> list[dict]:
        t = await self._ticker(parsed)
        items = await self._run(lambda: t.news) or []
        return [self._news_item(i) for i in items[:limit]]

    def _news_item(self, item: dict) -> dict:
        # yfinance >=1.0 nests article fields under "content"; older versions were flat.
        c = item.get("content") or item
        provider = c.get("provider") or {}
        link = c.get("link") or c.get("previewUrl") or (c.get("canonicalUrl") or {}).get("url")
        return {"title": c.get("title"),
                "publisher": c.get("publisher") or provider.get("displayName"),
                "link": link,
                "published": c.get("providerPublishTime") or c.get("pubDate"),
                "source": self.name}

    async def ownership(self, parsed, kind) -> list[dict]:
        t = await self._ticker(parsed)
        if kind not in _HOLDER:
            raise ProviderError(f"yahoo: unknown ownership kind {kind!r}")
        if kind == "insider_summary":
            # Insider summary is not a DataFrame property: pull Purchases/Sales
            # from `insider_purchases` (pandas df) and collapse to one dict.
            df = await self._run(lambda: t.insider_purchases)
            if df is None or (hasattr(df, "empty") and df.empty):
                return []
            row = df.iloc[0].to_dict()
            return [{"symbol": parsed.yahoo(),
                     "net_sh_activity": row.get("Net Sh Activity"),
                     "net_percent": row.get("Net %"),
                     "purchases": row.get("Purchases"),
                     "sales": row.get("Sales"),
                     "source": self.name}]
        df = await self._run(lambda: getattr(t, _HOLDER[kind]))
        if df is None or (hasattr(df, "empty") and df.empty):
            return []
        return df.reset_index().astype(str).to_dict("records")

    async def search(self, query, limit=10) -> list[dict]:
        s = await self._run(lambda: yf.Search(query, max_results=limit))
        return [{"symbol": q.get("symbol"), "name": q.get("shortname") or q.get("longname"),
                 "exchange": q.get("exchange"), "type": q.get("quoteType"),
                 "source": self.name} for q in (s.quotes or [])]

    async def option_chain(self, parsed: ParsedSymbol,
                           expiration: str | None = None) -> dict:
        t = await self._ticker(parsed)
        expirations = await self._run(lambda: t.options)
        if not expirations:
            raise NotFound(f"yahoo: no options listed for {parsed.yahoo()}")
        chosen = expiration or expirations[0]
        if chosen not in expirations:
            raise NotFound(
                f"yahoo: expiration {chosen!r} not available "
                f"(have: {', '.join(expirations[:6])}{'...' if len(expirations) > 6 else ''})")
        oc = await self._run(t.option_chain, chosen)
        if oc is None or (oc.calls is None and oc.puts is None):
            raise NotFound(f"yahoo: empty option chain for {parsed.yahoo()} {chosen}")
        # All NaN/NaT/Timestamp-normalization happens inside the worker thread:
        # namedtuple fields are pandas DataFrames whose cells are numpy scalars,
        # un-JSON-serializable outside to_thread conversion.
        return await self._run(self._option_payload, oc, chosen, list(expirations),
                               parsed.yahoo())

    @staticmethod
    def _option_payload(oc, expiration: str, available: list[str], yahoo: str) -> dict:
        def rows(df):
            return [] if df is None or df.empty else df.where(pd.notna(df), None).to_dict("records")

        underlying = oc.underlying or {}
        return {"underlying": yahoo,
                "quote": {"price": underlying.get("regularMarketPrice"),
                          "currency": underlying.get("currency"),
                          "exchange": underlying.get("fullExchangeName"),
                          "name": underlying.get("shortName") or underlying.get("longName")},
                "expiration": expiration,
                "available_expirations": available,
                "calls": rows(oc.calls),
                "puts": rows(oc.puts),
                "source": "yahoo"}

    async def short_interest(self, parsed: ParsedSymbol) -> dict:
        t = await self._ticker(parsed)
        info = await self._run(lambda: t.info)
        keys = ("sharesShort", "sharesShortPriorMonth", "shortRatio",
                "shortPercentOfFloat", "shortPercentOfSharesOutstanding",
                "dateShortInterest", "sharesFloat", "sharesOutstanding",
                "heldPercentInsiders", "heldPercentInstitutions")
        if all(info.get(k) is None for k in keys[:5]):
            raise NotFound(f"yahoo: no short-interest data for {parsed.yahoo()}")
        return {"symbol": parsed.yahoo(),
                "shares_short": info.get("sharesShort"),
                "shares_short_prior_month": info.get("sharesShortPriorMonth"),
                "short_ratio": info.get("shortRatio"),
                "short_percent_of_float": info.get("shortPercentOfFloat"),
                "short_percent_of_shares_outstanding": info.get("shortPercentOfSharesOutstanding"),
                "date_short_interest": info.get("dateShortInterest"),
                "shares_float": info.get("sharesFloat"),
                "shares_outstanding": info.get("sharesOutstanding"),
                "held_percent_insiders": info.get("heldPercentInsiders"),
                "held_percent_institutions": info.get("heldPercentInstitutions"),
                "source": self.name}

    @staticmethod
    def _events_from_calendar(cal: dict) -> list[dict]:
        # t.calendar keys are title-cased ("Dividend Date", "Earnings High");
        # normalize to snake_case and drop None values. Scalars only — the
        # "Earnings Date" list-of-dates is not a /split/dividend event.
        def snake(s: str) -> str:
            return s.lower().replace(" ", "_").replace("-", "_")
        def pick(dict_in):
            out = {}
            for k, v in dict_in.items():
                if v is None:
                    continue
                # MCP replies go over JSON-RPC: date/datetime objects must be
                # stringified or the encoder will raise TypeError downstream.
                if hasattr(v, "isoformat"):
                    v = v.isoformat()
                out[snake(k)] = v
            return out
        out: list[dict] = []
        div = pick({"date": cal.get("Dividend Date"),
                    "ex_date": cal.get("Ex-Dividend Date")})
        if div:
            out.append({"kind": "dividend", **div, "source": "yahoo"})
        earn_dates = cal.get("Earnings Date") or []
        earn = pick({"date": earn_dates[0] if earn_dates else None,
                     "eps_estimate_avg": cal.get("Earnings Average"),
                     "eps_estimate_high": cal.get("Earnings High"),
                     "eps_estimate_low": cal.get("Earnings Low"),
                     "revenue_estimate_avg": cal.get("Revenue Average"),
                     "revenue_estimate_high": cal.get("Revenue High"),
                     "revenue_estimate_low": cal.get("Revenue Low")})
        if earn and earn.get("date") is not None:
            out.append({"kind": "earnings", **earn, "source": "yahoo"})
        return out

    async def dividend_split_history(self, parsed: ParsedSymbol) -> dict:
        t = await self._ticker(parsed)

        def fetch():
            divs = getattr(t, "dividends", None)
            sp = getattr(t, "splits", None)
            def series_records(s, kind):
                if s is None or (hasattr(s, "empty") and s.empty):
                    return []
                return [{"kind": kind,
                         "date": str(idx)[:10],
                         "value": float(val),
                         "source": "yahoo"} for idx, val in s.items()]
            cal = None
            try:
                cal = t.calendar or None  # dict or None/empty-dict
            except Exception:  # noqa: BLE001 - flaky on some tickers
                cal = None
            events = self._events_from_calendar(cal) if cal else []
            return {**{k: v for k, v in
                       {"dividends": series_records(divs, "dividend"),
                        "splits": series_records(sp, "split")}.items()},
                    "next_events": events}

        out = await self._run(fetch)
        if not out["dividends"] and not out["splits"] and not out["next_events"]:
            raise NotFound(f"yahoo: no dividend/split/earnings dates for {parsed.yahoo()}")
        return {"symbol": parsed.yahoo(), **out, "source": self.name}

    async def earnings_history(self, parsed: ParsedSymbol, limit: int = 12) -> list[dict]:
        t = await self._ticker(parsed)

        def fetch():
            df = getattr(t, "earnings_dates", None)
            if df is None or (hasattr(df, "empty") and df.empty):
                return []
            df = df.reset_index()
            df.columns = [str(c).lower().replace(" ", "_").replace("(%)", "_pct")
                          .replace("%", "_pct").strip("_") for c in df.columns]
            date_col = "earnings_date" if "earnings_date" in df.columns else df.columns[0]
            df = df.astype(object).where(pd.notna(df), None)
            rows = []
            for _, row in df.iterrows():
                rec = row.to_dict()
                rec["date"] = str(rec.pop(date_col, rec.get("date")))[:10]
                rows.append(rec)
            return rows

        rows = await self._run(fetch)
        if not rows:
            raise NotFound(f"yahoo: no earnings history for {parsed.yahoo()}")
        return [{**r, "source": self.name} for r in rows[:limit]]

    async def analyst_estimates(self, parsed: ParsedSymbol) -> dict:
        t = await self._ticker(parsed)

        def fetch_all():
            pt = t.analyst_price_targets or {}
            def df_to_records(df):
                if df is None or (hasattr(df, "empty") and df.empty):
                    return []
                # notna must be computed AFTER reset_index: where() aligns on
                # index labels, so a non-RangeIndex (e.g. upgrades_downgrades'
                # DatetimeIndex) would misalign and blank every value.
                df = df.reset_index()
                return df.where(pd.notna(df), None).to_dict("records")
            return {"price_targets": pt,
                    "earnings_estimate": df_to_records(t.earnings_estimate),
                    "revenue_estimate": df_to_records(t.revenue_estimate),
                    "growth_estimates": df_to_records(t.growth_estimates),
                    "eps_trend": df_to_records(t.eps_trend),
                    "recommendations": df_to_records(t.recommendations)[:20],
                    # The last previously-unwired yfinance property (R2 verdict):
                    # firm-level grade changes — firm / fromGrade / toGrade /
                    # action / date. Capped like recommendations.
                    "upgrades_downgrades": df_to_records(t.upgrades_downgrades)[:50]}

        out = await self._run(fetch_all)
        if not out["price_targets"] and not out["earnings_estimate"]:
            raise NotFound(f"yahoo: no analyst estimates for {parsed.yahoo()}")
        return {"symbol": parsed.yahoo(), **out, "source": self.name}

    async def screener(self, market: str = "US", filters: dict | None = None,
                       sort: str = "market_cap", order: str = "desc",
                       limit: int = 25) -> list[dict]:
        """Yahoo Equity Screener (US only, keyless, yfinance >= 1.8).

        Served filters: price, market_cap, pe_ratio, change_percent, volume,
        dividend_yield. `rsi` is not a Yahoo screener field and raises
        NotFound. At most SCREENER_MAX (250) rows per request.

        Units/caveats: `change_percent` and `dividend_yield` are Yahoo's
        percent values passed through unchanged (0.44 means 0.44%, not a
        fraction). A `pe_ratio` max filter keeps loss-making rows whose PE is
        reported as 0. `region=us` includes OTC/ADR listings, not just
        NYSE/Nasdaq.
        """
        if market != "US":
            raise ProviderError(f"yahoo screener is US-only, got market {market!r}")
        if (not isinstance(limit, int) or isinstance(limit, bool)
                or not 1 <= limit <= SCREENER_MAX):
            raise ProviderError(f"yahoo screener limit must be 1..{SCREENER_MAX}")
        if sort not in SCREENER_SORT:
            raise NotFound(f"yahoo screener: sort field {sort!r} is not supported")
        if order not in ("asc", "desc"):
            raise ProviderError(f"yahoo screener: order must be asc|desc, got {order!r}")

        if filters is not None and not isinstance(filters, dict):
            raise ProviderError("yahoo screener: filters must be a dict")
        try:
            query = _screener_query(filters)
        except (NotFound, ProviderError):
            raise
        except Exception as e:  # yfinance validates field names in EquityQuery
            raise UpstreamDrift("yahoo screener: query construction failed: "
                                f"{str(e)[:200]}") from e

        def _call():
            self._pace_screen()
            # count=limit is deliberate: yfinance fills a missing `count`
            # with its default 25, and Yahoo may honour count over size.
            return yf.screen(query, offset=0, size=limit, count=limit,
                             sortField=SCREENER_SORT[sort],
                             sortAsc=(order == "asc"))

        result = await self._run(_call)
        if not isinstance(result, dict):
            raise UpstreamDrift("yahoo screener: result is not a mapping")
        quotes = result.get("quotes")
        if quotes is None:
            # Yahoo may answer a zero-match query with {"total": 0} and no
            # quotes key; that is "no data", not a schema change. `type is int`
            # keeps a boolean False from being read as the number zero.
            total = result.get("total")
            if type(total) is int and total == 0:
                raise NotFound("yahoo screener: no rows matched")
            raise UpstreamDrift("yahoo screener: result has no quotes list")
        if not isinstance(quotes, list):
            raise UpstreamDrift("yahoo screener: quotes is not a list")
        if not quotes:
            raise NotFound("yahoo screener: no rows matched")
        rows = [_screener_row(q) for q in quotes]
        if len(rows) > limit:
            raise UpstreamDrift(f"yahoo screener: asked for {limit} rows, "
                                f"got {len(rows)}")
        # A whole core column turning None means Yahoo renamed the field: that
        # is schema drift, not "these stocks have no price". Only judged on a
        # decent sample: a 1-2 row answer can legitimately be an OTC/ADR line
        # without marketCap, and a false drift would escalate to contact_admin.
        if len(rows) >= 3:
            if all(r["price"] is None for r in rows):
                raise UpstreamDrift(
                    "yahoo screener: every row lacks regularMarketPrice")
            if all(r["market_cap"] is None for r in rows):
                raise UpstreamDrift("yahoo screener: every row lacks marketCap")
        return rows

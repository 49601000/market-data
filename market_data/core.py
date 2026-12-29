"""Daily prices in their quoted currencies, without any portfolio state."""

from __future__ import annotations

from datetime import date, datetime, timezone
from functools import lru_cache
import math
import re
import time
from typing import Iterable
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import pandas as pd
import yfinance as yf

from . import nav


class MarketDataError(RuntimeError):
    """The provider did not return usable data for this request."""


def normalize_symbol(symbol: str) -> str:
    """Resolve supported shorthand without interpreting bare US tickers as crypto."""
    key = symbol.strip().upper()
    if key.startswith("NAV:"):
        nav.csv_url(key)
        return key
    if key in {"USDJPY", "USD/JPY", "USDJPY=X", "JPY=X"}:
        return "JPY=X"
    if re.fullmatch(r"[0-9][0-9A-Z][0-9][0-9A-Z](?:[.]T)?", key):
        return key.removesuffix(".T") + ".T"
    if re.fullmatch(r"[A-Z0-9]{2,12}-(JPY|USD)", key):
        return key
    if re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?", key):
        return key
    raise ValueError(f"Unsupported symbol: {symbol!r}")


def _market(key: str) -> tuple[str, str]:
    if key == "JPY=X":
        return "fx", "JPY"
    if key.endswith(("-JPY", "-USD")):
        return "crypto", key[-3:]
    if key.endswith(".T"):
        return "XTKS", "JPY"
    return "XNYS", "USD"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@lru_cache(maxsize=64)
def _download(
    key: str, period: str, bucket: int, interval: str = "1d"
) -> tuple[pd.DataFrame, datetime]:
    # bucket limits cache lifetime. A failed call is never cached.
    for attempt in range(2):
        try:
            data = yf.Ticker(key).history(
                period=period, interval=interval, auto_adjust=False,
                actions=True, prepost=False, timeout=10,
            )
            if data is None or data.empty or "Close" not in data:
                raise MarketDataError("No prices")
            if not isinstance(data.index, pd.DatetimeIndex) or data.index.tz is None:
                raise MarketDataError("Missing exchange time zone")
            if not any(_positive(value) for value in data["Close"]):
                raise MarketDataError("No valid closes")
            return data.sort_index(), _utcnow()
        except Exception as error:
            if attempt:
                raise MarketDataError(f"Failed to fetch data for {key}") from error
            time.sleep(1)
    raise AssertionError("unreachable")


def clear_cache() -> None:
    _download.cache_clear()
    nav.download.cache_clear()


def _positive(value) -> bool:
    return pd.notna(value) and math.isfinite(float(value)) and float(value) > 0


def _closed_rows(frame: pd.DataFrame, market: str, now: datetime) -> pd.DataFrame:
    # Use local trading dates, including early closes, and avoid the open day's bar.
    cutoff = pd.Timestamp(now) - pd.Timedelta(minutes=20)
    if market in {"XTKS", "XNYS"}:
        zone = ZoneInfo("Asia/Tokyo" if market == "XTKS" else "America/New_York")
        local_days = frame.index.tz_convert(zone).tz_localize(None).normalize()
        closes = xcals.get_calendar(market).schedule["close"].reindex(local_days)
        complete = (closes <= cutoff).to_numpy()
    else:
        # A daily FX/crypto bar is complete after its feed-local day has elapsed.
        zone = "UTC" if market == "crypto" else frame.index.tz
        local_days = frame.index.tz_convert(zone).tz_localize(None).normalize()
        complete = local_days < cutoff.tz_convert(zone).tz_localize(None).normalize()
    result = frame.loc[complete].copy()
    result.attrs["feed_tz"] = "UTC" if market == "crypto" else str(frame.index.tz)
    result.index = local_days[complete]
    result = result.loc[~result.index.duplicated(keep="last")]
    if result.empty:
        raise MarketDataError("No completed daily bar")
    return result


def _load(key: str, period: str) -> tuple[pd.DataFrame, datetime]:
    if period not in {"5d", "1mo", "3mo", "6mo", "1y", "2y", "5y"}:
        raise ValueError("Choose 5d, 1mo, 3mo, 6mo, 1y, 2y or 5y")
    frame, fetched = _download(key, period, int(time.monotonic() // 300))
    # Evaluate against retrieval time, never promote a cached intraday bar.
    return _closed_rows(frame, _market(key)[0], fetched), fetched


def _prices(data: pd.DataFrame) -> pd.DataFrame:
    result = data.loc[data["Close"].map(_positive)].copy()
    if result.empty:
        raise MarketDataError("No usable close in completed sessions")
    return result


def get_history(symbol: str, period: str = "1y") -> pd.DataFrame:
    """Return an independent DataFrame indexed by local date, excluding open bars."""
    key = normalize_symbol(symbol)
    if key.startswith("NAV:"):
        raise ValueError("Use get_price for Japanese fund NAVs")
    data, _ = _load(key, period)
    return _prices(data)


def _expected_day(market: str, data: pd.DataFrame, fetched: datetime) -> pd.Timestamp:
    cutoff = pd.Timestamp(fetched) - pd.Timedelta(minutes=20)
    if market in {"XTKS", "XNYS"}:
        closes = xcals.get_calendar(market).schedule["close"]
        return closes.index[closes.searchsorted(cutoff, side="right") - 1]
    today = cutoff.tz_convert(data.attrs["feed_tz"]).tz_localize(None).normalize()
    if market == "fx":
        # The FX feed rests on US market holidays (Christmas, New Year, ...),
        # so a weekday-only offset over-expects on those days. But a day's
        # bar is complete only once its feed-local day has elapsed (see
        # _closed_rows), so the expected day is the last XNYS session whose
        # feed-local day is already over -- not the last session whose close
        # has passed. At the 07:07 JST run the NYSE has closed for the day
        # while that day's FX bar is still in progress.
        sessions = xcals.get_calendar("XNYS").schedule.index
        return sessions[sessions < today][-1]
    return today - pd.Timedelta(days=1)


def _crypto_close(key: str, day: pd.Timestamp) -> tuple[float, datetime] | None:
    """Fallback only for a complete UTC day of hourly observations."""
    try:
        hourly, fetched = _download(key, "5d", int(time.monotonic() // 300), "1h")
    except MarketDataError:
        return None
    series = hourly["Close"].tz_convert("UTC")
    required = pd.date_range(day.tz_localize("UTC"), periods=24, freq="h")
    if not series.index.is_unique or not series.reindex(required).map(_positive).all():
        return None
    return float(series.loc[required[-1]]), fetched


def _crypto_realtime(key: str) -> tuple[float, pd.Timestamp, datetime] | None:
    """Latest hourly close as a real-time quote (crypto trades around the clock).

    Fallback for when the completed-day close is unavailable: the snapshot
    may carry the current price instead of going stale, provided the newest
    hourly bar is recent (within 3 hours of the fetch). The quote is dated
    by that bar's UTC day, which may be today -- the reference date moves
    operationally for crypto, by the owner's decision (2026-12-28).
    """
    try:
        hourly, fetched = _download(key, "5d", int(time.monotonic() // 300), "1h")
    except MarketDataError:
        return None
    series = hourly["Close"].tz_convert("UTC")
    series = series[series.map(_positive)].sort_index()
    if series.empty:
        return None
    last_ts = series.index[-1]
    if pd.Timestamp(fetched) - last_ts > pd.Timedelta(hours=3):
        return None
    return float(series.iloc[-1]), last_ts, fetched


def get_price(symbol: str) -> dict:
    """Return the last available completed close and previous valid close."""
    key = normalize_symbol(symbol)
    if key.startswith("NAV:"):
        try:
            return nav.get_nav(key)
        except ValueError as exc:
            raise MarketDataError(str(exc)) from exc
    market, currency = _market(key)
    data, fetched = _load(key, "1mo")
    series = _prices(data)["Close"].copy()
    expected = _expected_day(market, data, fetched)
    interval = "1d"
    basis = "daily"
    if market == "crypto" and series.index[-1] < expected:
        fallback = _crypto_close(key, expected)
        if fallback:
            series.loc[expected], fetched = fallback
            interval = "1h"
            basis = "hourly_close"
        else:
            realtime = _crypto_realtime(key)
            if realtime:
                price_now, bar_ts, fetched = realtime
                series.loc[bar_ts.tz_localize(None).normalize()] = price_now
                interval = "1h"
                basis = "realtime"
    return {
        "source_interval": interval,
        "basis": basis,
        "expected_date": expected.date().isoformat(),
        "stale": bool(series.index[-1] < expected),
        "symbol": key,
        "market": market,
        "currency": currency,
        "price": float(series.iloc[-1]),
        "date": series.index[-1].date().isoformat(),
        "previous_close": float(series.iloc[-2]) if len(series) > 1 else None,
        "previous_date": series.index[-2].date().isoformat() if len(series) > 1 else None,
        "fetched_at": fetched.isoformat(),
        "source": "yfinance",
    }


def get_dividends(symbol: str, period: str = "1y") -> list[dict]:
    """Historical distributions per unit on provider dates. No forecast or tax."""
    key = normalize_symbol(symbol)
    market, currency = _market(key)
    if key.startswith("NAV:") or market in {"fx", "crypto"}:
        raise ValueError("Distributions require an equity or ETF symbol")
    data, _ = _load(key, period)
    if "Dividends" not in data or data["Dividends"].isna().all():
        raise MarketDataError(f"Missing distribution data for {key}")
    return [
        {"date": day.date().isoformat(), "amount": float(amount), "currency": currency}
        for day, amount in data["Dividends"].items() if _positive(amount)
    ]


def _validated_previous(key: str, previous: dict) -> dict | None:
    old = previous["quotes"].get(key)
    if old is None:
        return None
    try:
        date.fromisoformat(old["date"])
        if (old["symbol"] != key or type(old["price"]) not in (int, float)
                or not _positive(old["price"])):
            raise ValueError
        if key.startswith("NAV:"):
            if (old["market"], old["currency"], old["unit_size"]) != ("JP_FUND", "JPY", 10000):
                raise ValueError
        elif (old["market"], old["currency"]) != _market(key):
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Invalid previous quote: {key}") from exc
    return old


def _quote_basis(quote: dict) -> str:
    """Price basis of a quote: daily / hourly_close (a completed day rebuilt
    from hourly bars) / realtime (latest hourly bar of the incomplete day).

    source_interval alone cannot separate hourly_close from realtime (both
    are "1h"), so get_price records the basis explicitly. Quotes written
    before the field existed are inferred: a "1h" quote dated after its
    expected day can only be a real-time placeholder.
    """
    basis = quote.get("basis")
    if basis in ("daily", "hourly_close", "realtime"):
        return basis
    if quote.get("source_interval") == "1h":
        return "realtime" if quote.get("date", "") > quote.get("expected_date", "") else "hourly_close"
    return "daily"


def snapshot(symbols: Iterable[str], *, previous: dict | None = None) -> dict:
    """Optionally retain last known quotes for failed or regressed updates."""
    if previous is not None and (
        not isinstance(previous, dict) or not isinstance(previous.get("quotes"), dict)
        or previous.get("schema_version") not in ("1.0.0", "1.1.0")
    ):
        raise ValueError("Invalid previous snapshot")
    if isinstance(symbols, str):
        symbols = [symbols]
    quotes, errors, seen = {}, {}, set()
    for raw in symbols:
        key = raw
        try:
            key = normalize_symbol(raw)
            if key in seen:
                continue
            seen.add(key)
            quotes[key] = get_price(key)
        except (MarketDataError, ValueError) as exc:
            errors[key] = str(exc)
    if previous is not None:
        for key in seen:
            old = _validated_previous(key, previous)
            if old is None:
                continue
            new = quotes.get(key)
            if new is not None and new["date"] >= old["date"]:
                continue
            if (new is not None and _quote_basis(old) == "realtime"
                    and _quote_basis(new) in ("daily", "hourly_close")):
                # A completed-day quote supersedes a real-time placeholder
                # even when its date is earlier: the placeholder was dated
                # by the current incomplete day, not by a completed close.
                continue
            errors.setdefault(key, "Source date regressed")
            retained = dict(old, stale=True, retained=True)
            if new is not None:
                retained["expected_date"] = new["expected_date"]
            quotes[key] = retained
    return {
        "schema_version": "1.1.0" if previous is not None or any(
            key.startswith("NAV:") for key in seen
        ) else "1.0.0",
        "generated_at": _utcnow().isoformat(),
        "quotes": quotes,
        "errors": errors,
    }


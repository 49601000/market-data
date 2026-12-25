"""Japanese mutual fund NAVs from the providers' CSV download links."""

import csv
from datetime import date, datetime, timezone
from functools import lru_cache
from io import StringIO
import math
import re
import time
import unicodedata
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import pandas as pd
import requests


# The identifiers are specific to each distributor. Never accept arbitrary URLs.
_SOURCES = {
    "SBI": (r"[0-9]{10}", "https://apl.wealthadvisor.jp/webasp/sbi_am/pc/download.aspx?type=1&fnc={}"),
    "RAKUTEN": (r"[0-9]{6}", "https://www.rakuten-toushin.co.jp/assets/csv/chart_{}.csv"),
    "MUFG": (r"M[0-9]{8}", "https://fs.bk.mufg.jp/webasp/mufg/fund/detail/chart/csv/{}.csv"),
    "AMOVA": (r"[0-9]{6}", "https://www.amova-am.com/api/fund-export?funds[]={}")
}


def csv_url(key: str) -> str:
    prefix, provider, code = key.split(":", 2)
    pattern, template = _SOURCES.get(provider, ("", ""))
    if prefix != "NAV" or not template or not re.fullmatch(pattern, code):
        raise ValueError("Unsupported NAV provider or fund identifier")
    return template.format(code.lower())


def _parse_csv(raw: bytes) -> list[tuple[date, float]]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp932")
    rows = csv.reader(StringIO(text), strict=True)
    for header in rows:
        names = [unicodedata.normalize("NFKC", s).strip() for s in header]
        if len(names) < 2:
            continue
        if names[0] not in {"日付", "基準日", "年月日"} or names[1] not in {"基準価額", "基準価額(円)"}:
            raise ValueError("Unknown NAV header")
        break
    else:
        raise ValueError("Missing NAV header")

    prices = {}
    for row in rows:
        if not row or not any(s.strip() for s in row):
            continue
        if len(row) != len(header):
            raise ValueError("Unexpected NAV row length")
        day = date.fromisoformat(row[0].strip().replace("/", "-"))
        value = row[1].strip()
        if value in {"", "-", "--"}:
            continue
        if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:[.]0+)?", value):
            raise ValueError("Invalid NAV amount")
        price = float(value.replace(",", ""))
        if not math.isfinite(price) or price <= 0 or prices.get(day, price) != price:
            raise ValueError("Non-positive or conflicting NAV")
        prices[day] = price
    if not prices:
        raise ValueError("No NAV observations")
    return sorted(prices.items())


@lru_cache(maxsize=32)
def download(key: str, bucket: int) -> tuple[list[tuple[date, float]], datetime]:
    url = csv_url(key)
    for attempt in range(2):
        try:
            response = requests.get(url, timeout=12, allow_redirects=False)
            if response.status_code != 200:
                raise requests.HTTPError(f"HTTP {response.status_code}", response=response)
            return _parse_csv(response.content), datetime.now(timezone.utc)
        except requests.RequestException as exc:
            if attempt or (exc.response is not None and exc.response.status_code < 500):
                raise
            time.sleep(1)
    raise AssertionError("unreachable")


def get_nav(key: str) -> dict:
    try:
        rows, fetched = download(key, int(time.monotonic() // 300))
    except (requests.RequestException, csv.Error, ValueError) as exc:
        raise ValueError(f"Unable to read NAV for {key}") from exc
    day, value = rows[-1]
    today = fetched.astimezone(ZoneInfo("Asia/Tokyo")).date()
    if day > today:
        raise ValueError("NAV date is in the future")
    # Morning baseline: the preceding Tokyo session. Accept same-day publications.
    sessions = xcals.get_calendar("XTKS").sessions
    expected = sessions[sessions.searchsorted(pd.Timestamp(today)) - 1].date()
    return {
        "symbol": key, "market": "JP_FUND", "currency": "JPY", "unit_size": 10000,
        "price": value, "date": day.isoformat(),
        "previous_close": rows[-2][1] if len(rows) > 1 else None,
        "previous_date": rows[-2][0].isoformat() if len(rows) > 1 else None,
        "expected_date": expected.isoformat(), "stale": day < expected,
        "fetched_at": fetched.isoformat(), "source": key.split(":")[1] + "_CSV",
        "source_interval": "1d",
    }

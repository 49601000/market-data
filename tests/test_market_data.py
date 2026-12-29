"""Synthetic examples only. No network access."""
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

import pandas as pd

from market_data import clear_cache, get_dividends, get_history, get_price, snapshot


def daily(values, tz="America/New_York", start="2026-12-23"):
    dates = pd.date_range(start, periods=len(values), tz=tz)
    return pd.DataFrame({"Close": values, "Adj Close": [1] * len(values)}, index=dates)


class DailyDataTests(unittest.TestCase):
    def setUp(self):
        clear_cache()
        self.addCleanup(clear_cache)
        self.addCleanup(patch.stopall)
        self.clock = patch("market_data.core._utcnow").start()
        self.clock.return_value = datetime(2026, 12, 25, 4, 30, tzinfo=timezone.utc)
        self.history = patch("market_data.core.yf.Ticker").start().return_value.history
        patch("market_data.core.time.sleep").start()

    def test_early_close_and_holiday(self):
        self.history.return_value = daily([100, 102, 900])
        self.clock.return_value = datetime(2026, 12, 24, 18, 21, tzinfo=timezone.utc)
        result = get_price("spy")
        self.assertEqual((result["date"], result["price"]), ("2026-12-24", 102))
        self.assertFalse(result["stale"])
        self.assertFalse(self.history.call_args.kwargs["auto_adjust"])
        clear_cache()
        self.clock.return_value = datetime(2026, 12, 25, 23, tzinfo=timezone.utc)
        self.assertEqual(get_price("SPY")["date"], "2026-12-24")

    def test_tokyo_in_progress_and_alias_deduplication(self):
        self.history.return_value = daily([100, 101, 104], "Asia/Tokyo")
        result = snapshot(["123A", "123a.T"])
        self.assertEqual(self.history.call_count, 1)
        quote = result["quotes"]["123A.T"]
        self.assertEqual((quote["price"], quote["previous_close"]), (101, 100))
        self.assertEqual(quote["currency"], "JPY")
        self.assertFalse(quote["stale"])

    def test_fx_and_partial_failure(self):
        self.history.return_value = daily([150, float("nan"), 152], "Europe/London")
        result = snapshot(["USD/JPY", "JPY=X", "???"])
        self.assertIn("???", result["errors"])
        quote = result["quotes"]["JPY=X"]
        self.assertEqual(quote["price"], 150)
        self.assertTrue(quote["stale"])
        self.assertIsNone(quote["previous_close"])
        json.dumps(result, allow_nan=False)

    def test_fx_christmas_is_not_stale(self):
        # The FX feed has no Christmas bar, so on 2026-12-27 the last real
        # bar (Dec 24) is the expected day. Regression for the production
        # failure where JPY=X alone was stale (13/14 fresh, exit 1) after a
        # successful Drive save, because the FX expected day used a
        # weekday-only offset that counted Christmas as a trading day.
        self.history.return_value = daily([160, 161, 162], "Europe/London", start="2026-12-22")
        self.clock.return_value = datetime(2026, 12, 27, 1, 25, tzinfo=timezone.utc)
        quote = get_price("JPY=X")
        self.assertEqual((quote["date"], quote["expected_date"]), ("2026-12-24", "2026-12-24"))
        self.assertFalse(quote["stale"])

    def test_fx_expected_day_waits_for_bar_completion(self):
        # At the scheduled 07:07 JST run (22:07 UTC) the NYSE has closed for
        # Dec 28, but that day's FX bar is still in progress until the
        # feed-local day elapses. The expected day must stay at the last
        # completed session (Dec 24), or every normal evening run flags FX
        # stale. After London midnight the Dec 28 bar completes and becomes
        # the expected day; if it is truly absent, stale must still fire.
        bars = pd.DataFrame(
            {"Close": [160, 161, 162, 163], "Adj Close": [1, 1, 1, 1]},
            index=pd.DatetimeIndex(
                ["2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28"], tz="Europe/London"
            ),
        )
        self.history.return_value = bars
        self.clock.return_value = datetime(2026, 12, 28, 22, 7, tzinfo=timezone.utc)
        quote = get_price("JPY=X")
        self.assertEqual((quote["date"], quote["expected_date"]), ("2026-12-24", "2026-12-24"))
        self.assertFalse(quote["stale"])
        clear_cache()
        self.clock.return_value = datetime(2026, 12, 29, 0, 21, tzinfo=timezone.utc)
        quote = get_price("JPY=X")
        self.assertEqual((quote["date"], quote["expected_date"]), ("2026-12-28", "2026-12-28"))
        self.assertFalse(quote["stale"])
        clear_cache()
        self.history.return_value = bars.iloc[:3]
        quote = get_price("JPY=X")
        self.assertEqual((quote["date"], quote["expected_date"]), ("2026-12-24", "2026-12-28"))
        self.assertTrue(quote["stale"])

    def test_missing_crypto_day(self):
        for hours in (23, 24):
            clear_cache()
            df = daily([10, 12], "UTC").drop(pd.Timestamp("2026-12-24", tz="UTC"))
            hourly = pd.DataFrame(
                {"Close": list(range(1, hours + 1))},
                index=pd.date_range("2026-12-24", periods=hours, freq="h", tz="UTC"),
            )
            self.history.side_effect = [df, hourly]
            quote = get_price("BTC-JPY")
            self.assertEqual(quote["stale"], hours == 23)
            self.assertEqual(quote["price"], 24 if hours == 24 else 10)

    def test_crypto_realtime_fallback(self):
        # Production case 2026-12-28 02:04 UTC: the Dec 27 daily bar is not
        # in the feed yet and one hour of Dec 27 is missing, so the
        # complete-day reconstruction fails -- but the hourly feed is live.
        # Crypto may be quoted real-time (owner decision 2026-12-28): the
        # quote takes the latest hourly close and is dated by that bar.
        self.clock.return_value = datetime(2026, 12, 28, 2, 4, tzinfo=timezone.utc)
        daily_frame = pd.DataFrame(
            {"Close": [100, 101, 102], "Adj Close": [1, 1, 1]},
            index=pd.DatetimeIndex(["2026-12-24", "2026-12-25", "2026-12-26"], tz="UTC"),
        )
        hours = pd.date_range("2026-12-27", end="2026-12-28 02:00", freq="h", tz="UTC").delete(13)
        hourly = pd.DataFrame(
            {"Close": [200 + i for i in range(len(hours))], "Adj Close": [1] * len(hours)},
            index=hours,
        )
        self.history.side_effect = [daily_frame, hourly]
        quote = get_price("SOL-JPY")
        self.assertEqual((quote["date"], quote["source_interval"]), ("2026-12-28", "1h"))
        self.assertFalse(quote["stale"])
        self.assertEqual(quote["price"], 200 + len(hours) - 1)

    def test_crypto_realtime_rejects_dead_feed(self):
        # Same setup, but the hourly feed stopped on Dec 26: a real-time
        # quote older than 3 hours must not pass as fresh.
        self.clock.return_value = datetime(2026, 12, 28, 2, 4, tzinfo=timezone.utc)
        daily_frame = pd.DataFrame(
            {"Close": [100, 101, 102], "Adj Close": [1, 1, 1]},
            index=pd.DatetimeIndex(["2026-12-24", "2026-12-25", "2026-12-26"], tz="UTC"),
        )
        hours = pd.date_range("2026-12-26", periods=21, freq="h", tz="UTC")
        hourly = pd.DataFrame(
            {"Close": [200 + i for i in range(len(hours))], "Adj Close": [1] * len(hours)},
            index=hours,
        )
        self.history.side_effect = [daily_frame, hourly]
        quote = get_price("SOL-JPY")
        self.assertTrue(quote["stale"])
        self.assertEqual((quote["date"], quote["price"]), ("2026-12-26", 102))

    def _crypto_feed(self, feed: dict):
        def fake_history(period=None, interval=None, **kwargs):
            if interval == "1d":
                idx = pd.DatetimeIndex(
                    ["2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27"]
                    + (["2026-12-28"] if feed["version"] == 2 else []), tz="UTC")
                closes = [100.0, 101.0, 102.0, 103.0] + ([104.0] if feed["version"] == 2 else [])
                return pd.DataFrame({"Close": closes, "Adj Close": [1] * len(closes)}, index=idx)
            hours = pd.date_range("2026-12-28", end="2026-12-29 04:00", freq="h", tz="UTC").delete(13)
            return pd.DataFrame(
                {"Close": [200.0 + i for i in range(len(hours))], "Adj Close": [1] * len(hours)},
                index=hours)
        return fake_history

    def test_snapshot_realtime_superseded_by_daily_close(self):
        # Chappy's counterexample (2026-12-29): a real-time quote is dated by
        # the incomplete current day, so the next run's proper daily close
        # (earlier date) must supersede it, not be dropped as regressed.
        feed = {"version": 1}
        self.history.side_effect = self._crypto_feed(feed)
        self.clock.return_value = datetime(2026, 12, 29, 4, 12, tzinfo=timezone.utc)
        snap_a = snapshot(["SOL-JPY"])
        quote_a = snap_a["quotes"]["SOL-JPY"]
        self.assertEqual((quote_a["date"], quote_a["basis"]), ("2026-12-29", "realtime"))
        feed["version"] = 2
        self.clock.return_value = datetime(2026, 12, 29, 22, 7, tzinfo=timezone.utc)
        clear_cache()
        snap_b = snapshot(["SOL-JPY"], previous=snap_a)
        quote_b = snap_b["quotes"]["SOL-JPY"]
        self.assertEqual((quote_b["date"], quote_b["price"], quote_b["basis"]),
                         ("2026-12-28", 104.0, "daily"))
        self.assertFalse(quote_b["stale"])
        self.assertEqual(snap_b["errors"], {})

    def test_snapshot_legacy_realtime_previous_without_basis(self):
        # Previous snapshots written before the basis field existed carry no
        # "basis" key; the inference (1h dated after expected day) must
        # still let a daily close supersede the real-time placeholder.
        feed = {"version": 2}
        self.history.side_effect = self._crypto_feed(feed)
        self.clock.return_value = datetime(2026, 12, 29, 22, 7, tzinfo=timezone.utc)
        previous = {"schema_version": "1.1.0", "quotes": {"SOL-JPY": {
            "symbol": "SOL-JPY", "market": "crypto", "currency": "JPY",
            "price": 227.0, "date": "2026-12-29", "previous_close": 103.0,
            "previous_date": "2026-12-27", "expected_date": "2026-12-28",
            "source_interval": "1h", "stale": False,
            "fetched_at": "2026-12-29T04:12:00+00:00", "source": "yfinance"}}}
        result = snapshot(["SOL-JPY"], previous=previous)
        quote = result["quotes"]["SOL-JPY"]
        self.assertEqual((quote["date"], quote["price"]), ("2026-12-28", 104.0))
        self.assertEqual(result["errors"], {})

    def test_snapshot_same_basis_regression_still_rejected(self):
        # A daily quote that moves backwards against a daily previous is a
        # genuine regression: the old quote is retained and flagged.
        self.history.return_value = pd.DataFrame(
            {"Close": [100.0, 101.0], "Adj Close": [1, 1]},
            index=pd.DatetimeIndex(["2026-12-26", "2026-12-27"], tz="UTC"))
        self.clock.return_value = datetime(2026, 12, 29, 22, 7, tzinfo=timezone.utc)
        previous = {"schema_version": "1.1.0", "quotes": {"SOL-JPY": {
            "symbol": "SOL-JPY", "market": "crypto", "currency": "JPY",
            "price": 104.0, "date": "2026-12-28", "previous_close": 103.0,
            "previous_date": "2026-12-27", "expected_date": "2026-12-28",
            "source_interval": "1d", "basis": "daily", "stale": False,
            "fetched_at": "2026-12-29T04:12:00+00:00", "source": "yfinance"}}}
        result = snapshot(["SOL-JPY"], previous=previous)
        quote = result["quotes"]["SOL-JPY"]
        self.assertEqual((quote["date"], quote["price"]), ("2026-12-28", 104.0))
        self.assertTrue(quote["stale"] and quote["retained"])
        self.assertEqual(result["errors"], {"SOL-JPY": "Source date regressed"})

    def test_distribution_and_cache_isolation(self):
        self.history.return_value = daily([12, 14]).assign(Dividends=[0, 0.5])
        with patch("market_data.core.time.monotonic", return_value=600):
            get_history("SPY")["Dividends"] = 0
            self.assertEqual(get_dividends("SPY"), [
                {"date": "2026-12-24", "amount": 0.5, "currency": "USD"}
            ])
            self.assertEqual(self.history.call_count, 1)

    def test_failed_request_does_not_replace_price_with_zero(self):
        self.history.side_effect = [TimeoutError(), pd.DataFrame(), daily([21, 22])]
        result = snapshot(["ABC", "XYZ"])
        self.assertEqual(list(result["errors"]), ["ABC"])
        self.assertEqual(list(result["quotes"]), ["XYZ"])


if __name__ == "__main__":
    unittest.main()


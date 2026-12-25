"""Synthetic NAV exports and failed refreshes. No external traffic."""
from datetime import date, datetime, timezone
import unittest
from unittest.mock import patch

from market_data import MarketDataError, get_price, normalize_symbol, snapshot
from market_data.nav import _parse_csv

KEY = "NAV:MUFG:M00000001"
NOW = datetime(2026, 12, 25, 4, 0, tzinfo=timezone.utc)


class FundTests(unittest.TestCase):
    def test_csv_variants(self):
        for text, encoding in [
            ("日付,基準価額,純資産総額\n20261224,11111.00,123", "cp932"),
            ("基準日,基準価額(円),分配金再投資基準価額(円)\n2026/12/24,11111,99999", "cp932"),
            ('"年月日","基準価額（円）"\n2026-12-24,"11,111"', "cp932"),
            ("テスト投信\n基準日,基準価額（円）,前日比（円）\n2026-12-24,11111,1", "utf-8-sig"),
        ]:
            self.assertEqual(_parse_csv(text.encode(encoding)), [(date(2026, 12, 24), 11111)])

    def test_reject_layout_change_or_conflicting_rows(self):
        for text in ["<html>Unavailable</html>", "日付,分配金再投資基準価額\n20260105,11111",
                     "日付,基準価額\n20260105,0", "日付,基準価額\n20260105,10000\n20260105,11000"]:
            with self.assertRaises(ValueError):
                _parse_csv(text.encode())
        with self.assertRaises(ValueError):
            normalize_symbol("NAV:MUFG:../../bad")

    @patch("market_data.nav.download")
    def test_as_of_date_and_unit_size(self, download):
        data = "年月日,基準価額（円）\n2026-12-24,11111\n2026-12-23,10000"
        download.return_value = _parse_csv(data.encode()), NOW
        q = get_price(KEY.lower())
        self.assertEqual((q["price"], q["previous_close"], q["unit_size"]), (11111, 10000, 10000))
        self.assertFalse(q["stale"])
        download.return_value = [(date(2026, 12, 23), 10000)], NOW
        self.assertTrue(get_price(KEY)["stale"])
        download.return_value = [(date(2026, 12, 26), 11000)], NOW
        with self.assertRaises(MarketDataError):
            get_price(KEY)

    @patch("market_data.nav.download")
    def test_retain_only_failed_or_regressed_records(self, download):
        keys = [KEY, "NAV:SBI:2000010101", "NAV:RAKUTEN:000001"]
        download.return_value = [(date(2026, 12, 23), 10000)], NOW
        old = snapshot(keys)
        download.side_effect = [
            ValueError("bad header"), ([(date(2026, 12, 22), 9000)], NOW),
            ([(date(2026, 12, 24), 12000)], NOW),
        ]
        updated = snapshot(keys, previous=old)
        self.assertEqual(set(updated["errors"]), set(keys[:2]))
        for key in keys[:2]:
            q = updated["quotes"][key]
            self.assertTrue(q["retained"] and q["stale"])
            self.assertEqual((q["price"], q["date"]), (10000, "2026-12-23"))
        self.assertEqual(updated["quotes"][keys[2]]["price"], 12000)
        self.assertNotIn("retained", old["quotes"][KEY])

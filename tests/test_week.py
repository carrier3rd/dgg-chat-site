"""Tests for week_chat_vs_stream.py helpers (O28 review fixes, Dec 21 2026).

Run: python -m unittest discover -s tests
"""
import datetime as dt
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts")]
import week_chat_vs_stream as W  # noqa: E402

EST = dt.timezone(dt.timedelta(hours=-5))


def ts(day, hour, minute=0):
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=EST).timestamp()


class HourAverages(unittest.TestCase):
    def test_partial_last_day_not_undercounted(self):
        # Two full days with 10 msgs at 6 AM and 10 at 9 PM; a third day that stops at 7 PM (6 AM only).
        times = []
        for day in (14, 15):
            times += [ts(day, 6, i) for i in range(10)] + [ts(day, 21, i) for i in range(10)]
        times += [ts(16, 6, i) for i in range(10)]
        avg = W.hour_averages(times)
        self.assertEqual(avg[6], 10)
        self.assertEqual(avg[21], 10)  # the old code gave 20 / 3 = 7
        self.assertEqual(avg[3], 0)


class Handles(unittest.TestCase):
    def test_handle_rules(self):
        nicks = {"bob123": 50, "chicken": 500, "quiet": 3, "destiny": 300}
        common = {"chicken"}
        self.assertTrue(W.is_handle("bob123", nicks, common))
        self.assertFalse(W.is_handle("chicken", nicks, common))   # common word
        self.assertFalse(W.is_handle("quiet", nicks, common))     # under HANDLE_MIN_MSGS
        self.assertFalse(W.is_handle("destiny", nicks, common))   # public figure
        self.assertTrue(W.is_handle("darius", {}, set()))          # reviewer list


if __name__ == "__main__":
    unittest.main()

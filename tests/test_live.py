"""Tests for the live logger's restart/kill handling and the build's dedupe + stale check (regent A6, A9; Dec 21 2026).

Run: python -m unittest discover -s tests
"""
import datetime as dt
import gzip
import json
import os
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.modules.setdefault("websockets", types.ModuleType("websockets"))  # the logger imports it; tests never connect
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "site")]
import dgg_live_logger as L  # noqa: E402
import build_site_data as B  # noqa: E402

SALT = b"test-salt"


def msg_line(ts, nick, text):
    return "MSG " + json.dumps({"timestamp": ts, "nick": nick, "data": text})


def history(*lines):
    return "HISTORY " + json.dumps(list(lines))


class LoggerRestart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = os.path.join(self.tmp.name, "live")
        self.st = os.path.join(self.tmp.name, "status")
        self.now = int(L.time.time() * 1000)

    def tearDown(self):
        self.tmp.cleanup()

    def lines(self):
        day = L.utc_day(self.now)
        with open(os.path.join(self.out, day + ".jsonl"), encoding="utf-8") as f:
            return [json.loads(x) for x in f]

    def test_restart_does_not_relog_history(self):
        a = [msg_line(self.now - 3000 + i, "alice", f"hi {i}") for i in range(3)]
        lg = L.Logger(self.out, self.st, SALT)
        lg.handle(history(*a))
        lg.fh.close()
        before = open(os.path.join(self.out, L.utc_day(self.now) + ".jsonl"), "rb").read()
        lg2 = L.Logger(self.out, self.st, SALT)  # restart: same backlog arrives again, plus one new message
        lg2.handle(history(*a, msg_line(self.now, "bob", "new")))
        lg2.fh.close()
        recs = self.lines()
        self.assertEqual(len(recs), 4)
        self.assertEqual(recs[-1]["nick"], "bob")
        after = open(os.path.join(self.out, L.utc_day(self.now) + ".jsonl"), "rb").read()
        self.assertTrue(after.startswith(before), "existing raw lines must be untouched")

    def test_killed_session_is_recovered(self):
        lg = L.Logger(self.out, self.st, SALT)
        lg.connected_since = "2026-12-21T10:00:00+00:00"
        lg.heartbeat(force=True)
        # simulated kill: no finally, no session_log. Next start:
        L.Logger(self.out, self.st, SALT)
        with open(os.path.join(self.out, "sessions.jsonl")) as f:
            rows = [json.loads(x) for x in f]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["start"], "2026-12-21T10:00:00+00:00")
        self.assertEqual(rows[0]["reason"], "killed")
        self.assertFalse(os.path.exists(os.path.join(self.out, "session_open.json")))

    def test_clean_close_removes_open_file(self):
        lg = L.Logger(self.out, self.st, SALT)
        lg.connected_since = "2026-12-21T10:00:00+00:00"
        lg.heartbeat(force=True)
        lg.session_closed(lg.connected_since, "2026-12-21T11:00:00+00:00", "closed")
        self.assertFalse(os.path.exists(os.path.join(self.out, "session_open.json")))
        L.Logger(self.out, self.st, SALT)  # restart must not add a second "killed" line
        with open(os.path.join(self.out, "sessions.jsonl")) as f:
            self.assertEqual(len(f.readlines()), 1)


    def test_locked_status_file_does_not_raise(self):
        lg = L.Logger(self.out, self.st, SALT)
        real = L.os.replace

        def locked(*a, **k):
            raise PermissionError("locked")
        L.os.replace = locked
        try:
            lg.connected_since = "2026-12-21T10:00:00+00:00"
            lg.status(force=True)  # must not raise into run(), which would drop the connection
            lg.heartbeat(force=True)
        finally:
            L.os.replace = real


    def test_locked_open_file_does_not_raise(self):
        lg = L.Logger(self.out, self.st, SALT)
        lg.connected_since = "2026-12-21T10:00:00+00:00"
        lg.heartbeat(force=True)
        real = L.os.remove

        def locked(*a, **k):
            raise PermissionError("locked")
        L.os.remove = locked
        try:
            lg.session_closed(lg.connected_since, "2026-12-21T11:00:00+00:00", "closed")
            L.Logger(self.out, self.st, SALT)
        finally:
            L.os.remove = real


class Build(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.live = os.path.join(self.tmp.name, "live")
        self.out = os.path.join(self.tmp.name, "out")
        os.makedirs(self.live)
        os.makedirs(self.out)
        self.status = os.path.join(self.tmp.name, "status.json")

    def tearDown(self):
        self.tmp.cleanup()

    def write_day(self, day, recs, gz=True):
        p = os.path.join(self.live, day + (".jsonl.gz" if gz else ".jsonl"))
        with (gzip.open(p, "wt", encoding="utf-8") if gz else open(p, "w", encoding="utf-8")) as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")
        return p

    def run_build(self):
        meta = B.build_live(self.live, self.status, self.out, set(), set(), SALT)
        with open(os.path.join(self.out, "live_days.json")) as f:
            return meta, {r["day"]: r for r in json.load(f)}

    def test_duplicates_skipped_raw_untouched(self):
        ts = int(dt.datetime(2026, 11, 26, 12, tzinfo=dt.timezone.utc).timestamp() * 1000)
        recs = [{"ts": ts + i, "u": "u1", "nick": "a", "text": f"m{i}", "flags": []} for i in range(5)]
        p = self.write_day("2026-11-26", recs + recs[:3])
        raw = open(p, "rb").read()
        json.dump({"connected": False}, open(self.status, "w"))
        meta, days = self.run_build()
        self.assertEqual(days["2026-11-26"]["messages"], 5)
        self.assertEqual(days["2026-11-26"]["duplicates_skipped"], 3)
        self.assertEqual(meta["live_duplicates_skipped"], 3)
        self.assertEqual(open(p, "rb").read(), raw)

    def test_same_text_different_time_is_not_a_duplicate(self):
        ts = int(dt.datetime(2026, 11, 26, 12, tzinfo=dt.timezone.utc).timestamp() * 1000)
        self.write_day("2026-11-26", [{"ts": ts, "u": "u1", "text": "LUL", "flags": []},
                                      {"ts": ts + 1, "u": "u1", "text": "LUL", "flags": []}])
        json.dump({"connected": False}, open(self.status, "w"))
        _, days = self.run_build()
        self.assertEqual(days["2026-11-26"]["messages"], 2)

    def test_stale_status_is_offline(self):
        now = dt.datetime.now(dt.timezone.utc)
        self.assertFalse(B.logger_live({"connected": True, "updated": (now - dt.timedelta(minutes=16)).isoformat()}, now))
        self.assertTrue(B.logger_live({"connected": True, "updated": (now - dt.timedelta(minutes=2)).isoformat()}, now))
        self.assertFalse(B.logger_live({"connected": False, "updated": now.isoformat()}, now))
        self.assertFalse(B.logger_live({}, now))

    def test_killed_session_counts_once(self):
        day = "2026-11-27"
        ts = int(dt.datetime(2026, 11, 27, 0, 0, 30, tzinfo=dt.timezone.utc).timestamp() * 1000)
        self.write_day(day, [{"ts": ts, "u": "u1", "text": "x", "flags": []}])
        # killed logger: session_open.json and a stale status.json describe the same 10:00-12:00 connection
        json.dump({"start": f"{day}T00:00:00+00:00", "last_alive": f"{day}T02:00:00+00:00"},
                  open(os.path.join(self.live, "session_open.json"), "w"))
        json.dump({"connected": True, "connected_since": f"{day}T00:00:00+00:00", "updated": f"{day}T02:00:00+00:00"},
                  open(self.status, "w"))
        meta, days = self.run_build()
        self.assertEqual(days[day]["connected_minutes"], 120)
        self.assertFalse(meta["logger_connected"])

    def test_merge_spans(self):
        t = lambda h: dt.datetime(2026, 1, 1, h, tzinfo=dt.timezone.utc)
        self.assertEqual(B.merge_spans([(t(1), t(3)), (t(2), t(4)), (t(6), t(7))]), [(t(1), t(4)), (t(6), t(7))])


if __name__ == "__main__":
    unittest.main()

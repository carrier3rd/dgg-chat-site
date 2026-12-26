"""Tests for the Dec 25 2026 mends: damaged .gz files, persistent name filter, dedupe, atomic writes, honest exits.

All chat lines and names here are made up. Run: python -m unittest discover -s tests
"""
import datetime as dt
import gzip
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_live import B, L, ROOT, SALT, history, msg_line  # noqa: E402
import build_glossary as G  # noqa: E402
import dgg_chat_pull as P  # noqa: E402

UTC = dt.timezone.utc
NOW = dt.datetime.now(UTC)


def day(ago):
    return (NOW - dt.timedelta(days=ago)).strftime("%Y-%m-%d")


def noon_ms(d):
    return int(dt.datetime.fromisoformat(d + "T12:00:00+00:00").timestamp() * 1000)


def rec(ts, nick, text):
    return {"ts": ts, "u": G.h16(SALT, nick), "nick": nick, "text": text, "flags": []}


def jl(recs):
    return "".join(json.dumps(r) + "\n" for r in recs).encode()


def many(d, n=2000):
    return [rec(noon_ms(d) + i, f"user{i % 7}", f"line {i} {i * 7919 % 1000}") for i in range(n)]


def cut_gz(recs):
    whole = gzip.compress(jl(recs))
    return whole[:len(whole) // 2]


class Tmp(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = t.name
        self.live, self.out = self.path("live"), self.path("out")
        os.makedirs(self.live)
        os.makedirs(self.out)
        self.err = io.StringIO()
        r = redirect_stderr(self.err)
        r.__enter__()
        self.addCleanup(r.__exit__, None, None, None)

    def path(self, *p):
        return os.path.join(self.root, *p)

    def put(self, name, data):
        with open(self.path(*name.split("/")), "wb") as f:
            f.write(data)

    def get(self, name):
        with open(self.path(*name.split("/")), "rb") as f:
            return f.read()

    def logger(self):
        lg = L.Logger(self.live, self.path("status"), SALT)
        self.addCleanup(lambda: lg.fh and lg.fh.close())
        return lg


class Glossary(Tmp):
    def run_glossary(self):
        self.put("salt", SALT)
        self.put("emotes.json", b"[]")
        argv = ["x", "--live", self.live, "--agg", self.path("agg"), "--salt-file", self.path("salt"),
                "--emotes", self.path("emotes.json"), "--state", self.path("state.json"),
                "--definitions", self.path("defs.json"), "--pending", self.path("pending.json"),
                "--out", self.out, "--dry-run"]
        with mock.patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
            G.main()
        return json.loads(self.get("out/glossary.json"))

    def trend_recs(self, word):
        t = int(NOW.timestamp() * 1000) - 3600_000
        return [rec(t + i, f"talker{i % 12}", f"behold {word} number") for i in range(40)]

    def put_today(self, recs):
        by = {}
        for r in recs:
            by.setdefault(dt.datetime.fromtimestamp(r["ts"] / 1000, UTC).strftime("%Y-%m-%d"), []).append(r)
        for d, rs in by.items():
            self.put(f"live/{d}.jsonl", jl(rs))

    def test_old_chatter_stays_filtered(self):  # finding 3
        self.put(f"live/{day(45)}.jsonl.gz", gzip.compress(jl([rec(noon_ms(day(45)), "Zorblatt", "hello")])))
        self.put_today(self.trend_recs("zorblatt") + self.trend_recs("quibbly"))
        g = self.run_glossary()
        self.assertIn("quibbly", {e["term"] for e in g["entries"]})  # the setup does trend
        self.assertNotIn("zorblatt", json.dumps(g).lower())
        self.assertNotIn("zorblatt", self.get("pending.json").decode().lower())
        # the raw day can go: the hash is kept, and no name is
        os.remove(self.path("live", day(45) + ".jsonl.gz"))
        self.assertNotIn("zorblatt", json.dumps(self.run_glossary()).lower())
        state = json.loads(self.get("state.json"))
        self.assertIn(G.h16(SALT, "zorblatt"), state["name_hashes"])
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{16}", h) for h in state["name_hashes"]))
        self.assertNotRegex(json.dumps({k: state[k] for k in ("name_hashes", "name_days")}).lower(), "zorblatt|talker")

    def test_other_forms_of_a_name_are_filtered(self):  # review: the possessive and the plural got through
        forms = ["zorblatt's", "zorblatts", "'zorblatt'", "zorblatt_", "_zorblatt's"]
        self.put(f"live/{day(45)}.jsonl.gz", gzip.compress(jl([rec(noon_ms(day(45)), "Zorblatt", "hello")])))
        self.put_today([r for w in forms + ["quibbly's"] for r in self.trend_recs(w)])
        g = self.run_glossary()
        self.assertIn("quibbly's", {e["term"] for e in g["entries"]})
        self.assertNotIn("zorblatt", json.dumps(g).lower())
        self.assertNotIn("zorblatt", self.get("pending.json").decode().lower())

    def test_recent_chatter_is_remembered_and_older_days_read_once(self):  # finding 3
        self.put(f"live/{day(45)}.jsonl", jl([rec(noon_ms(day(45)), "olda", "x")]))
        self.put(f"live/{day(5)}.jsonl", jl([rec(noon_ms(day(5)), "newb", "x")]))
        self.run_glossary()
        state = json.loads(self.get("state.json"))
        self.assertEqual(set(state["name_hashes"]), {G.h16(SALT, "olda"), G.h16(SALT, "newb")})
        self.assertEqual(state["name_days"], [day(45)])

    def test_damaged_old_day_is_retried(self):  # findings 3 and 1
        self.put(f"live/{day(45)}.jsonl.gz", cut_gz(many(day(45))))
        self.run_glossary()
        self.assertEqual(json.loads(self.get("state.json"))["name_days"], [])
        self.put(f"live/{day(45)}.jsonl.gz", gzip.compress(jl(many(day(45)) + [rec(noon_ms(day(45)), "tailend", "x")])))
        self.run_glossary()
        state = json.loads(self.get("state.json"))
        self.assertEqual(state["name_days"], [day(45)])
        self.assertIn(G.h16(SALT, "tailend"), state["name_hashes"])

    def test_repeats_count_once(self):  # finding 5
        d = day(2)
        recs = many(d, 50)
        self.put(f"live/{d}.jsonl.gz", gzip.compress(jl(recs + recs[:5])))
        self.put(f"live/{d}.jsonl", jl(recs))
        self.assertEqual(len(list(G.read_live(self.live, 0))), 50)


class Damaged(Tmp):  # finding 1
    def damaged_days(self):
        whole = gzip.compress(jl(many(day(3))))
        return {"cut": cut_gz(many(day(3))), "cut then appended": cut_gz(many(day(3))) + whole,
                "cut character": gzip.compress(jl(many(day(3)))) + gzip.compress(b'{"ts": 1, "text": "\xe2\x82')}

    def test_glossary_reader(self):
        for what, data in self.damaged_days().items():
            with self.subTest(what):
                self.put(f"live/{day(3)}.jsonl.gz", data)
                self.put(f"live/{day(2)}.jsonl", jl(many(day(2), 10)))
                got = list(G.read_live(self.live, 0))
                self.assertGreater(len(got), 100)
                self.assertEqual(sum(r["ts"] >= noon_ms(day(2)) for r in got), 10)

    def test_site_build(self):
        for what, data in self.damaged_days().items():
            with self.subTest(what):
                self.put(f"live/{day(3)}.jsonl.gz", data)
                self.put(f"live/{day(2)}.jsonl", jl(many(day(2), 10)))
                B.build_live(self.live, self.path("none"), self.out, set(), set(), SALT)
                rows = {r["day"]: r["messages"] for r in json.loads(self.get("out/live_days.json"))}
                self.assertGreater(rows[day(3)], 100)
                self.assertEqual(rows[day(2)], 10)
        self.assertIn("damaged day file " + day(3), self.err.getvalue())

    def test_logger_starts_and_repairs(self):
        recs = many(day(1))
        bad = cut_gz(recs) + gzip.compress(jl(recs))
        self.put(f"live/{day(1)}.jsonl.gz", bad)
        self.put(f"live/{day(1)}.jsonl", jl(recs))
        self.logger()
        with gzip.open(self.path("live", day(1) + ".jsonl.gz")) as f:
            self.assertTrue(f.read().endswith(jl(recs)))
        kept = [fn for fn in os.listdir(self.live) if ".damaged-" in fn]
        self.assertEqual([self.get("live/" + fn) for fn in kept], [bad])
        self.assertFalse(B.DAYFILE.match(kept[0]))

    def test_lines_already_in_the_gz_are_not_written_again(self):  # review
        d, recs = day(3), many(day(3))
        self.put(f"live/{d}.jsonl.gz", gzip.compress(jl(recs[:100])))
        self.put(f"live/{d}.jsonl", jl(recs))
        self.logger()
        self.assertEqual(gzip.decompress(self.get(f"live/{d}.jsonl.gz")), jl(recs))

    def test_failed_compress_leaves_the_gz_alone(self):
        first, second = many(day(1), 20), many(day(1), 40)[20:]
        good = gzip.compress(jl(first))
        self.put(f"live/{day(1)}.jsonl.gz", good)
        self.put(f"live/{day(1)}.jsonl", jl(second))
        with mock.patch.object(L.gzip.GzipFile, "write", side_effect=OSError("disk full")):
            self.logger()
        self.assertEqual(self.get(f"live/{day(1)}.jsonl.gz"), good)
        self.assertEqual(self.get(f"live/{day(1)}.jsonl"), jl(second))
        self.logger()  # next start finishes the job
        self.assertEqual(gzip.decompress(self.get(f"live/{day(1)}.jsonl.gz")), jl(first + second))
        self.assertEqual([f for f in os.listdir(self.live) if "jsonl" in f and f[:1] == "2"], [day(1) + ".jsonl.gz"])


class LoggerSeen(Tmp):  # finding 4
    def test_failed_write_is_replayed(self):
        lg = self.logger()
        ts = int(L.time.time() * 1000)
        lg.handle(msg_line(ts - 2, "ann", "one"))
        real, lg.fh = lg.fh, mock.Mock(write=mock.Mock(side_effect=OSError("full")))
        with self.assertRaises(OSError):
            lg.handle(msg_line(ts - 1, "ann", "two"))
        lg.fh = real
        lg.handle(history(msg_line(ts - 2, "ann", "one"), msg_line(ts - 1, "ann", "two")))
        lg.fh.close()
        texts = [json.loads(x)["text"] for fn in os.listdir(self.live) if fn.endswith(".jsonl") and fn[0] == "2"
                 for x in self.get("live/" + fn).splitlines()]
        self.assertEqual(texts, ["one", "two"])

    def test_locked_day_file_is_skipped_and_not_appended_twice(self):
        recs = many(day(1), 30)
        self.put(f"live/{day(1)}.jsonl", jl(recs))
        with mock.patch.object(L.os, "remove", side_effect=PermissionError("locked")):
            self.logger()
            self.logger()
        self.assertEqual(gzip.decompress(self.get(f"live/{day(1)}.jsonl.gz")), jl(recs))
        self.logger()
        self.assertFalse(os.path.exists(self.path("live", day(1) + ".jsonl")))

    def test_replay_of_yesterday_after_midnight(self):
        lg = self.logger()
        lg.handle(msg_line(noon_ms(day(1)), "ann", "late"))  # reopens yesterday's file; must not remove it while open
        lg.handle(msg_line(int(L.time.time() * 1000), "ann", "now"))
        self.assertEqual(json.loads(gzip.decompress(self.get(f"live/{day(1)}.jsonl.gz")))["text"], "late")

    def test_failed_open_is_tried_again(self):
        lg = self.logger()
        ts = int(L.time.time() * 1000)
        with mock.patch("builtins.open", side_effect=PermissionError("locked")), self.assertRaises(OSError):
            lg.handle(msg_line(ts, "ann", "one"))
        lg.handle(msg_line(ts, "ann", "one"))
        self.assertEqual(lg.session_msgs, 1)


class SiteBuild(Tmp):
    def build(self):
        meta = B.build_live(self.live, self.path("none"), self.out, set(), set(), SALT)
        return meta, json.loads(self.get("out/live_days.json"))

    def test_day_without_a_file_has_a_row(self):  # finding 8
        for ago in (5, 3):
            self.put(f"live/{day(ago)}.jsonl", jl(many(day(ago), 4)))
        _, rows = self.build()
        got = {r["day"]: (r["messages"], r["connected_minutes"]) for r in rows}
        self.assertEqual(got[day(4)], (0, 0))
        self.assertEqual(got[day(1)], (0, 0))
        self.assertEqual(rows[0]["day"], day(5))

    def test_seven_day_edges(self):  # finding 10
        oldest = int((NOW - dt.timedelta(days=7)).timestamp() * 1000) + 60_000
        for ago in range(8):
            ts = max(oldest, min(noon_ms(day(ago)), int(NOW.timestamp() * 1000)))
            self.put(f"live/{day(ago)}.jsonl", jl([rec(ts, "ann", f"m{ago}")]))
        self.build()
        self.assertEqual(json.loads(self.get("out/live_chatters.json"))[0]["days"], 7)
        hours = json.loads(self.get("out/live_hours.json"))
        self.assertTrue(hours[-1]["partial"])
        self.assertFalse(any(h["partial"] for h in hours[1:-1]))

    def test_dump_is_atomic(self):  # finding 7
        self.put("out/meta.json", b'{"a":1}')
        with mock.patch.object(B.json, "dump", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            B.dump(self.out, "meta.json", {"a": 2})
        self.assertEqual(self.get("out/meta.json"), b'{"a":1}')
        real, calls = os.replace, []

        def busy_once(*a):
            calls.append(a)
            if len(calls) == 1:
                raise PermissionError("open elsewhere")
            real(*a)
        with mock.patch.object(B.os, "replace", busy_once):
            B.dump(self.out, "meta.json", {"a": 2})
        self.assertEqual(json.loads(self.get("out/meta.json")), {"a": 2})

    def test_empty_meta_recovers(self):  # finding 7
        self.put("out/meta.json", b"")
        self.put("out/archive_channels.json", b'[{"messages": 5}, {"messages": 7}]')
        self.put("emotes.json", b"[]")
        self.put("glossary.csv", b"term\n")
        self.put("salt", SALT)
        argv = ["x", "--live", self.live, "--status", self.path("none"), "--emotes", self.path("emotes.json"),
                "--glossary", self.path("glossary.csv"), "--salt-file", self.path("salt"), "--out", self.out,
                "--skip-archive"]
        with mock.patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
            B.main()
        meta = json.loads(self.get("out/meta.json"))
        self.assertEqual((meta["archive_messages"], meta["archive_channels"]), (12, 2))


class ArchivePull(Tmp):  # finding 9
    DAY = "2026-08-18"

    def pull(self, pages):
        with mock.patch.object(P, "get_json", side_effect=[{"data": {"messages": p}} for p in pages]):
            return P.pull_day(self.DAY, self.out, SALT, 0)

    def page(self, hour, n):
        t = dt.datetime.fromisoformat(f"{self.DAY}T{hour:02d}:30:00+00:00")
        return [{"ts": t.isoformat(), "username": "ann", "text": "x", "searchAfter": int(t.timestamp() * 1000) - i}
                for i in range(n)]

    def done(self):
        return os.path.exists(self.path("out", self.DAY + ".jsonl.gz"))

    def test_empty_first_page_is_not_a_finished_day(self):
        with self.assertRaises(RuntimeError):
            self.pull([[]])
        self.assertFalse(self.done())

    def test_short_page_midday_resumes(self):
        with self.assertRaises(RuntimeError):
            self.pull([self.page(20, 100), self.page(15, 40)])
        self.assertFalse(self.done())
        self.assertEqual(self.pull([self.page(15, 100), self.page(0, 30)])[0], 230)
        self.assertTrue(self.done())

    def test_full_last_page_then_empty_finishes(self):
        self.assertEqual(self.pull([self.page(20, 100), self.page(0, 100), []])[0], 200)
        self.assertTrue(self.done())

    def test_main_goes_on_and_exits_nonzero(self):
        self.put("salt", SALT)
        self.put("out/emotes.json", b"[]")
        argv = ["x", "--out", self.out, "--pause", "0", "--salt-file", self.path("salt"),
                "--progress-dir", self.path("prog"), "--days", "2026-08-17", self.DAY]
        pages = [{"data": {"messages": p}} for p in ([], self.page(0, 30))]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(P, "status"), \
                mock.patch.object(P, "get_json", side_effect=pages), self.assertRaises(SystemExit) as e:
            P.main()
        self.assertEqual(e.exception.code, 1)
        self.assertTrue(self.done())


class Page(unittest.TestCase):  # finding 2
    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_old_meta_is_not_green(self):
        with open(os.path.join(ROOT, "site", "public", "app.js"), encoding="utf-8") as f:
            src = f.read()
        fn = re.search(r"  function loggerStatus\(.*?\n  }\n", src, re.S)
        self.assertIsNotNone(fn, "loggerStatus missing")
        js = fn.group(0) + """
          const now = Date.parse("2026-12-25T12:00:00Z"), m = (g, c) => loggerStatus({generated: g, logger_connected: c}, now);
          console.log(JSON.stringify([m("2026-12-25T11:50+00:00", true), m("2026-12-25T11:10+00:00", true),
                                      m("2026-12-25T11:50+00:00", false)]));"""
        r = subprocess.run([shutil.which("node"), "-e", js], capture_output=True, text=True, encoding="utf-8", check=True)
        fresh, old, off = json.loads(r.stdout)
        self.assertEqual((fresh["on"], old["on"], off["on"]), (True, False, False))
        self.assertIn("stale since", old["text"])
        self.assertIn("loggerStatus(meta, Date.now())", src)


def git_bash():
    b = shutil.which("bash")
    return b if b and "system32" not in b.lower() and "windowsapps" not in b.lower() else None  # those are WSL


@unittest.skipUnless(git_bash(), "needs bash")
class Publish(Tmp):  # finding 6
    def run_publish(self, transcripts_rc, changed):
        for d in ("dgg-chat-site/site/public/data", "dgg-chat-site-pages"):
            os.makedirs(self.path(*d.split("/")), exist_ok=True)
        self.put("dgg-chat-site/site/public/data/scorecard.json", b"[]")
        for fn in ("app.js", "style.css", "index.html", "transcripts.js", "transcripts.html"):
            self.put("dgg-chat-site-pages/" + fn, b"x\n")
        with open(os.path.join(ROOT, "ops", "publish_site.sh"), "rb") as f:
            self.put("p.sh", f.read().replace(b"\r\n", b"\n"))
        stubs = f"""rsync() {{ :; }}
python3() {{ case "$*" in *build_transcripts*) return {transcripts_rc};; esac; }}
git() {{ case "$1" in diff) return {int(changed)};; push) echo PUSHED;; esac; }}
export -f rsync python3 git; bash ./p.sh"""
        return subprocess.run([git_bash(), "-c", stubs], cwd=self.root, capture_output=True, text=True,
                              env=dict(os.environ, HOME=self.root.replace("\\", "/")))

    def test_transcripts_failure_fails_the_job_after_the_push(self):
        r = self.run_publish(1, True)
        self.assertIn("PUSHED", r.stdout, r.stderr)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.run_publish(1, False).returncode, 1)

    def test_clean_run_exits_zero(self):
        for changed in (True, False):
            r = self.run_publish(0, changed)
            self.assertEqual((r.returncode, "PUSHED" in r.stdout), (0, changed), r.stderr)


if __name__ == "__main__":
    unittest.main()

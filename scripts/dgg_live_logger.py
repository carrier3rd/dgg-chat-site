#!/usr/bin/env python3
"""Live destiny.gg chat logger (read-only; approved by Cake, Nov 2 2026).

Connects anonymously to wss://chat.destiny.gg/ws (no token needed for reading; checked Nov 2 2026) and writes
every chat message to one JSON-lines file per UTC day. It never sends chat messages.

Nicks: since Nov 5 2026 (the owner's decision) the raw DGG nick is stored as "nick", next to the hash "u"
(HMAC-SHA256 with the local laptop salt, first 16 hex chars). The hash is the same scheme as orl_aggregate.py
and dgg_chat_pull.py, so live, archive and RustleSearch records still line up by "u".
Kept per message: ts (ms), u (hash), nick, text, sub (subscription tier or null), flags (roles + features, e.g. bot,
moderator, used to drop bots later). Nothing else from the user object is stored.

Files in --out:
  YYYY-MM-DD.jsonl         today's messages (plain text while the day is open)
  YYYY-MM-DD.jsonl.gz      finished days, compressed at rollover
  YYYY-MM-DD.jsonl.gz.damaged-<epoch>  untouched copy of a .gz that no longer read cleanly when more was added to it
  sessions.jsonl           one line per connection: start, end, reason  -> gaps are the time between sessions
  session_open.json        the open connection: start + last_alive, rewritten every HEARTBEAT_S seconds. A process
                           killed without running `finally` (TerminateProcess on Windows) leaves it behind; the next
                           start turns it into a sessions.jsonl line ending at last_alive, reason "killed".
  daily_counts.json        per day: messages, and counts of other event types (JOIN, QUIT, MUTE, BAN, BROADCAST...)
  status.json              live status for the page in --status-dir

Run under systemd --user with Restart=always (see the unit text at the bottom of this file).
Needs: pip install websockets
"""
import argparse
import asyncio
import collections
import datetime as dt
import gzip
import hashlib
import hmac
import json
import os
import shutil
import signal
import sys
import time
import zlib

try:
    import websockets
except ImportError:
    sys.exit("pip install websockets")

URL = "wss://chat.destiny.gg/ws"
HEADERS = {"Origin": "https://www.destiny.gg", "User-Agent": "socialscope-logger/0.1 (read-only research logger)"}


def utc_day(ms=None):
    t = dt.datetime.fromtimestamp((ms / 1000) if ms else time.time(), dt.timezone.utc)
    return t.strftime("%Y-%m-%d")


class Logger:
    def __init__(self, out, status_dir, salt):
        self.out, self.status_dir, self.salt = out, status_dir, salt
        os.makedirs(out, exist_ok=True)
        os.makedirs(status_dir, exist_ok=True)
        self.day = None
        self.fh = None
        self.seen = collections.deque(maxlen=20000)
        self.seen_set = set()
        self.counts = self._load_json(os.path.join(out, "daily_counts.json"), {})
        self.per_min = collections.Counter()  # minute epoch -> messages, last ~3 hours
        self.connected_since = None
        self.session_msgs = 0
        self.last_msg_ms = None
        self.last_status = 0
        self.last_heartbeat = 0
        # Dec 21 2026 (regent A9): a restart re-logged the HISTORY backlog sent on connect, because `seen` started
        # empty (86 exact duplicates on Nov 26). Seed it from the last lines already on disk, before compressing.
        self._seed_seen()
        self._close_orphan_session()
        self._compress_old_days()

    def _seed_seen(self):
        today = utc_day()
        yday = utc_day((time.time() - 86400) * 1000)
        keys = []
        for d in (yday, today):
            for suffix in (".jsonl.gz", ".jsonl"):
                p = os.path.join(self.out, d + suffix)
                if not os.path.exists(p):
                    continue
                op = gzip.open if suffix.endswith(".gz") else open
                try:
                    with op(p, "rt", encoding="utf-8", errors="replace") as f:
                        for line in f:
                            try:
                                r = json.loads(line)
                                keys.append((r["ts"], r.get("nick") or "", r.get("text", "")))
                            except Exception:
                                continue
                            if len(keys) > 2 * self.seen.maxlen:
                                del keys[:self.seen.maxlen]
                except (OSError, EOFError, zlib.error):  # a gz member cut short by a kill still yields the lines before it
                    pass
        for k in keys[-self.seen.maxlen:]:
            if k not in self.seen_set:
                self.seen.append(k)
                self.seen_set.add(k)

    def _close_orphan_session(self):
        # Dec 21 2026 (regent A6): a killed process never wrote its sessions.jsonl line, so its whole connection
        # vanished from public Coverage. Recover it from the heartbeat file it left.
        p = os.path.join(self.out, "session_open.json")
        o = self._load_json(p, None)
        if isinstance(o, dict) and o.get("start") and o.get("last_alive"):
            self.session_log(o["start"], o["last_alive"], "killed")
        self._remove_quietly(p)

    @staticmethod
    def _remove_quietly(path):
        # Windows: os.remove raises PermissionError while a site build has the file open. Never let that crash the
        # logger; a leftover session_open.json only adds a "killed" line that the build's span merge absorbs.
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            print(f"could not remove {path}: {e}", file=sys.stderr)

    def heartbeat(self, force=False):
        now = time.time()
        if self.connected_since is None or (not force and now - self.last_heartbeat < HEARTBEAT_S):
            return
        self.last_heartbeat = now
        self._atomic_json(os.path.join(self.out, "session_open.json"), {
            "start": self.connected_since,
            "last_alive": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})

    @staticmethod
    def _load_json(path, default):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default

    def _atomic_json(self, path, obj):
        # Dec 21 2026: on Windows os.replace raises PermissionError while another process (a site build, a second
        # logger) has the target open. Nov 27 that error escaped into run(), dropped the connection, and every
        # reconnect replayed HISTORY. Status files are not worth a connection: retry briefly, then skip this write.
        tmp = path + ".tmp"
        for attempt in range(3):
            try:
                with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                    json.dump(obj, f)
                os.replace(tmp, path)
                return True
            except PermissionError:
                time.sleep(0.1)
        print(f"skipped write of {path}: PermissionError", file=sys.stderr)
        return False

    def _compress_old_days(self):
        today = utc_day()
        for fn in os.listdir(self.out):
            # self.day: a HISTORY replay after midnight reopens yesterday's file, which must not be removed while open.
            if fn.endswith(".jsonl") and fn[:10] not in (today, self.day) and fn[:4].isdigit():
                src = os.path.join(self.out, fn)
                try:
                    self._compress(src)
                except OSError as e:  # locked by a build (Windows), disk full: the .jsonl stays for the next pass
                    print(f"could not compress {fn}: {type(e).__name__}", file=sys.stderr)
                    self._remove_quietly(src + ".gz.tmp")

    def _compress(self, src):
        # Dec 25 2026: this appended to the .gz in place, so a kill midway left a cut member that broke both builds and
        # the next start, and a locked .jsonl was appended again on every retry. Now the whole .gz is written beside
        # the old one and swapped in, and a .jsonl whose lines are already in the .gz is only removed.
        gz = src + ".gz"
        old, damaged = self._read_gz(gz) if os.path.exists(gz) else (b"", False)
        with open(src, "rb") as f:
            data = f.read()
        if damaged or not os.path.exists(gz) or not old.endswith(data):
            if old and not old.endswith(b"\n"):
                old += b"\n"
            have = set(old.splitlines())   # an earlier try may have brought part of this file over already
            data = b"".join(x for x in data.splitlines(keepends=True) if x.rstrip(b"\r\n") not in have)
            with open(gz + ".tmp", "wb") as f:
                with gzip.GzipFile(filename="", fileobj=f, mode="wb") as b:
                    b.write(old + data)
                f.flush()
                os.fsync(f.fileno())
            if damaged:  # keep the bytes that could not be read
                shutil.copyfile(gz, f"{gz}.damaged-{int(time.time())}")
            os.replace(gz + ".tmp", gz)
        os.remove(src)

    @staticmethod
    def _read_gz(path):
        """(bytes, damaged): everything readable before the first damage."""
        out = bytearray()
        with open(path, "rb") as raw, gzip.GzipFile(fileobj=raw) as f:
            try:
                while chunk := f.read1(65536):
                    out += chunk
            except (gzip.BadGzipFile, EOFError, zlib.error):
                return bytes(out), True
        return bytes(out), False

    def _rollover(self, day):
        if self.fh:
            self.fh.close()
            self.fh = None
        self.day = None  # stays None if the open fails, so the next message tries again
        self.fh = open(os.path.join(self.out, f"{day}.jsonl"), "a", buffering=1, encoding="utf-8", newline="\n")
        self.day = day
        self._compress_old_days()

    def hash(self, nick):
        return hmac.new(self.salt, nick.lower().encode(), hashlib.sha256).hexdigest()[:16]

    def count(self, day, kind):
        d = self.counts.setdefault(day, {})
        d[kind] = d.get(kind, 0) + 1

    def msg(self, j):
        # "id" in a DGG MSG is the sender's account id, not a message id, so it can't be the dedup key.
        # A HISTORY replay repeats messages exactly, so (timestamp, nick, text) identifies a message.
        ts = j.get("timestamp") or int(time.time() * 1000)
        key = (ts, j.get("nick") or "", j.get("data", ""))  # same form as stored, so _seed_seen keys match
        if key in self.seen_set:
            return
        day = utc_day(ts)
        if day != self.day:
            self._rollover(day)
        sub = j.get("subscription")
        rec = {
            "ts": ts,
            "u": self.hash(j.get("nick") or ""),
            "nick": j.get("nick") or "",  # stored raw since Nov 5 2026 (the owner's decision); "u" kept for joins
            "text": j.get("data", ""),
            "sub": (sub or {}).get("tier") if isinstance(sub, dict) else sub,
            "flags": sorted(set((j.get("roles") or []) + (j.get("features") or []))),
        }
        self.fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        # Dec 25 2026: marked seen only once written; before, a failed write made the HISTORY replay skip the message.
        if len(self.seen) == self.seen.maxlen:
            self.seen_set.discard(self.seen[0])
        self.seen.append(key)
        self.seen_set.add(key)
        self.count(day, "MSG")
        self.per_min[ts // 60000] += 1
        self.session_msgs += 1
        self.last_msg_ms = ts

    def handle(self, raw):
        sp = raw.find(" ")
        kind, body = (raw[:sp], raw[sp + 1:]) if sp > 0 else (raw, "")
        if kind == "MSG":
            try:
                self.msg(json.loads(body))
            except json.JSONDecodeError:
                pass
        elif kind == "HISTORY":
            # Recent backlog sent on connect; fills short gaps. Entries are raw "MSG {...}" lines.
            try:
                for line in json.loads(body):
                    if isinstance(line, str) and line.startswith("MSG "):
                        self.handle(line)
            except Exception:
                pass
        else:
            self.count(utc_day(), kind)  # counts only; no nicks or reasons stored

    def status(self, force=False):
        now = time.time()
        if not force and now - self.last_status < 5:
            return
        self.last_status = now
        cutoff = int(now // 60) - 180
        for k in [k for k in self.per_min if k < cutoff]:
            del self.per_min[k]
        sessions = self._recent_sessions()
        self._atomic_json(os.path.join(self.status_dir, "status.json"), {
            "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "connected": self.connected_since is not None,
            "connected_since": self.connected_since,
            "today": utc_day(),
            "msgs_today": self.counts.get(utc_day(), {}).get("MSG", 0),
            "session_msgs": self.session_msgs,
            "last_msg": dt.datetime.fromtimestamp(self.last_msg_ms / 1000, dt.timezone.utc).isoformat(timespec="seconds")
            if self.last_msg_ms else None,
            "per_minute": [[k * 60, self.per_min.get(k, 0)] for k in range(cutoff, int(now // 60) + 1)],
            "days": {d: c.get("MSG", 0) for d, c in sorted(self.counts.items())[-14:]},
            "recent_sessions": sessions,
        })
        self._atomic_json(os.path.join(self.out, "daily_counts.json"), self.counts)

    def _recent_sessions(self):
        path = os.path.join(self.out, "sessions.jsonl")
        try:
            with open(path, encoding="utf-8") as f:
                return [json.loads(l) for l in f.readlines()[-8:]]
        except Exception:
            return []

    def session_log(self, start, end, reason):
        with open(os.path.join(self.out, "sessions.jsonl"), "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"start": start, "end": end, "reason": reason}) + "\n")

    def session_closed(self, start, end, reason):
        self.session_log(start, end, reason)
        p = os.path.join(self.out, "session_open.json")
        self._remove_quietly(p)


HEARTBEAT_S = 60  # session_open.json refresh; a kill loses at most this much Coverage
IDLE_S = 300  # DGG chat is never quiet this long; quietest minutes logged so far still have a few messages


class Stalled(Exception):
    pass


async def run(lg):
    delay = 5
    while True:
        start = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        reason = "closed"
        try:
            # ping_interval=None: chat.destiny.gg does not answer websocket pings, so library keepalives closed
            # every connection after 60 s (Nov 2 2026). Real network drops still raise and reconnect below.
            try:  # websockets >= 14 uses additional_headers; older versions use extra_headers
                conn = websockets.connect(URL, additional_headers=HEADERS, ping_interval=None,
                                          max_size=2**22)
            except TypeError:
                conn = websockets.connect(URL, extra_headers=HEADERS, ping_interval=None,
                                          max_size=2**22)
            async with conn as ws:
                lg.connected_since = start
                lg.session_msgs = 0
                lg.status(force=True)
                lg.heartbeat(force=True)
                delay = 5
                # Nov 11 2026: a connection opened Nov 10 06:01 EST went silent at 06:20 without ever closing, and
                # `async for raw in ws` waited 13 hours (no pings to notice, see above). Now a connection with no
                # message for IDLE_S seconds is dropped as "Stalled" and reopened by the loop below.
                while True:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), IDLE_S)
                    except asyncio.TimeoutError:
                        raise Stalled(f"no message for {IDLE_S} s") from None
                    lg.handle(raw if isinstance(raw, str) else raw.decode("utf-8", "replace"))
                    lg.status()
                    lg.heartbeat()
        except asyncio.CancelledError:
            reason = "stopped"
            raise
        except Exception as e:
            reason = type(e).__name__
        finally:
            end = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            if lg.connected_since:
                lg.session_closed(lg.connected_since, end, reason)
            lg.connected_since = None
            lg.status(force=True)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 300)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.expanduser("~/socialscope_data/dgg_live"))
    ap.add_argument("--status-dir", default=os.path.expanduser("~/socialscope_data/dgg_live_status"))
    ap.add_argument("--salt-file", required=True)
    args = ap.parse_args()
    with open(os.path.expanduser(args.salt_file)) as f:
        salt = f.read().strip().encode()
    lg = Logger(args.out, args.status_dir, salt)
    loop = asyncio.new_event_loop()
    task = loop.create_task(run(lg))
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, task.cancel)
        except NotImplementedError:   # Windows (moved to the PC Nov 26 2026): Ctrl-C still stops it via KeyboardInterrupt
            pass
    try:
        loop.run_until_complete(task)
    except asyncio.CancelledError:
        pass
    finally:
        if lg.fh:
            lg.fh.close()
        lg.status(force=True)


if __name__ == "__main__":
    main()

# systemd --user unit (~/.config/systemd/user/dgg-live.service):
# [Unit]
# Description=destiny.gg read-only chat logger (socialscope)
# After=network-online.target
# [Service]
# ExecStart=/usr/bin/python3 /home/probs/dgg-chat-site/scripts/dgg_live_logger.py --salt-file /home/probs/socialscope/.socialscope_salt
# Restart=always
# RestartSec=10
# [Install]
# WantedBy=default.target
#
# then: systemctl --user daemon-reload && systemctl --user enable --now dgg-live && loginctl enable-linger $USER

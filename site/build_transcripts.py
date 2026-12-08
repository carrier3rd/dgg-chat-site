#!/usr/bin/env python3
"""Build the Transcripts tab's data: a searchable SQLite file served in pieces, plus an episode list.

Added Dec 8 2026. Input is the Destiny podcast archive's analysis database (one row per transcript turn, speakers
named by voice match) and the podcast feed's episode list; both are copied to --src by the machine that transcribes.

  python3 build_transcripts.py --out <site>/data/transcripts [--src DIR] [--if-changed]

--src (default ~/socialscope_data/destiny_transcripts) must hold analysis.db and episodes.json. If they are missing the
script does nothing and exits 0, so the 15-minute site job never fails because of it. --if-changed skips the build
when the inputs' size and modification time match the last build.

Output, all public:
  current.json               {"version": ..., "stamp": ..., "built": ..., totals}; the page reads it uncached
  v<version>/episodes.json   one entry per episode: title, date, length, podcast audio link, top speakers
  v<version>/config.json     sql.js-httpvfs settings for the database pieces
  v<version>/search.db.NNN   the database in 10 MB pieces (GitHub refuses files over 100 MB)
Each build writes a new v<version> folder and then removes the old one, so a reader never mixes pieces of two
builds (Pages caches files for about 10 minutes). Audio is never copied: the page plays the podcast feed's own file.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import sqlite3
import sys

PAGE = 4096
PIECE = 10 * 1024 * 1024


def stamp_of(src):
    parts = []
    for name in ("analysis.db", "episodes.json"):
        st = os.stat(os.path.join(src, name))
        parts.append(f"{name}:{st.st_size}:{st.st_mtime_ns}")
    return "|".join(parts)


def speaker_name(sp):
    """Per-episode diarization labels (Unknown_3, SPEAKER_01) are not people: show them as unnamed."""
    if not sp or sp.startswith("Unknown") or sp.startswith("SPEAKER"):
        return None
    return sp


def build(src, tmp):
    """Write search.db and episodes.json into tmp. Returns totals for current.json."""
    feed = json.load(open(os.path.join(src, "episodes.json"), encoding="utf-8"))
    url_by_ep = {}
    for e in feed:
        stem = os.path.splitext(e.get("file") or "")[0]
        if stem and e.get("url"):
            url_by_ep[stem] = e["url"]

    s = sqlite3.connect(f"file:{os.path.join(src, 'analysis.db')}?mode=ro", uri=True)
    dbp = os.path.join(tmp, "search.db")
    d = sqlite3.connect(dbp)
    d.execute(f"PRAGMA page_size={PAGE}")
    d.execute("PRAGMA journal_mode=DELETE")
    d.executescript("""
    CREATE TABLE eps(id INTEGER PRIMARY KEY, ep TEXT UNIQUE, title TEXT, date TEXT);
    CREATE TABLE turns(id INTEGER PRIMARY KEY, ep INTEGER, start INTEGER, speaker TEXT, text TEXT);
    CREATE VIRTUAL TABLE turns_fts USING fts5(text, content='turns', content_rowid='id',
                                              tokenize='porter unicode61');
    """)
    eps = s.execute("SELECT ep, pub_date, orig_date, rerun, title, duration_s FROM episodes "
                    "ORDER BY pub_date, ep").fetchall()
    out_eps = []
    n_turns = 0
    talk_total = 0.0
    for i, (ep, pub, orig, rerun, title, dur) in enumerate(eps, 1):
        d.execute("INSERT INTO eps VALUES(?,?,?,?)", (i, ep, title, pub))
        rows = s.execute("SELECT start, speaker, text FROM turns WHERE ep=? ORDER BY start", (ep,)).fetchall()
        if not rows:
            continue
        d.executemany("INSERT INTO turns(ep,start,speaker,text) VALUES(?,?,?,?)",
                      [(i, int(st), speaker_name(sp), tx) for st, sp, tx in rows if (tx or "").strip()])
        n_turns += len(rows)
        talk = s.execute("SELECT speaker, seconds FROM talk WHERE ep=? ORDER BY seconds DESC", (ep,)).fetchall()
        tot = sum(sec for _, sec in talk) or 1.0
        talk_total += tot
        named = [[sp, round(sec)] for sp, sec in talk if speaker_name(sp)]
        out_eps.append({"id": i, "ep": ep, "title": title, "date": pub, "orig_date": orig, "rerun": bool(rerun),
                        "dur": dur or int(rows[-1][0]), "url": url_by_ep.get(ep),
                        "speakers": named[:6], "named_share": round(sum(x[1] for x in named) / tot, 3)})
    d.execute("INSERT INTO turns_fts(rowid, text) SELECT id, text FROM turns")
    d.executescript("""
    CREATE INDEX turn_ep ON turns(ep, start);
    INSERT INTO turns_fts(turns_fts) VALUES('optimize');
    """)
    d.commit()
    d.execute("VACUUM")
    d.close()
    s.close()

    speakers = {}
    for e in out_eps:
        for sp, sec in e["speakers"]:
            speakers[sp] = speakers.get(sp, 0) + sec
    with open(os.path.join(tmp, "episodes.json"), "w", encoding="utf-8") as f:
        json.dump({"episodes": out_eps,
                   "speakers": sorted(([k, v] for k, v in speakers.items()), key=lambda x: -x[1])},
                  f, ensure_ascii=False, separators=(",", ":"))

    size = os.path.getsize(dbp)
    h = hashlib.sha256()
    n = 0
    with open(dbp, "rb") as f:
        while True:
            chunk = f.read(PIECE)
            if not chunk:
                break
            h.update(chunk)
            with open(os.path.join(tmp, f"search.db.{n:03d}"), "wb") as o:
                o.write(chunk)
            n += 1
    os.remove(dbp)
    with open(os.path.join(tmp, "config.json"), "w", encoding="utf-8") as f:
        json.dump({"serverMode": "chunked", "requestChunkSize": PAGE, "databaseLengthBytes": size,
                   "serverChunkSize": PIECE, "urlPrefix": "search.db.", "suffixLength": 3}, f)
    return {"episodes": len(out_eps), "turns": n_turns, "hours": round(talk_total / 3600, 1),
            "first": out_eps[0]["date"] if out_eps else None, "last": out_eps[-1]["date"] if out_eps else None,
            "db_bytes": size, "pieces": n, "sha": h.hexdigest()[:12]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=os.path.expanduser("~/socialscope_data/destiny_transcripts"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--if-changed", action="store_true")
    a = ap.parse_args()
    if not all(os.path.exists(os.path.join(a.src, n)) for n in ("analysis.db", "episodes.json")):
        print(f"transcripts: no input in {a.src}, nothing to do")
        return 0
    stamp = stamp_of(a.src)
    cur_path = os.path.join(a.out, "current.json")
    old = None
    if os.path.exists(cur_path):
        try:
            old = json.load(open(cur_path, encoding="utf-8"))
        except ValueError:
            old = None
    if a.if_changed and old and old.get("stamp") == stamp:
        print("transcripts: unchanged")
        return 0
    os.makedirs(a.out, exist_ok=True)
    # Built next to the input, not in the site folder, so a failed build can never be committed by the site job.
    tmp = os.path.join(a.src, "building.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    try:
        totals = build(a.src, tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    version = totals["sha"]
    final = os.path.join(a.out, "v" + version)
    shutil.rmtree(final, ignore_errors=True)
    shutil.move(tmp, final)
    cur = dict(totals, version=version, stamp=stamp,
               built=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"))
    with open(cur_path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(cur, f)
    os.replace(cur_path + ".tmp", cur_path)
    for name in os.listdir(a.out):
        if name.startswith("v") and name != "v" + version and os.path.isdir(os.path.join(a.out, name)):
            shutil.rmtree(os.path.join(a.out, name), ignore_errors=True)
    print(f"transcripts: built v{version}: {totals['episodes']} episodes, {totals['turns']} turns, "
          f"{totals['db_bytes'] / 1e6:.0f} MB in {totals['pieces']} pieces")
    return 0


if __name__ == "__main__":
    sys.exit(main())

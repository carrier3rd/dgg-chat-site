"""Week analysis of DGG chat and how chat lines up with what Destiny talks about on stream.

Written for decree O28 (Dec 21 2026). Descriptive analysis (owner ruling Dec 21: no predictions file).

Unit: chat messages (not chatters), per minute, Eastern time (EST, UTC-5, all of December).
Chatters appear only as the hash `u`, counts only. No chat message text is written out.

Usage:
  python scripts/week_chat_vs_stream.py --chat DIR --transcripts DIR --catchup FILE --out DIR
DIR for --chat holds the dgg-live day files (YYYY-MM-DD.jsonl or .jsonl.gz, UTC days).
Writes results.json and week_volume.svg into --out. Reads only; standard library only.
"""
import argparse
import collections
import datetime as dt
import glob
import gzip
import json
import math
import os
import re
import statistics

EST = dt.timezone(dt.timedelta(hours=-5))
WORD = re.compile(r"[a-z][a-z']+")
STOP = set("""
a about above after again against all also am an and any are aren't as at be because been before being below
between both but by can can't cannot could couldn't did didn't do does doesn't doing don't down during each few
for from further get gets getting got had hadn't has hasn't have haven't having he he'd he'll he's her here here's
hers herself him himself his how how's i i'd i'll i'm i've if in into is isn't it it's its itself just let's like
me more most mustn't my myself no nor not now of off on once only or other ought our ours ourselves out over own
really right same say said says shan't she she'd she'll she's should shouldn't so some such than that that's the
their theirs them themselves then there there's these they they'd they'll they're they've this those through to too
under until up very was wasn't we we'd we'll we're we've were weren't what what's when when's where where's which
while who who's whom why why's will with won't would wouldn't yeah yes you you'd you'll you're you've your yours
yourself yourselves okay ok oh um uh gonna wanna gotta thing things think know going go want mean kind sort
actually literally probably maybe something anything everything nothing guy guys people one two lot way well even
still back look see make made take come came good bad sure need much many every thats dont im youre cant didnt
doesnt isnt ive ill hes shes theyre whats lol lmao yo bro dude shit fuck fucking
""".split())

BLOCK = 120          # seconds per TextTiling block
WIN = 3              # blocks on each side of a gap
MIN_SEG_BLOCKS = 3   # 6 minutes
TOPK = 10
SHIFTS = (-3600, -2700, -1800, 1800, 2700, 3600)
NGRAM = 5


def toks(s):
    return WORD.findall(s.lower())


def content(ws):
    return [w for w in ws if w not in STOP and len(w) >= 3]


def load_chat(d):
    seen = set()
    out = []
    dups = 0
    nicks = collections.Counter()
    for f in sorted(glob.glob(os.path.join(d, "*.jsonl*"))):
        op = gzip.open if f.endswith(".gz") else open
        with op(f, "rt", encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                k = (r["ts"], r["u"], r["text"])
                if k in seen:
                    dups += 1
                    continue
                seen.add(k)
                out.append((r["ts"] / 1000.0, r["u"], r["text"]))
                nicks[(r.get("nick") or "").lower()] += 1
    out.sort()
    return out, dups, nicks


def hour_averages(times):
    """Average messages per ET hour-of-day, each hour divided by the number of days that hour has data.
    Fixed Dec 21 (O28 review): it divided every hour by the total day count, so hours missing on the last,
    partial day (8 PM-midnight Dec 21) were undercounted by 1/8."""
    hod = collections.Counter()
    days = collections.defaultdict(set)
    for t in times:
        d = et(t)
        hod[d.hour] += 1
        days[d.hour].add(d.date())
    return {h: round(hod[h] / len(days[h])) if days[h] else 0 for h in range(24)}


# Chat handles named in transcripts or chat are not published in word lists (privacy rule: chatters only as hashes).
# A word counts as a handle if a chatter with >= HANDLE_MIN_MSGS messages this week used it as a nick and it is not a
# common word (in >= COMMON_DF of the podcast transcripts), or if it is in REVIEWER_HANDLES (flagged by the Dec 21
# second reader). KEEP_NAMES are public figures that are also nicks here.
HANDLE_MIN_MSGS = 20
COMMON_DF = 0.02
REVIEWER_HANDLES = {"mrmouton", "darius", "radiant", "prsek", "emmia", "aristortle", "clattering"}
KEEP_NAMES = {"destiny"}


def common_vocab(vdir, cache):
    if cache and os.path.exists(cache):
        return set(json.load(open(cache, encoding="utf-8")))
    files = [f for f in glob.glob(os.path.join(vdir, "*.json"))]
    df = collections.Counter()
    for f in files:
        try:
            d = json.load(open(f, encoding="utf-8"))
        except (ValueError, OSError):
            continue
        ws = set()
        for seg in d.get("segments", []):
            ws.update(toks(seg.get("text", "")))
        df.update(ws)
    voc = sorted(w for w, c in df.items() if c >= COMMON_DF * len(files))
    if cache:
        json.dump(voc, open(cache, "w", encoding="utf-8"))
    return set(voc)


def is_handle(w, nicks, common):
    if w in KEEP_NAMES:
        return False
    if w in REVIEWER_HANDLES:
        return True
    return nicks.get(w, 0) >= HANDLE_MIN_MSGS and w not in common


def uuid_start(hexid):
    """UUIDv7: first 48 bits are Unix ms. With only 8 hex digits the low 16 bits are missing (+-65 s)."""
    h = hexid.replace("-", "")
    if len(h) >= 12:
        return int(h[:12], 16) / 1000.0
    return (int(h[:8], 16) << 16) / 1000.0 + 32.768


def load_streams(tdir, catchup):
    full = {}
    if catchup and os.path.exists(catchup):
        for line in open(catchup, encoding="utf-8"):
            p = line.split()
            if len(p) >= 2:
                full[p[1]] = p[0]
    streams = []
    for f in sorted(glob.glob(os.path.join(tdir, "stream_*.json"))):
        name = os.path.basename(f)[:-5]
        hexid = full.get(name, name.rsplit("-", 1)[1])
        d = json.load(open(f, encoding="utf-8"))
        segs = d["segments"]
        streams.append({"name": name, "start": uuid_start(hexid), "uuid_exact": name in full,
                        "dur": segs[-1]["end"], "segs": segs})
    return streams


def et(t):
    return dt.datetime.fromtimestamp(t, EST)


# ---------------- clock check ----------------
def clock_check(stream, chat_idx_by_min):
    """Exact NGRAM-word matches between transcript speech and chat messages within +-300 s."""
    s0 = stream["start"]
    offsets = []
    for seg in stream["segs"]:
        words = seg.get("words") or []
        wl = [(w.get("start"), toks(w.get("word", ""))) for w in words]
        flat = [(t, x) for t, xs in wl for x in xs if t is not None]
        if len(flat) < NGRAM:
            continue
        grams = {}
        for i in range(len(flat) - NGRAM + 1):
            g = tuple(x for _, x in flat[i:i + NGRAM])
            grams.setdefault(g, flat[i][0])
        if not grams:
            continue
        tmid = s0 + seg["start"]
        cands = []
        for m in range(int((tmid - 300) // 60), int((tmid + 300) // 60) + 1):
            cands.extend(chat_idx_by_min.get(m, ()))
        for (ts, grs) in cands:
            hit = grs & grams.keys()
            if hit:
                # Fixed Dec 21: next(iter(hit)) picked a random gram (str hash seed), so p25/p75 moved run to run.
                g = min(hit, key=lambda x: grams[x])
                speech = s0 + grams[g]
                if abs(speech - ts) <= 300:
                    offsets.append((speech - ts, g))
    return offsets


# ---------------- segmentation ----------------
def blocks_of(stream):
    n = int(stream["dur"] // BLOCK) + 1
    bw = [collections.Counter() for _ in range(n)]
    bspk = [collections.Counter() for _ in range(n)]
    for seg in stream["segs"]:
        b = min(int(seg["start"] // BLOCK), n - 1)
        bw[b].update(content(toks(seg.get("text", ""))))
        spk = seg.get("speaker") or "?"
        bspk[b]["destiny" if spk == "Destiny" else "other"] += seg["end"] - seg["start"]
    return bw, bspk


def cos(a, b):
    num = sum(v * b.get(k, 0) for k, v in a.items())
    da = math.sqrt(sum(v * v for v in a.values()))
    db = math.sqrt(sum(v * v for v in b.values()))
    return num / (da * db) if da and db else 0.0


def segment(bw, idf):
    n = len(bw)
    tf = [{w: c * idf.get(w, 0) for w, c in b.items()} for b in bw]
    sims = {}
    for g in range(WIN, n - WIN + 1):
        L = collections.Counter()
        R = collections.Counter()
        for b in tf[g - WIN:g]:
            L.update(b)
        for b in tf[g:g + WIN]:
            R.update(b)
        sims[g] = cos(L, R)
    if not sims:
        return [(0, n)]
    q25 = sorted(sims.values())[len(sims) // 4]
    cuts = []
    for g, s in sims.items():
        if s < q25 and s <= sims.get(g - 1, 9) and s <= sims.get(g + 1, 9):
            if not cuts or g - cuts[-1] >= MIN_SEG_BLOCKS:
                cuts.append(g)
    bounds = [0] + cuts + [n]
    segs = []
    for a, b in zip(bounds, bounds[1:]):
        if segs and b - a < MIN_SEG_BLOCKS:
            segs[-1] = (segs[-1][0], b)
        else:
            segs.append((a, b))
    return segs


def pearson(x, y):
    n = len(x)
    if n < 3:
        return None
    mx, my = sum(x) / n, sum(y) / n
    sx = math.sqrt(sum((a - mx) ** 2 for a in x))
    sy = math.sqrt(sum((b - my) ** 2 for b in y))
    if not sx or not sy:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chat", required=True)
    ap.add_argument("--transcripts", required=True)
    ap.add_argument("--catchup")
    ap.add_argument("--glossary")
    ap.add_argument("--emotes")
    ap.add_argument("--week-start", default="2026-12-14")
    ap.add_argument("--vocab-dir", help="podcast transcripts, for the common-word list used by the handle filter")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    R = {}

    chat, dups, nicks = load_chat(a.chat)
    common = common_vocab(a.vocab_dir, os.path.join(a.out, "common_vocab.json")) if a.vocab_dir else set()
    R["handles_masked"] = 0

    def mask(w):
        if is_handle(w, nicks, common):
            R["handles_masked"] += 1
            return "[chatter handle]"
        return w
    w0 = dt.datetime.fromisoformat(a.week_start).replace(tzinfo=EST).timestamp()
    chat = [c for c in chat if c[0] >= w0]
    R["messages"] = len(chat)
    R["dups_dropped"] = dups
    R["first_et"] = et(chat[0][0]).isoformat()
    R["last_et"] = et(chat[-1][0]).isoformat()
    per_min = collections.Counter(int(t // 60) for t, _, _ in chat)
    m_lo, m_hi = min(per_min), max(per_min)
    R["zero_minutes"] = sum(1 for m in range(m_lo, m_hi + 1) if m not in per_min)

    streams = [s for s in load_streams(a.transcripts, a.catchup)
               if s["start"] + s["dur"] >= w0 and s["start"] <= chat[-1][0]]
    stream_min = set()
    for s in streams:
        for m in range(int(s["start"] // 60), int((s["start"] + s["dur"]) // 60) + 1):
            stream_min.add(m)
    R["streams"] = [{"name": s["name"], "start_et": et(s["start"]).isoformat(timespec="seconds"),
                     "end_et": et(s["start"] + s["dur"]).isoformat(timespec="seconds"),
                     "hours": round(s["dur"] / 3600, 2), "uuid_exact": s["uuid_exact"]} for s in streams]

    # ---- Article 3: week ----
    by_day = collections.Counter(et(t).strftime("%a %m-%d") for t, _, _ in chat)
    R["by_day"] = sorted(by_day.items(), key=lambda kv: kv[0][4:])
    R["by_hour_avg_per_day"] = hour_averages(t for t, _, _ in chat)
    users = collections.Counter(u for _, u, _ in chat)
    R["distinct_chatters"] = len(users)
    R["top_chatters_hashed"] = users.most_common(15)
    R["top15_share"] = round(sum(c for _, c in users.most_common(15)) / len(chat), 4)
    R["top1pct_share"] = round(sum(c for _, c in users.most_common(max(1, len(users) // 100))) / len(chat), 4)

    in_s = [per_min.get(m, 0) for m in range(m_lo, m_hi + 1) if m in stream_min]
    off_s = [per_min.get(m, 0) for m in range(m_lo, m_hi + 1) if m not in stream_min]
    R["stream_vs_offstream"] = {"median_stream_min": statistics.median(in_s), "median_off_min": statistics.median(off_s),
               "stream_minutes": len(in_s), "off_minutes": len(off_s)}
    R["stream_vs_offstream"]["ratio"] = round(R["stream_vs_offstream"]["median_stream_min"] / max(R["stream_vs_offstream"]["median_off_min"], 1), 2)
    # Hour-matched (O28 review): off-stream includes overnight, so compare within the same ET hour, 1 PM-midnight.
    hm = {}
    for h in range(13, 24):
        on_ = [c for m in range(m_lo, m_hi + 1) for c in [per_min.get(m, 0)] if m in stream_min and et(m * 60).hour == h]
        off_ = [c for m in range(m_lo, m_hi + 1) for c in [per_min.get(m, 0)] if m not in stream_min and et(m * 60).hour == h]
        if on_ and off_:
            hm[h] = {"on_median": statistics.median(on_), "off_median": statistics.median(off_),
                     "on_minutes": len(on_), "off_minutes": len(off_),
                     "ratio": round(statistics.median(on_) / max(statistics.median(off_), 1), 2)}
    R["hour_matched"] = {"by_hour": hm, "median_ratio": statistics.median(v["ratio"] for v in hm.values())}
    busiest = max(per_min.items(), key=lambda kv: kv[1])
    R["busiest_minute"] = {"busiest_et": et(busiest[0] * 60).isoformat(timespec="minutes"), "msgs": busiest[1],
               "in_stream": busiest[0] in stream_min}

    # term and emote counts (messages containing each, case-sensitive for emotes)
    emotes = []
    if a.emotes:
        import csv
        emotes = [r["emote"] for r in csv.DictReader(open(a.emotes, encoding="utf-8"))]
    gloss = []
    if a.glossary:
        import csv
        gloss = [r["term"].lower() for r in csv.DictReader(open(a.glossary, encoding="utf-8"))]
    eset = set(emotes)
    gset = set(gloss)
    ecount = collections.Counter()
    gcount = collections.Counter()
    wcount = collections.Counter()
    msg_tok = []
    for t, u, text in chat:
        raw = set(text.split())
        ecount.update(raw & eset)
        tl = set(toks(text))
        gcount.update(tl & gset)
        wcount.update(set(content(list(tl))) - {e.lower() for e in raw & eset})
        msg_tok.append(tl)
    R["top_emotes"] = ecount.most_common(25)
    R["top_glossary_terms"] = [(w, c) for w, c in gcount.most_common(40) if not is_handle(w, nicks, common)][:25]
    R["top_words"] = [(w, c) for w, c in wcount.most_common(80) if not is_handle(w, nicks, common)][:40]
    R["top_words_handles_dropped"] = sum(1 for w, _ in wcount.most_common(80) if is_handle(w, nicks, common))

    # spikes: minute count vs median of the surrounding +-30 min
    spikes = []
    for m, c in per_min.items():
        around = [per_min.get(x, 0) for x in range(m - 30, m + 31) if x != m]
        med = statistics.median(around)
        if c >= 40:
            spikes.append((c / max(med, 1), m, c, med))
    spikes.sort(reverse=True)
    picked = []
    for r_, m, c, med in spikes:
        if all(abs(m - p[1]) > 20 for p in picked):
            picked.append((r_, m, c, med))
        if len(picked) == 12:
            break

    def stream_at(tsec, width=60):
        for s in streams:
            if s["start"] - 60 <= tsec <= s["start"] + s["dur"] + 60:
                rel = tsec - s["start"]
                said = [seg for seg in s["segs"] if rel - width <= seg["start"] <= rel + 15]
                txt = " ".join(seg["text"].strip() for seg in said)
                spk = collections.Counter(seg.get("speaker") for seg in said).most_common(2)
                return s["name"], round(rel), spk  # transcript text not stored (privacy: names in speech)
        return None

    R["spikes"] = []
    for r_, m, c, med in picked:
        R["spikes"].append({"et": et(m * 60).isoformat(timespec="minutes"), "msgs": c, "median_around": med,
                            "ratio": round(r_, 1), "stream": stream_at(m * 60)})

    # ---- Article 4: chat vs stream ----
    # chat 5-gram index by minute, only for messages of >= NGRAM words, for the clock check
    chat_idx = collections.defaultdict(list)
    gram_freq = collections.Counter()
    for t, u, text in chat:
        w = toks(text)
        if len(w) >= NGRAM:
            gs = {tuple(w[i:i + NGRAM]) for i in range(len(w) - NGRAM + 1)}
            gram_freq.update(gs)
            chat_idx[int(t // 60)].append((t, gs))
    common = {g for g, c in gram_freq.items() if c > 3}  # copypastas and stock phrases
    for m in chat_idx:
        chat_idx[m] = [(t, gs - common) for t, gs in chat_idx[m] if gs - common]
    allofs = []
    R["clock"] = {}
    for s in streams:
        o = clock_check(s, chat_idx)
        R["clock"][s["name"]] = {"n": len(o), "median_s": round(statistics.median([x for x, _ in o]), 1) if o else None}
        allofs.extend(x for x, _ in o)
    R["clock_all"] = {"n": len(allofs)}
    if allofs:
        q = sorted(allofs)
        R["clock_all"].update({"median_s": round(statistics.median(q), 1), "p25": round(q[len(q) // 4], 1),
                               "p75": round(q[3 * len(q) // 4], 1)})
    # Correct the alignment only if |median| > 60 s. Positive offset = speech after chat.
    corr = 0.0
    if allofs and abs(statistics.median(allofs)) > 60:
        corr = statistics.median(allofs)
    R["clock_correction_s"] = corr

    # idf over 2-minute blocks of all week streams
    allblocks = []
    per_stream_blocks = []
    for s in streams:
        bw, bspk = blocks_of(s)
        per_stream_blocks.append((bw, bspk))
        allblocks.extend(bw)
    df = collections.Counter()
    for b in allblocks:
        df.update(b.keys())
    N = len(allblocks)
    idf = {w: math.log(N / c) for w, c in df.items()}

    chat_ts = [t for t, _, _ in chat]
    import bisect

    def chat_range(t0, t1):
        return bisect.bisect_left(chat_ts, t0), bisect.bisect_left(chat_ts, t1)

    def wstats(tset, t0, t1, s, shifts):
        """(hits, n) in the window and in each shifted window that stays inside the stream."""
        i0, i1 = chat_range(t0, t1)
        true = (sum(1 for i in range(i0, i1) if msg_tok[i] & tset), i1 - i0)
        sh = []
        for d in shifts:
            a0, a1 = t0 + d, t1 + d
            if a0 < s["start"] - corr or a1 > s["start"] + s["dur"] - corr:
                continue
            j0, j1 = chat_range(a0, a1)
            if j1 > j0:
                sh.append((sum(1 for i in range(j0, j1) if msg_tok[i] & tset), j1 - j0))
        return true, sh

    def lift_of(true, sh):
        if not sh or not true[1]:
            return None
        m = statistics.mean(h / n for h, n in sh)
        return (true[0] / true[1]) / m if m else None

    import random
    rng = random.Random(0)
    emote_lc = {e.lower() for e in emotes}
    FAR = (-10800, -9000, -7200, 7200, 9000, 10800)
    agg = {"true_hits": 0, "true_n": 0, "sh_hits": 0, "sh_n": 0}
    far_lifts, placebo_lifts, noemote_lifts = [], [], []

    seg_rows = []
    seg_docs = []
    for s, (bw, bspk) in zip(streams, per_stream_blocks):
        for (b0, b1) in segment(bw, idf):
            words = collections.Counter()
            for b in bw[b0:b1]:
                words.update(b)
            spk = collections.Counter()
            for b in bspk[b0:b1]:
                spk.update(b)
            seg_docs.append(words)
            seg_rows.append({"stream": s, "b0": b0, "b1": b1, "words": words, "spk": spk})
    sdf = collections.Counter()
    for d in seg_docs:
        sdf.update(d.keys())
    NS = len(seg_docs)
    out_segs = []
    for row in seg_rows:
        s = row["stream"]
        sc = {w: c * math.log(NS / sdf[w]) for w, c in row["words"].items() if c >= 2}
        top = [w for w, _ in sorted(sc.items(), key=lambda kv: -kv[1])[:TOPK]]
        tset = set(top)
        # chat window in wall time, chat moved by -corr to sit on the stream clock
        t0 = s["start"] + row["b0"] * BLOCK - corr
        t1 = s["start"] + min(row["b1"] * BLOCK, s["dur"]) - corr
        (hits, n), sh = wstats(tset, t0, t1, s, SHIFTS)
        share = hits / n if n else 0.0
        msh = statistics.mean(h / k for h, k in sh) if sh else None
        lift = (share / msh) if msh else None
        if sh:
            agg["true_hits"] += hits
            agg["true_n"] += n
            agg["sh_hits"] += sum(h for h, _ in sh) / len(sh)
            agg["sh_n"] += sum(k for _, k in sh) / len(sh)
        fl = lift_of(*wstats(tset, t0, t1, s, FAR))
        if fl is not None:
            far_lifts.append(fl)
        other_row = rng.choice([r for r in seg_rows if r is not row])
        osc = {w: c * math.log(NS / sdf[w]) for w, c in other_row["words"].items() if c >= 2}
        pset = {w for w, _ in sorted(osc.items(), key=lambda kv: -kv[1])[:TOPK]}
        pl = lift_of(*wstats(pset, t0, t1, s, SHIFTS))
        if pl is not None:
            placebo_lifts.append(pl)
        ne = tset - emote_lc
        if ne:
            nl = lift_of(*wstats(ne, t0, t1, s, SHIFTS))
            if nl is not None:
                noemote_lifts.append(nl)
        # lag: per-minute top-term counts in speech vs share of chat messages, over segment +-10 min
        lag = None
        L0 = s["start"] + row["b0"] * BLOCK - 600
        nmin = int((min(row["b1"] * BLOCK, s["dur"]) - row["b0"] * BLOCK + 1200) // 60)
        sp = [0] * nmin
        for seg in s["segs"]:
            tt = s["start"] + seg["start"]
            k = int((tt - L0) // 60)
            if 0 <= k < nmin:
                sp[k] += sum(1 for w in toks(seg.get("text", "")) if w in tset)
        ch = []
        for k in range(nmin):
            j0, j1 = chat_range(L0 + k * 60 - corr, L0 + (k + 1) * 60 - corr)
            ch.append(sum(1 for i in range(j0, j1) if msg_tok[i] & tset) / (j1 - j0) if j1 > j0 else 0.0)
        best = None
        for L in range(-5, 11):
            xs, ys = [], []
            for k in range(nmin):
                if 0 <= k + L < nmin:
                    xs.append(sp[k])
                    ys.append(ch[k + L])
            r_ = pearson(xs, ys)
            if r_ is not None and (best is None or r_ > best[1]):
                best = (L, r_)
        if best and best[1] > 0.2:
            lag = best
        tot = sum(row["spk"].values()) or 1
        other = row["spk"]["other"] / tot
        mins = (t1 - t0) / 60
        out_segs.append({"stream": s["name"], "start_et": et(t0 + corr).strftime("%m-%d %H:%M"),
                         "minutes": round(mins, 1), "top_terms": [mask(w) for w in top], "chat_msgs": n,
                         "msgs_per_min": round(n / mins, 1) if mins else 0, "share_on_topic": round(share, 4),
                         "shifted_mean": round(msh, 4) if msh is not None else None,
                         "lift": round(lift, 2) if lift is not None else None,
                         "lag_min": lag[0] if lag else None, "lag_r": round(lag[1], 2) if lag else None,
                         "other_speaker_share": round(other, 2)})
    R["segments"] = out_segs
    shares = [x["share_on_topic"] for x in out_segs]
    lifts = [x["lift"] for x in out_segs if x["lift"] is not None]
    lags = [x["lag_min"] for x in out_segs if x["lag_min"] is not None]
    R["on_topic_share"] = {"segments": len(out_segs), "median_share": round(statistics.median(shares), 4)}
    q = sorted(lifts)
    R["lift"] = {"with_lift": len(lifts), "frac_lift_gt1": round(sum(1 for x in lifts if x > 1) / len(lifts), 3),
                 "median_lift": round(statistics.median(lifts), 2), "p25": q[len(q) // 4], "p75": q[3 * len(q) // 4],
                 "max": q[-1],
                 "msg_weighted_true_share": round(agg["true_hits"] / agg["true_n"], 4),
                 "msg_weighted_shifted_share": round(agg["sh_hits"] / agg["sh_n"], 4)}
    R["lift"]["msg_weighted_lift"] = round(R["lift"]["msg_weighted_true_share"] / R["lift"]["msg_weighted_shifted_share"], 2)

    def summ(xs):
        return {"n": len(xs), "median": round(statistics.median(xs), 2),
                "frac_gt1": round(sum(1 for x in xs if x > 1) / len(xs), 3)} if xs else None
    R["lift_2_3h_baseline"] = summ(far_lifts)
    R["lift_placebo_random_other_segment_terms"] = summ(placebo_lifts)
    R["lift_without_emote_terms"] = summ(noemote_lifts)
    mins_all = sorted(x["minutes"] for x in out_segs)
    R["segment_minutes"] = {"min": mins_all[0], "max": mins_all[-1], "median": statistics.median(mins_all),
                            "under_7": sum(1 for x in mins_all if x < 7)}
    R["lag"] = {"segments_with_lag": len(lags), "median_lag_min": statistics.median(lags) if lags else None,
               "lag_hist": sorted(collections.Counter(lags).items())}
    g = [x["msgs_per_min"] for x in out_segs if x["other_speaker_share"] > 0.30]
    d_ = [x["msgs_per_min"] for x in out_segs if x["other_speaker_share"] <= 0.30]
    R["guest_vs_destiny"] = {"guest_segments": len(g), "destiny_segments": len(d_),
               "guest_median_mpm": statistics.median(g) if g else None,
               "destiny_median_mpm": statistics.median(d_) if d_ else None}

    json.dump(R, open(os.path.join(a.out, "results.json"), "w", encoding="utf-8"), indent=1, default=str)
    write_svg(per_min, streams, m_lo, m_hi, os.path.join(a.out, "week_volume.svg"))
    print(json.dumps({k: R[k] for k in ("messages", "dups_dropped", "zero_minutes", "stream_vs_offstream", "busiest_minute", "clock_all",
                                         "clock_correction_s", "on_topic_share", "lift", "lag", "guest_vs_destiny",
                                         "hour_matched", "lift_2_3h_baseline", "lift_placebo_random_other_segment_terms",
                                         "lift_without_emote_terms", "segment_minutes", "handles_masked",
                                         "top_words_handles_dropped", "by_hour_avg_per_day")}, indent=1, default=str))


def write_svg(per_min, streams, m_lo, m_hi, path):
    """Messages per hour across the week, stream spans shaded. Plain SVG, no libraries."""
    hours = collections.Counter()
    for m, c in per_min.items():
        hours[m // 60] += c
    h_lo, h_hi = m_lo // 60, m_hi // 60
    W, H, pad = 1100, 300, 40
    n = h_hi - h_lo + 1
    top = max(hours.values())
    bw = (W - 2 * pad) / n
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" font-family="sans-serif" font-size="11">',
             f'<rect width="{W}" height="{H}" fill="white"/>']
    for s in streams:
        x0 = pad + (s["start"] / 3600 - h_lo) * bw
        x1 = pad + ((s["start"] + s["dur"]) / 3600 - h_lo) * bw
        parts.append(f'<rect x="{x0:.1f}" y="{pad}" width="{x1 - x0:.1f}" height="{H - 2 * pad}" fill="#f3d9a4"/>')
    for i in range(n):
        c = hours.get(h_lo + i, 0)
        bh = (H - 2 * pad) * c / top
        parts.append(f'<rect x="{pad + i * bw:.1f}" y="{H - pad - bh:.1f}" width="{max(bw - 0.5, 0.5):.1f}" '
                     f'height="{bh:.1f}" fill="#3b6ea8"/>')
        t = et((h_lo + i) * 3600)
        if t.hour == 0:
            parts.append(f'<line x1="{pad + i * bw:.1f}" y1="{pad}" x2="{pad + i * bw:.1f}" y2="{H - pad}" stroke="#999"/>')
            parts.append(f'<text x="{pad + i * bw + 3:.1f}" y="{H - pad + 14}">{t.strftime("%a %b %d")}</text>')
    parts.append(f'<text x="{pad}" y="{pad - 10}">DGG chat messages per hour (ET), Dec 14-21 2026. '
                 f'Shaded: transcribed Destiny streams. Peak hour {top:,} messages.</text>')
    parts.append("</svg>")
    open(path, "w", encoding="utf-8").write("\n".join(parts))


if __name__ == "__main__":
    main()

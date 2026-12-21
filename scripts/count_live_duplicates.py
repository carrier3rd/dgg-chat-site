#!/usr/bin/env python3
"""Count exact duplicate lines in the live DGG log (read-only; regent A9, Dec 21 2026).

A duplicate is a repeat of (ts, u, text) within one day, the same key build_site_data.py skips. Before Dec 21 2026
every logger restart re-logged the HISTORY backlog sent on connect. Raw files are only read, never changed.

Usage: python count_live_duplicates.py [--live ~/socialscope_data/dgg_live]
Prints one tab-separated line per day with duplicates (day, lines, duplicates), then the total.
"""
import argparse
import gzip
import json
import os
import re

DAYFILE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.jsonl(\.gz)?$")


def count_day(live, day):
    seen, lines, dups = set(), 0, 0
    for suffix in (".jsonl.gz", ".jsonl"):
        p = os.path.join(live, day + suffix)
        if not os.path.exists(p):
            continue
        op = gzip.open if suffix.endswith(".gz") else open
        with op(p, "rt", encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                lines += 1
                key = (r.get("ts"), r.get("u"), r.get("text"))
                if key in seen:
                    dups += 1
                else:
                    seen.add(key)
    return lines, dups


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", default=os.path.expanduser("~/socialscope_data/dgg_live"))
    a = ap.parse_args()
    days = sorted({m.group(1) for fn in os.listdir(a.live) if (m := DAYFILE.match(fn))})
    total_lines = total_dups = 0
    for d in days:
        n, k = count_day(a.live, d)
        total_lines += n
        total_dups += k
        if k:
            print(f"{d}\t{n}\t{k}")
    print(f"TOTAL\t{total_lines}\t{total_dups}\t({len(days)} days)")


if __name__ == "__main__":
    main()

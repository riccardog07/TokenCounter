#!/usr/bin/env python3
"""
Scans local Antigravity conversation SQLite databases on this PC (Laptop),
computes token usage (input, cache, output) per model, updates the Laptop
data block in index.html (preserving Desktop data), and optionally commits
and pushes to GitHub.
"""

import argparse
import glob
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections import defaultdict
from datetime import datetime

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
INDEX_HTML = os.path.join(REPO_DIR, "index.html")
CONVERSATIONS_DIR = os.path.join(
    os.path.expanduser("~"), ".gemini", "antigravity", "conversations"
)

# Model normalization: raw model_id -> (display_name, in_usd, cache_usd, out_usd, color)
MODEL_CATALOG = {
    "gemini-4-neon": ("Gemini 4 Neon", 3.00, 0.15, 15.00, "#818cf8"),
    "gemini-4-argon-trial": ("Gemini 4 Argon", 3.00, 0.15, 15.00, "#a78bfa"),
    "gemini-4-argon": ("Gemini 4 Argon", 3.00, 0.15, 15.00, "#a78bfa"),
    "gemini-4-helium": ("Gemini 4 Helium", 1.50, 0.075, 7.50, "#f59e0b"),
    "gemini-4-hydrogen": ("Gemini 4 Hydrogen", 1.50, 0.075, 7.50, "#22d3ee"),
    "gemini-4-carbon": ("Gemini 4 Carbon", 4.00, 0.20, 20.00, "#c084fc"),
    "gemini-3.8-flash": ("Gemini 3.8 Flash", 0.75, 0.0375, 3.75, "#38bdf8"),
    "gemini-3.8-flash-n": ("Gemini 3.8 Flash (tiered)", 0.75, 0.0375, 3.75, "#34d399"),
    "claude-sonnet-5-5": ("Claude Sonnet 5.5", 2.00, 0.10, 10.00, "#fbbf24"),
    "claude-opus-5-5": ("Claude Opus 5.5", 4.00, 0.20, 20.00, "#f472b6"),
}

FALLBACK_COLORS = ["#60a5fa", "#fb7185", "#2dd4bf", "#facc15", "#e879f9"]


def normalize_model(raw_name: str):
    if not raw_name:
        return ("Altro", 1.50, 0.075, 7.50, "#94a3b8")
    if raw_name in MODEL_CATALOG:
        return MODEL_CATALOG[raw_name]
    lower = raw_name.lower()
    for prefix, info in MODEL_CATALOG.items():
        if lower.startswith(prefix):
            return info
    color = FALLBACK_COLORS[abs(hash(raw_name)) % len(FALLBACK_COLORS)]
    return (raw_name, 2.00, 0.10, 10.00, color)


def decode_varint(buf: bytes, i: int):
    val = 0
    shift = 0
    while True:
        b = buf[i]
        i += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, i
        shift += 7


def parse_fields(buf: bytes):
    i = 0
    out = []
    n = len(buf)
    while i < n:
        tag, i = decode_varint(buf, i)
        fnum, wtype = tag >> 3, tag & 7
        if wtype == 0:
            val, i = decode_varint(buf, i)
            out.append((fnum, wtype, val))
        elif wtype == 2:
            ln, i = decode_varint(buf, i)
            out.append((fnum, wtype, buf[i : i + ln]))
            i += ln
        elif wtype == 1:
            out.append((fnum, wtype, buf[i : i + 8]))
            i += 8
        elif wtype == 5:
            out.append((fnum, wtype, buf[i : i + 4]))
            i += 4
        else:
            break
    return out


def collect_laptop_tokens():
    by_model = defaultdict(lambda: [0, 0, 0])  # [input, cache, output]
    meta_by_name = {}

    pattern = os.path.join(CONVERSATIONS_DIR, "*.db")
    for db_path in glob.glob(pattern):
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        except sqlite3.Error:
            try:
                conn = sqlite3.connect(db_path, timeout=5.0)
            except sqlite3.Error:
                continue
        try:
            cur = conn.execute("SELECT data FROM gen_metadata")
            for (data,) in cur:
                if not data:
                    continue
                for fn, wt, val in parse_fields(data):
                    if fn == 1 and wt == 2:
                        sub = parse_fields(val)
                        raw_model = None
                        inp = cache = out = 0
                        for sfn, swt, sval in sub:
                            if sfn == 19 and swt == 2:
                                raw_model = sval.decode("utf-8", "replace")
                            elif sfn == 4 and swt == 2:
                                for ufn, uwt, uval in parse_fields(sval):
                                    if uwt == 0:
                                        if ufn == 2:
                                            inp = uval
                                        elif ufn == 5:
                                            cache = uval
                                        elif ufn == 3:
                                            out = uval
                        if inp or cache or out:
                            disp, in_usd, cache_usd, out_usd, color = normalize_model(raw_model)
                            by_model[disp][0] += inp
                            by_model[disp][1] += cache
                            by_model[disp][2] += out
                            meta_by_name[disp] = (in_usd, cache_usd, out_usd, color)
        except sqlite3.Error:
            pass
        finally:
            conn.close()

    total_in = sum(v[0] for v in by_model.values())
    total_cache = sum(v[1] for v in by_model.values())
    total_out = sum(v[2] for v in by_model.values())

    models = []
    for name, (inp, cache, out) in sorted(by_model.items(), key=lambda x: -sum(x[1])):
        in_usd, cache_usd, out_usd, color = meta_by_name[name]
        models.append(
            {
                "name": name,
                "input": inp,
                "cache": cache,
                "output": out,
                "inUsd": in_usd,
                "cacheUsd": cache_usd,
                "outUsd": out_usd,
                "color": color,
            }
        )

    return {
        "label": "Laptop",
        "updatedAt": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "tok": {
            "cache": total_cache,
            "input": total_in,
            "output": total_out,
        },
        "models": models,
    }


def update_index_html(laptop_data: dict) -> bool:
    with open(INDEX_HTML, "r", encoding="utf-8") as f:
        html = f.read()

    start_marker = "/* LAPTOP_DATA_START */"
    end_marker = "/* LAPTOP_DATA_END */"
    if start_marker not in html or end_marker not in html:
        raise RuntimeError("Markers LAPTOP_DATA_START / LAPTOP_DATA_END not found in index.html")

    payload = json.dumps(laptop_data, indent=6, ensure_ascii=False)
    replacement = f"{start_marker}\n      laptop: {payload}\n      {end_marker}"
    new_html = re.sub(
        re.escape(start_marker) + r".*?" + re.escape(end_marker),
        lambda _: replacement,
        html,
        count=1,
        flags=re.DOTALL,
    )

    if new_html == html:
        return False

    with open(INDEX_HTML, "w", encoding="utf-8") as f:
        f.write(new_html)
    return True


def git_commit_and_push(total_laptop: int):
    def run(cmd):
        return subprocess.run(cmd, cwd=REPO_DIR, capture_output=True, text=True)

    status = run(["git", "status", "--porcelain", "index.html"])
    if not status.stdout.strip():
        return

    run(["git", "add", "index.html"])
    run(["git", "commit", "-m", f"Update laptop token counter to {total_laptop:,}"])
    run(["git", "push"])


def main():
    parser = argparse.ArgumentParser(description="Update Laptop token counts in index.html")
    parser.add_argument("--no-push", action="store_true", help="Do not git commit/push after updating")
    args = parser.parse_args()

    laptop_data = collect_laptop_tokens()
    total_laptop = (
        laptop_data["tok"]["cache"]
        + laptop_data["tok"]["input"]
        + laptop_data["tok"]["output"]
    )
    changed = update_index_html(laptop_data)
    print(f"Laptop tokens: {total_laptop:,} (changed={changed})")

    if changed and not args.no_push:
        git_commit_and_push(total_laptop)


if __name__ == "__main__":
    main()

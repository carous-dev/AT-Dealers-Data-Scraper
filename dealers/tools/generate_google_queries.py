#!/usr/bin/env python3
"""
Generate Google search URLs from data/towns.json and write to data/google_queries.json.
Each entry written is an object: {"town": ..., "query": ..., "url": ...}

Usage: python tools/generate_google_queries.py [--limit N]
"""
from pathlib import Path
import json
import sys
from urllib.parse import quote_plus

ROOT = Path(__file__).parent.parent
DATA = ROOT / "data"
TOWNS = DATA / "towns.json"
OUT = DATA / "google_queries.json"


def build_search_url(query: str) -> str:
    # Build a Google search URL. We include q, oq (same), sourceid and ie.
    q = quote_plus(query)
    # Example includes rlz and gs_lcrp; those are browser-specific and optional.
    return f"https://www.google.com/search?q={q}&oq={q}&sourceid=chrome&ie=UTF-8"


def main(limit: int | None = None):
    if not TOWNS.exists():
        print(f"Towns file not found: {TOWNS}")
        sys.exit(1)
    with open(TOWNS, "r", encoding="utf-8") as f:
        towns = json.load(f)
    if not isinstance(towns, list):
        print(f"Unexpected format in {TOWNS}; expected a JSON array of town names.")
        sys.exit(1)
    out = []
    count = 0
    for t in towns:
        if limit and count >= limit:
            break
        town = str(t).strip()
        if not town:
            continue
        query = f"site:autotrader.co.uk/dealers {town}"
        url = build_search_url(query)
        out.append({"town": town, "query": query, "url": url})
        count += 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"Wrote {len(out)} queries to {OUT}")


if __name__ == '__main__':
    lim = None
    if len(sys.argv) > 1:
        try:
            lim = int(sys.argv[1])
        except Exception:
            lim = None
    main(limit=lim)

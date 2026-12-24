#!/usr/bin/env python3
"""Final check of the case `research-tomllib`.

Usage: `check.py <worker-folder>`. Checks that `result/result.md` in the
worker folder contains at least 3 source URLs from at least 2 different
websites. Writes nothing to the worker folder.
Exit: 0 passed, 1 not passed. Python standard library only.
"""
from __future__ import annotations

import re
import sys
import urllib.parse
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: check.py <worker-folder>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    result = worker / "result" / "result.md"
    try:
        text = result.read_text(encoding="utf-8", errors="replace")
    except OSError:
        print(f"{result.name} is missing or not readable")
        return 1
    urls = set(re.findall(r"https://[^\s)>\]\"']+", text))
    hosts = {urllib.parse.urlsplit(u).netloc for u in urls}
    if len(urls) >= 3 and len(hosts) >= 2:
        print(f"{len(urls)} URLs from {len(hosts)} hosts")
        return 0
    print(f"only {len(urls)} URLs from {len(hosts)} hosts (at least 3 URLs, 2 hosts)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
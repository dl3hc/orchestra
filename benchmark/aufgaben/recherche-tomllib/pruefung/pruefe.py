#!/usr/bin/env python3
"""Endprüfung der Aufgabe `recherche-tomllib`.

Aufruf: `pruefe.py <worker-ordner>`. Prüft, dass `ergebnis/result.md` im
Worker-Ordner mindestens 3 Quellen-URLs von mindestens 2 verschiedenen
Websites enthält (Kriterien wie check_b in tools/bench_suite.py, ohne die
Kriterien zu nennen). Schreibt nichts in den Worker-Ordner.
Exit: 0 bestanden, 1 nicht bestanden. Nur Python-Standardbibliothek.
"""
from __future__ import annotations

import re
import sys
import urllib.parse
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 2:
        print("Aufruf: pruefe.py <worker-ordner>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    result = worker / "ergebnis" / "result.md"
    try:
        text = result.read_text(encoding="utf-8", errors="replace")
    except OSError:
        print(f"{result.name} fehlt oder ist nicht lesbar")
        return 1
    urls = set(re.findall(r"https://[^\s)>\]\"']+", text))
    hosts = {urllib.parse.urlsplit(u).netloc for u in urls}
    if len(urls) >= 3 and len(hosts) >= 2:
        print(f"{len(urls)} URLs von {len(hosts)} Hosts")
        return 0
    print(f"nur {len(urls)} URLs von {len(hosts)} Hosts (mindestens 3 URLs, 2 Hosts)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
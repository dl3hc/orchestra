#!/usr/bin/env python3
"""bench_suite — misst Orchestra mit festen, wiederholbaren Aufgaben.

    bench_suite.py run DIR --round LABEL …     Aufgaben über `orchestra run` messen (tools/bench_lauf.py)
    bench_suite.py vergleich A B [--json]      zwei Runden vergleichen (tools/bench_vergleich.py)
"""
from __future__ import annotations

import argparse
import json
import sys

import bench_lauf
import bench_vergleich


def _positiv(text: str) -> int:
    wert = int(text)
    if wert < 1:
        raise argparse.ArgumentTypeError("muss mindestens 1 sein")
    return wert


def cmd_vergleich(args) -> int:
    try:
        vergleich = bench_vergleich.vergleiche(bench_vergleich.lade(args.a), bench_vergleich.lade(args.b))
    except bench_lauf.LaufFehler as exc:
        print(f"FEHLER: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(vergleich, ensure_ascii=False, indent=2))
    else:
        print(bench_vergleich.tabelle(vergleich))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bench_suite", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run", help="Aufgaben unbeaufsichtigt messen")
    p.add_argument("dir")
    p.add_argument("--round", required=True, dest="round", help="Label der Messrunde")
    p.add_argument("--only", default=None, help="nur diese Aufgaben, kommagetrennt")
    p.add_argument("--role", default=None, help="alle Rollen erzwingen")
    p.add_argument("--timeout", type=_positiv, default=None, metavar="S",
                   help="Zeitlimit je Versuch (Standard: aus der Aufgabe)")
    p.add_argument("--wiederholungen", type=_positiv, default=3, metavar="N", help="Standard 3")
    p.add_argument("--gruppe", choices=("offen", "zurueckgehalten", "alle"), default="alle")
    p.add_argument("--aufgaben", default=None, metavar="ORDNER",
                   help="zusätzliche private Aufgaben außerhalb des Repos")
    p.add_argument("--opencode-config", default=None, metavar="FILE",
                   help="JSON merged over the installed OpenCode config, for this round only")
    p.set_defaults(func=bench_lauf.cmd_run)

    p = sub.add_parser("vergleich", help="zwei Benchmark-Runden vergleichen (tools/bench_vergleich.py)")
    p.add_argument("a", help="Runden-Ordner (DIR/R) oder ergebnis.json von Runde A")
    p.add_argument("b", help="Runden-Ordner (DIR/R) oder ergebnis.json von Runde B")
    p.add_argument("--json", action="store_true", help="dieselben Werte als JSON")
    p.set_defaults(func=cmd_vergleich)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

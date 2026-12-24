#!/usr/bin/env python3
"""bench_suite — misst Orchestra mit festen, wiederholbaren Aufgaben.

    bench_suite.py run DIR --round LABEL …     Aufgaben über `orchestra run` messen (tools/bench_run.py)
    bench_suite.py vergleich A B [--json]      zwei Runden vergleichen (tools/bench_compare.py)
"""
from __future__ import annotations

import argparse
import json
import sys

import bench_run
import bench_compare


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("muss mindestens 1 sein")
    return value


def cmd_compare(args) -> int:
    try:
        comparison = bench_compare.compare(bench_compare.load_config(args.a), bench_compare.load_config(args.b))
    except bench_run.RunError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(comparison, ensure_ascii=False, indent=2))
    else:
        print(bench_compare.table_text(comparison))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bench_suite", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run", help="Aufgaben unbeaufsichtigt messen")
    p.add_argument("dir")
    p.add_argument("--round", required=True, dest="round", help="Label der Messrunde")
    p.add_argument("--only", default=None, help="nur diese Aufgaben, kommagetrennt")
    p.add_argument("--role", default=None, help="alle Rollen erzwingen")
    p.add_argument("--timeout", type=_positive, default=None, metavar="S",
                   help="Zeitlimit je Versuch (Standard: aus der Aufgabe)")
    p.add_argument("--repetitions", type=_positive, default=3, metavar="N", help="Standard 3")
    p.add_argument("--group", choices=("open", "held-out", "all"), default="all")
    p.add_argument("--cases", default=None, metavar="FOLDER",
                   help="zusätzliche private Aufgaben außerhalb des Repos")
    p.add_argument("--opencode-config", default=None, metavar="FILE",
                   help="JSON merged over the installed OpenCode config, for this round only")
    p.set_defaults(func=bench_run.cmd_run)

    p = sub.add_parser("compare", help="zwei Benchmark-Runden vergleichen (tools/bench_compare.py)")
    p.add_argument("a", help="Runden-Ordner (DIR/R) oder round.json von Runde A")
    p.add_argument("b", help="Runden-Ordner (DIR/R) oder round.json von Runde B")
    p.add_argument("--json", action="store_true", help="dieselben Werte als JSON")
    p.set_defaults(func=cmd_compare)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

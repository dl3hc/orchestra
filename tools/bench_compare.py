"""Comparison of two benchmark rounds (bench_suite.py compare A B).

A and B are round folders (DIR/<round>) or their round.json from tools/bench_run.py.

Per case only measurable repetitions count; spread is the standard deviation over the
repetitions (null below two measurements). In groups and in total every case counts equally, and
per metric only cases that are measurable and unchanged in A and B: otherwise a round would look better
just because a hard case is missing from it. Not measurable is None (JSON and table: null), never 0.

Python standard library only.
"""
from __future__ import annotations

import json
import statistics
from pathlib import Path

import bench_run

# Name: (label, repetition field, kind)
METRICS = {
    "acceptance_first_try": ("Acceptance at first attempt", "accepted_first_try", "rate"),
    "acceptance_at_end": ("Acceptance at end", "accepted_at_end", "rate"),
    "worker_time_s": ("Worker time (s)", "worker_time_s", "mean"),
    "worker_time_spread_s": ("  Spread (s)", "worker_time_s", "spread"),
    "lost_time_s": ("Lost time (s)", "lost_time_s", "mean"),
    "compactions": ("Compactions", "compactions", "mean"),
    "compactions_spread": ("  Spread", "compactions", "spread"),
}
MIN_REPETITIONS = 3


def load_config(path: str) -> dict:
    p = Path(path)
    data = bench_run.load_result(p / "round.json" if p.is_dir() else p)
    field_names = {"case", "case_state", "group", *(field_name for _, field_name, _ in METRICS.values())}
    for w in data["repetitions"]:
        if not isinstance(w, dict) or not field_names <= w.keys():
            raise bench_run.RunError(f"{path}: incomplete repetition")
    return data


def side(repetitions: list[dict], field_name: str, kind: str) -> dict:
    """Metric of one case in one round: value, measurable (denominator), of (all), count for rates."""
    values = [w[field_name] for w in repetitions if w[field_name] is not None]
    result = {"value": None, "measurable": len(values), "of": len(repetitions)}
    if kind == "rate":
        result["count"] = sum(values) if values else None
    if kind == "spread":
        result["value"] = statistics.stdev(values) if len(values) > 1 else None
    elif values:
        result["value"] = statistics.fmean(values)
    return result


def difference(a, b):
    return None if a is None or b is None else b - a


def _case(name: str, a: list[dict], b: list[dict]) -> dict:
    states = {w["case_state"] for w in a + b}
    values = {}
    for metric, (_, field_name, kind) in METRICS.items():
        sa, sb = side(a, field_name, kind), side(b, field_name, kind)
        values[metric] = {"a": sa, "b": sb, "difference": difference(sa["value"], sb["value"])}
    hints = []
    if not a or not b:
        hints.append(f"missing in {'A' if not a else 'B'}")
    elif len(states) > 1:
        hints.append("case changed between the rounds, not comparable")
    else:
        if min(len(a), len(b)) < MIN_REPETITIONS:
            hints.append(f"fewer than {MIN_REPETITIONS} repetitions")
        spreads = [s["value"] for s in (values["worker_time_spread_s"][k] for k in "ab") if s["value"] is not None]
        diff = values["worker_time_s"]["difference"]
        if diff is not None and spreads and abs(diff) < max(spreads):
            hints.append("difference in worker time is smaller than the spread")
    return {"name": name, "group": (a or b)[0]["group"], "comparable": bool(a and b) and len(states) == 1,
            "values": values, "hints": hints}


def _combine(cases: list[dict]) -> dict:
    result = {}
    for metric in METRICS:
        pairs = {x["name"]: (x["values"][metric]["a"]["value"], x["values"][metric]["b"]["value"])
                 for x in cases if x["comparable"]}
        counted = {n: p for n, p in pairs.items() if None not in p}
        a, b = (statistics.fmean(p[i] for p in counted.values()) if counted else None for i in (0, 1))
        result[metric] = {"a": a, "b": b, "difference": difference(a, b), "cases": sorted(counted),
                              "skipped": sorted({x["name"] for x in cases} - counted.keys())}
    return result


def compare(a: dict, b: dict) -> dict:
    def repetitions_of(data, name):
        return [w for w in data["repetitions"] if w["case"] == name]
    name_list = sorted({w["case"] for d in (a, b) for w in d["repetitions"]})
    cases = [_case(n, repetitions_of(a, n), repetitions_of(b, n)) for n in name_list]
    ua, ub = a["environment"], b["environment"]
    return {"a": {"round": a.get("round"), "environment": ua}, "b": {"round": b.get("round"), "environment": ub},
            "environment_differences": {k: [ua.get(k), ub.get(k)] for k in sorted(ua.keys() | ub.keys())
                                    if ua.get(k) != ub.get(k)},
            "cases": cases,
            "groups": {g: _combine([x for x in cases if x["group"] == g]) for g in ("open", "held-out")},
            "total": _combine(cases)}


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------
def _number(value, kind, sign=False) -> str:
    if value is None:
        return "null"
    plus = "+" if sign else ""
    return f"{value * 100:{plus}.0f} %" if kind == "rate" else f"{value:{plus}.1f}"


def _cell(s: dict, kind: str) -> str:
    text = _number(s["value"], kind)
    if kind == "rate" and s["measurable"]:
        text = f"{s['count']}/{s['measurable']} ({text})"
    return text + (f" [{s['measurable']} of {s['of']} measurable]" if s["measurable"] < s["of"] else "")


def table_text(v: dict) -> str:
    lines = [f"A: round {v['a']['round']}    B: round {v['b']['round']}"]
    lines += [f"Environment differs, {k}: A {json.dumps(a, ensure_ascii=False)} | B {json.dumps(b, ensure_ascii=False)}"
               for k, (a, b) in v["environment_differences"].items()]

    def block(heading, cells):
        lines.extend(["", heading, f"  {'':<28} {'A':>24} {'B':>24} {'B - A':>10}"])
        lines.extend(f"  {METRICS[k][0]:<28} {a:>24} {b:>24} {d:>10}{rest}" for k, a, b, d, rest in cells)

    for x in v["cases"]:
        block(f"{x['name']} ({x['group']})",
              [(k, _cell(w["a"], METRICS[k][2]), _cell(w["b"], METRICS[k][2]),
                _number(w["difference"], METRICS[k][2], True), "") for k, w in x["values"].items()])
        lines += [f"  note: {h}" for h in x["hints"]]
    for heading, values in (*((f"Group {g}", w) for g, w in v["groups"].items()), ("Total", v["total"])):
        if not any(w["cases"] or w["skipped"] for w in values.values()):
            continue
        block(f"{heading} (mean of the cases, spread = mean spread per case)",
              [(k, *(_number(w[s], METRICS[k][2]) for s in "ab"), _number(w["difference"], METRICS[k][2], True),
                f"  without {', '.join(w['skipped'])}" if w["skipped"] else "") for k, w in values.items()])
    return "\n".join(lines)

"""Vergleich zweier Benchmark-Runden (bench_suite.py vergleich A B).

A und B sind Rundenordner (DIR/<runde>) oder deren ergebnis.json aus tools/bench_lauf.py.

Je Aufgabe zählen nur messbare Wiederholungen; Streuung ist die Standardabweichung über die
Wiederholungen (unter zwei Messwerten null). In Gruppen und gesamt zählt jede Aufgabe gleich viel, und
je Kennzahl nur Aufgaben, die in A und B messbar und unverändert sind: Sonst sähe eine Runde besser aus,
nur weil ihr eine schwere Aufgabe fehlt. Nicht Messbares ist None (JSON und Tabelle: null), nie 0.

Nur Python-Standardbibliothek.
"""
from __future__ import annotations

import json
import statistics
from pathlib import Path

import bench_lauf

# Name: (Beschriftung, Feld der Wiederholung, Art)
KENNZAHLEN = {
    "abnahme_erster_versuch": ("Abnahme beim ersten Versuch", "abgenommen_erster_versuch", "quote"),
    "abnahme_am_ende": ("Abnahme am Ende", "abgenommen_am_ende", "quote"),
    "worker_zeit_s": ("Worker-Zeit (s)", "worker_zeit_s", "mittel"),
    "worker_zeit_streuung_s": ("  Streuung (s)", "worker_zeit_s", "streuung"),
    "verlorene_zeit_s": ("verlorene Zeit (s)", "verlorene_zeit_s", "mittel"),
    "komprimierungen": ("Komprimierungen", "komprimierungen", "mittel"),
    "komprimierungen_streuung": ("  Streuung", "komprimierungen", "streuung"),
}
MIN_WIEDERHOLUNGEN = 3


def lade(pfad: str) -> dict:
    p = Path(pfad)
    daten = bench_lauf.lade_ergebnis(p / "ergebnis.json" if p.is_dir() else p)
    felder = {"aufgabe", "aufgabe_stand", "gruppe", *(feld for _, feld, _ in KENNZAHLEN.values())}
    for w in daten["wiederholungen"]:
        if not isinstance(w, dict) or not felder <= w.keys():
            raise bench_lauf.LaufFehler(f"{pfad}: unvollständige Wiederholung")
    return daten


def seite(wiederholungen: list[dict], feld: str, art: str) -> dict:
    """Kennzahl einer Aufgabe in einer Runde: wert, messbar (Nenner), von (alle), bei Quoten anzahl."""
    werte = [w[feld] for w in wiederholungen if w[feld] is not None]
    ergebnis = {"wert": None, "messbar": len(werte), "von": len(wiederholungen)}
    if art == "quote":
        ergebnis["anzahl"] = sum(werte) if werte else None
    if art == "streuung":
        ergebnis["wert"] = statistics.stdev(werte) if len(werte) > 1 else None
    elif werte:
        ergebnis["wert"] = statistics.fmean(werte)
    return ergebnis


def differenz(a, b):
    return None if a is None or b is None else b - a


def _aufgabe(name: str, a: list[dict], b: list[dict]) -> dict:
    staende = {w["aufgabe_stand"] for w in a + b}
    werte = {}
    for kennzahl, (_, feld, art) in KENNZAHLEN.items():
        sa, sb = seite(a, feld, art), seite(b, feld, art)
        werte[kennzahl] = {"a": sa, "b": sb, "differenz": differenz(sa["wert"], sb["wert"])}
    hinweise = []
    if not a or not b:
        hinweise.append(f"fehlt in {'A' if not a else 'B'}")
    elif len(staende) > 1:
        hinweise.append("Aufgabe wurde zwischen den Runden geändert, nicht vergleichbar")
    else:
        if min(len(a), len(b)) < MIN_WIEDERHOLUNGEN:
            hinweise.append(f"weniger als {MIN_WIEDERHOLUNGEN} Wiederholungen")
        streuungen = [s["wert"] for s in (werte["worker_zeit_streuung_s"][k] for k in "ab") if s["wert"] is not None]
        diff = werte["worker_zeit_s"]["differenz"]
        if diff is not None and streuungen and abs(diff) < max(streuungen):
            hinweise.append("Unterschied der Worker-Zeit ist kleiner als die Streuung")
    return {"name": name, "gruppe": (a or b)[0]["gruppe"], "vergleichbar": bool(a and b) and len(staende) == 1,
            "werte": werte, "hinweise": hinweise}


def _zusammen(aufgaben: list[dict]) -> dict:
    ergebnis = {}
    for kennzahl in KENNZAHLEN:
        paare = {x["name"]: (x["werte"][kennzahl]["a"]["wert"], x["werte"][kennzahl]["b"]["wert"])
                 for x in aufgaben if x["vergleichbar"]}
        gezaehlt = {n: p for n, p in paare.items() if None not in p}
        a, b = (statistics.fmean(p[i] for p in gezaehlt.values()) if gezaehlt else None for i in (0, 1))
        ergebnis[kennzahl] = {"a": a, "b": b, "differenz": differenz(a, b), "aufgaben": sorted(gezaehlt),
                              "ausgelassen": sorted({x["name"] for x in aufgaben} - gezaehlt.keys())}
    return ergebnis


def vergleiche(a: dict, b: dict) -> dict:
    def von(daten, name):
        return [w for w in daten["wiederholungen"] if w["aufgabe"] == name]
    namen = sorted({w["aufgabe"] for d in (a, b) for w in d["wiederholungen"]})
    aufgaben = [_aufgabe(n, von(a, n), von(b, n)) for n in namen]
    ua, ub = a["umfeld"], b["umfeld"]
    return {"a": {"runde": a.get("runde"), "umfeld": ua}, "b": {"runde": b.get("runde"), "umfeld": ub},
            "umfeld_unterschiede": {k: [ua.get(k), ub.get(k)] for k in sorted(ua.keys() | ub.keys())
                                    if ua.get(k) != ub.get(k)},
            "aufgaben": aufgaben,
            "gruppen": {g: _zusammen([x for x in aufgaben if x["gruppe"] == g]) for g in ("offen", "zurueckgehalten")},
            "gesamt": _zusammen(aufgaben)}


# ---------------------------------------------------------------------------
# Ausgabe
# ---------------------------------------------------------------------------
def _zahl(wert, art, vorzeichen=False) -> str:
    if wert is None:
        return "null"
    plus = "+" if vorzeichen else ""
    return f"{wert * 100:{plus}.0f} %" if art == "quote" else f"{wert:{plus}.1f}"


def _zelle(s: dict, art: str) -> str:
    text = _zahl(s["wert"], art)
    if art == "quote" and s["messbar"]:
        text = f"{s['anzahl']}/{s['messbar']} ({text})"
    return text + (f" [{s['messbar']} von {s['von']} messbar]" if s["messbar"] < s["von"] else "")


def tabelle(v: dict) -> str:
    zeilen = [f"A: Runde {v['a']['runde']}    B: Runde {v['b']['runde']}"]
    zeilen += [f"Umfeld verschieden, {k}: A {json.dumps(a, ensure_ascii=False)} | B {json.dumps(b, ensure_ascii=False)}"
               for k, (a, b) in v["umfeld_unterschiede"].items()]

    def block(titel, zellen):
        zeilen.extend(["", titel, f"  {'':<28} {'A':>24} {'B':>24} {'B - A':>10}"])
        zeilen.extend(f"  {KENNZAHLEN[k][0]:<28} {a:>24} {b:>24} {d:>10}{rest}" for k, a, b, d, rest in zellen)

    for x in v["aufgaben"]:
        block(f"{x['name']} ({x['gruppe']})",
              [(k, _zelle(w["a"], KENNZAHLEN[k][2]), _zelle(w["b"], KENNZAHLEN[k][2]),
                _zahl(w["differenz"], KENNZAHLEN[k][2], True), "") for k, w in x["werte"].items()])
        zeilen += [f"  Hinweis: {h}" for h in x["hinweise"]]
    for titel, werte in (*((f"Gruppe {g}", w) for g, w in v["gruppen"].items()), ("Gesamt", v["gesamt"])):
        if not any(w["aufgaben"] or w["ausgelassen"] for w in werte.values()):
            continue
        block(f"{titel} (Mittel der Aufgaben, Streuung = mittlere Streuung je Aufgabe)",
              [(k, *(_zahl(w[s], KENNZAHLEN[k][2]) for s in "ab"), _zahl(w["differenz"], KENNZAHLEN[k][2], True),
                f"  ohne {', '.join(w['ausgelassen'])}" if w["ausgelassen"] else "") for k, w in werte.items()])
    return "\n".join(zeilen)

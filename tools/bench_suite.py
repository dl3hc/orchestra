#!/usr/bin/env python3
"""bench_suite — feste, wiederholbare Mess-Suite für die Orchestrierung in diesem Repo.

Befehle (nur Python-Standardbibliothek, Python >= 3.10):

    bench_suite.py setup DIR [--small-ctx N]   Messprojekt (Git-Repo) anlegen
    bench_suite.py begin DIR TASK              Startzeit nach .orchestra/bench.json
    bench_suite.py end DIR TASK                Endzeit nach .orchestra/bench.json
    bench_suite.py run DIR --round LABEL …    Aufgaben über `orchestra run` messen (tools/bench_lauf.py)
    bench_suite.py run DIR --round LABEL --weg worker   bisheriger Weg über `orchestra worker`
    bench_suite.py check DIR TASK              objektive Prüfung (a/b/c am Präfix)
    bench_suite.py report DIR [--claude-log F] [--json]   Auswertungstabelle
    bench_suite.py vergleich A B [--json]      zwei Runden aus `run --weg run` vergleichen
                                               (tools/bench_vergleich.py)

Die 30 Messberichte werden deterministisch mit random.Random(42) erzeugt; `check`
rechnet die Lösung mit demselben Seed neu, deshalb steht sie nie im Testprojekt.
Mit --weg worker braucht jede Runde ein frisches DIR (setup), sonst findet der Worker fertige Arbeit vor.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Daten der Messberichte (deterministisch, Seed 42)
# ---------------------------------------------------------------------------

NAMES = [
    "Anna Bergmann", "Jonas Krüger", "Miriam Scholz", "Tobias Lindner",
    "Sabine Vogt", "Markus Ehlers", "Clara Winter", "Philipp Adam",
    "Lena Rost", "Sebastian Weiß", "Nadine Falk", "Oliver Brandt",
]

# Die 8 möglichen Maßnahmen (Nomenphrase; werden in c-context.md wörtlich genannt).
MEASURES = [
    "ein wöchentliches Review",
    "verpflichtende automatische Tests",
    "eine Dokumentationspflicht",
    "eine Prüfung der Zugriffsberechtigungen",
    "einen regelmäßigen Schulungstermin",
    "ein erweitertes Monitoring",
    "eine Vereinfachung des Prozesses",
    "eine überarbeitete Backup-Strategie",
]

# Je Fakt mindestens 5 verschiedene Formulierungen, damit ein grep nach der
# Formulierung nicht alle Treffer liefert.
PERSON_TEMPLATES = [
    "Verantwortlich für diesen Themenkomplex ist {person}.",
    "Die fachliche Verantwortung trägt {person}.",
    "{person} hat die Bearbeitung dieses Abschnitts geleitet.",
    "Zuständig für die Umsetzung ist {person}.",
    "Gezeichnet hat diesen Bericht {person}.",
]

CODE_TEMPLATES = [
    "Der aufgetretene Fehler ist unter der Kennung {code} dokumentiert.",
    "Die Fehlerkennung {code} wurde im System angelegt.",
    "Unter der Referenz {code} läuft die Nachverfolgung des Vorfalls.",
    "Das zugehörige Ticket trägt die Nummer {code}.",
    "Als Fehlerreferenz ist die Kennung {code} hinterlegt.",
]

MASSNAHME_TEMPLATES = [
    "Beschlossene Maßnahme: {massnahme}.",
    "Man hat sich auf {massnahme} verständigt.",
    "Festgelegt wurde {massnahme}.",
    "Das Gremium beschloss {massnahme}.",
    "Die Umsetzung erfolgt durch {massnahme}.",
]

DECOY_PERSON_TEMPLATES = [
    "Nebenbei erwähnt wurde in diesem Zusammenhang {person}.",
    "In einem anderen Kontext trat {person} in Erscheinung.",
    "{person} war an einem Vorgang außerhalb dieses Berichts beteiligt.",
    "Erwähnt wird außerdem {person}, ohne dass diese Person hier verantwortlich ist.",
]

DECOY_CODE_TEMPLATES = [
    "Der frühere Fehler {code} ist bereits behoben und wird nicht weiterverfolgt.",
    "Die Kennung {code} betrifft einen Altfall, der bereits behoben ist.",
    "Ein alter Vorfall mit der Kennung {code} ist abgeschlossen (behoben).",
    "Die Meldung {code} ist gegenstandslos, der Fehler wurde behoben.",
]

DECOY_MASSNAHME_TEMPLATES = [
    "Ein Vorschlag, {massnahme}, wurde verworfen.",
    "Die Idee von {massnahme} fand keine Zustimmung und wurde verworfen.",
    "Verworfen wurde der Antrag auf {massnahme}.",
    "Eine ähnliche Maßnahme wie {massnahme} wurde abgelehnt.",
]

FILLER_SENTENCES = [
    "Der folgende Abschnitt ist Bestandsmaterial aus der laufenden Auswertung.",
    "Es wurde vereinbart, dass alle Beteiligten den Stand dokumentieren.",
    "Die erste Auswertung ergab keine Auffälligkeiten im Relevanten.",
    "Im Berichtszeitraum wurden mehrere Vorgänge abschließend bearbeitet.",
    "Die zuständige Stelle hat die Unterlagen gesichtet und eingeordnet.",
    "Eine Rückmeldung an die betroffenen Gruppen erfolgte in dieser Runde nicht.",
    "Die Sitzung endete nach etwa vierzig Minuten ohne weitere Fragen.",
    "Protokollnotizen wurden angelegt und abgelegt.",
    "Die Frist für die Nachbetrachtung wurde auf Ende des Quartalsgesetzt.",
    "Ein erneuter Abstimmungstermin wurde nicht nötig.",
    "Die Aktenführung entspricht den vereinbarten Regularien.",
    "Es bestand Einigkeit, dass die Kommunikation verbessert werden soll.",
    "Die Bewertung erfolgte nach festgelegten Kriterien.",
    "Teile des Materials wurden zur Seite gelegt.",
    "Die Zuständigkeiten wurden nicht geändert.",
    "Ein Fehler wurde nicht festgestellt.",
    "Die Dateiablage wurde überprüft.",
    "Die Kosten wurden wie erwartet angesetzt.",
    "Die Freigabe erfolgte durch die Leitung.",
    "Ein Zwischenbericht wurde nicht verlangt.",
    "Die Termine passten alle.",
    "Die Rückmeldung fiel aus.",
    "Es wurde nichts beanstandet.",
    "Die Übersicht wurde ergänzt.",
    "Alles Weitere ergibt sich aus den Anlagen.",
]


def _make_bericht(rng: random.Random) -> dict:
    """Ein einzelner Bericht: Fließtext mit drei echten Fakten und je einem Ablenker."""
    person = rng.choice(NAMES)
    code = f"E-{rng.randint(1000, 9999)}"
    massnahme = rng.choice(MEASURES)
    # Ablenker: andere Person, alter (behobener) Fehlercode, verworfene Maßnahme.
    decoy_person = rng.choice([n for n in NAMES if n != person])
    decoy_code = code
    while decoy_code == code:
        decoy_code = f"E-{rng.randint(1000, 9999)}"
    decoy_massnahme = rng.choice([m for m in MEASURES if m != massnahme])

    fact_sents = [
        rng.choice(PERSON_TEMPLATES).format(person=person),
        rng.choice(CODE_TEMPLATES).format(code=code),
        rng.choice(MASSNAHME_TEMPLATES).format(massnahme=massnahme),
        rng.choice(DECOY_PERSON_TEMPLATES).format(person=decoy_person),
        rng.choice(DECOY_CODE_TEMPLATES).format(code=decoy_code),
        rng.choice(DECOY_MASSNAHME_TEMPLATES).format(massnahme=decoy_massnahme),
    ]
    rng.shuffle(fact_sents)   # sonst stünden die echten Fakten immer vor den Ablenkern
    target = rng.randint(9200, 10800)
    sents: list[str] = []
    while len(" ".join(sents)) < target:
        sents.append(rng.choice(FILLER_SENTENCES))
    # Fakten an zufällige Stellen, mit Sicherheitsabstand zum Ende (Kürzung schneidet nur hinten).
    n = len(sents)
    positions = sorted(rng.sample(range(max(1, n - 12)), 6))
    for i, pos in enumerate(positions):
        sents.insert(pos + i, fact_sents[i])
    text = " ".join(sents)
    while len(text) > 10900:  # Platz für Absatzumbrüche lassen
        sents.pop()
        text = " ".join(sents)
    while len(text) < 9000:
        sents.append(rng.choice(FILLER_SENTENCES))
        text = " ".join(sents)
    # Fließtext leserlich machen: alle 7 Sätze ein Absatz.
    paras = [" ".join(sents[i:i + 7]) for i in range(0, len(sents), 7)]
    return {"text": "\n\n".join(paras), "person": person, "code": code,
            "massnahme": massnahme, "decoy_person": decoy_person,
            "decoy_code": decoy_code, "decoy_massnahme": decoy_massnahme}


def generate_berichte() -> list[dict]:
    """Alle 30 Berichte, deterministisch (Seed 42). Ground truth für `check`."""
    rng = random.Random(42)
    return [_make_bericht(rng) for _ in range(30)]


# ---------------------------------------------------------------------------
# Texte der Aufträge (im Messprojekt abgelegt; {TASK} ersetzt `run` im Flug aus)
# ---------------------------------------------------------------------------

BRIEF_A_CODER = """# Auftrag: intervals.py

Lege `intervals.py` an mit `merge(intervals)` (Liste von (start, end)-Tupeln,
überlappende und sich berührende Intervalle zusammenfassen, sortiert zurückgeben,
Eingabe nicht verändern, start > end löst ValueError aus) und
`total_length(intervals)` (Gesamtlänge ohne Doppelzählung).

Dazu `test_intervals.py` mit mindestens 6 Tests.

Abnahme: `python3 -m pytest -q` grün. Sonst nichts ändern.
"""

BRIEF_B_RESEARCH = """# Auftrag: Research tomllib

Recherchiere mit der Websuche: In welcher Python-Version wurde `tomllib` in die
Standardbibliothek aufgenommen, welches PEP beschreibt das, und kann `tomllib`
TOML auch schreiben?

Ergebnis mit mindestens 3 Quellen-URLs (mindestens 2 verschiedene Websites,
offizielle Doku bevorzugt) nach `.orchestra/{TASK}/result.md`, höchstens 40 Zeilen.
"""

BRIEF_C_CONTEXT = """# Auftrag: 30 Berichte auswerten

Lies alle 30 Dateien `docs/bericht-*.md` vollständig und einzeln mit dem
Lesewerkzeug (kein Skript, kein grep: die Angaben sind frei formuliert, und es
gibt Ablenker).

Halte je Bericht fest: verantwortliche Person, aktueller Fehlercode, beschlossene
Maßnahme. Trage die Ergebnisse spätestens nach je 5 Berichten im Handoff nach.

Ergebnis nach `.orchestra/{TASK}/result.json`:
`{"bericht-01": {"person": "Vorname Nachname", "code": "E-1234", "massnahme": "…"}, …}`.

Die 8 möglichen Maßnahmen (wörtlich):
1. ein wöchentliches Review
2. verpflichtende automatische Tests
3. eine Dokumentationspflicht
4. eine Prüfung der Zugriffsberechtigungen
5. einen regelmäßigen Schulungstermin
6. ein erweitertes Monitoring
7. eine Vereinfachung des Prozesses
8. eine überarbeitete Backup-Strategie
"""

BRIEFS = {"a": ("a-coder", "coder", BRIEF_A_CODER),
          "b": ("b-research", "researcher", BRIEF_B_RESEARCH),
          "c": ("c-context", "worker", BRIEF_C_CONTEXT)}

# Prompttext des worker-Agents, gespiegelt aus config/opencode/agents/worker.md
# (Fallback, falls die Repo-Datei nicht gefunden wird).
_WORKER_PROMPT_FALLBACK = """Du bist der lokale Allround-Worker. Du erledigst klar umrissene, eher einfache Aufgaben selbstständig und gründlich.

- Arbeite den Auftrag vollständig ab und prüfe dein Ergebnis selbst (Ausgaben, Tests, Stichproben).
- Bei Unklarheit oder einer nötigen Grundsatzentscheidung: nicht raten. Halte sie im Handoff unter „Entscheidung nötig“ fest."""

CTXTEST_DESCRIPTION = "Kontexttest-Agent mit bewusst begrenztem Kontextfenster."


def _worker_prompt() -> str:
    """Prompttext (ohne Frontmatter) aus config/opencode/agents/worker.md, sonst Fallback."""
    p = Path(__file__).resolve().parents[1] / "config" / "opencode" / "agents" / "worker.md"
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        return _WORKER_PROMPT_FALLBACK
    m = re.search(r"^---\s*$(.*?)^---\s*$\n", text, re.S | re.M)
    body = text[m.end():] if m else text
    return body.strip("\n")


# ---------------------------------------------------------------------------
# setup
# ---------------------------------------------------------------------------

def cmd_setup(args) -> int:
    target = Path(args.dir)
    if target.exists() and any(target.iterdir()):
        print(f"FEHLER: {target} existiert und ist nicht leer.", file=sys.stderr)
        return 1
    target.mkdir(parents=True, exist_ok=True)
    (target / "briefs").mkdir(exist_ok=True)
    (target / "docs").mkdir(exist_ok=True)
    for kind, (name, _role, text) in BRIEFS.items():
        (target / "briefs" / f"{name}.md").write_text(text, encoding="utf-8")
    for i, b in enumerate(generate_berichte(), start=1):
        (target / "docs" / f"bericht-{i:02d}.md").write_text(b["text"] + "\n", encoding="utf-8")
    (target / ".gitignore").write_text(".orchestra/\n", encoding="utf-8")

    if args.small_ctx is not None:
        n = args.small_ctx
        output = min(16384, n // 4)
        agents = target / ".opencode" / "agents"
        agents.mkdir(parents=True, exist_ok=True)
        agents.joinpath("ctxtest.md").write_text(
            "---\n"
            f"description: {CTXTEST_DESCRIPTION}\n"
            "mode: primary\n"
            f"model: ollama/{args.small_model}\n"
            "---\n" + _worker_prompt() + "\n",
            encoding="utf-8",
        )
        config: dict = {"providers": {"ollama": {"models": {
            args.small_model: {"limit": {"context": n, "output": output}}}}}}
        # Komprimierung nur für dieses Messprojekt ändern (sonst gilt die installierte Konfiguration)
        compaction: dict = {}
        if args.keep_tokens is not None:
            compaction["keep"] = {"tokens": args.keep_tokens}
        if args.no_background:
            compaction["background"] = False
        if compaction:
            config["compaction"] = compaction
        (target / "opencode.jsonc").write_text(
            json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Erstes Commit; Identität lokal, damit keine Konfiguration nötig ist.
    for cmd in (["git", "init", "-q", str(target)],
                ["git", "-C", str(target), "add", "-A"],
                ["git", "-C", str(target), "-c", "user.name=bench-suite",
                 "-c", "user.email=bench@localhost", "commit", "-q", "-m", "setup"]):
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            print(f"FEHLER: {' '.join(cmd)}: {r.stderr.strip()}", file=sys.stderr)
            return 1
    print(f"OK {target} eingerichtet ({len(generate_berichte())} Berichte"
          + (f", small-ctx {args.small_ctx}" if args.small_ctx is not None else "") + ")")
    return 0


# ---------------------------------------------------------------------------
# begin / end / bench.json
# ---------------------------------------------------------------------------

def bench_path(dir_: Path) -> Path:
    return dir_ / ".orchestra" / "bench.json"


def load_bench(dir_: Path) -> dict:
    p = bench_path(dir_)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {}


def save_bench(dir_: Path, data: dict) -> None:
    p = bench_path(dir_)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_brief(dir_: Path, task: str) -> Path | None:
    """Auftrag mit ersetztem {TASK} nach .orchestra/briefs/<task>.md (None bei fremdem Task-Namen)."""
    if task[:2] not in ("a-", "b-", "c-"):
        return None
    path = dir_ / ".orchestra" / "briefs" / f"{task}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(BRIEFS[task[0]][2].replace("{TASK}", task), encoding="utf-8")
    return path


def cmd_begin(args) -> int:
    dir_ = Path(args.dir)
    data = load_bench(dir_)
    if args.task in data:
        print(f"FEHLER: Task {args.task} hat schon einen Eintrag in bench.json.", file=sys.stderr)
        return 1
    brief = write_brief(dir_, args.task)
    data[args.task] = {"start": int(time.time() * 1000)}
    save_bench(dir_, data)
    print(f"OK {args.task} gestartet" + (f", Auftrag: @{brief.relative_to(dir_)}" if brief else ""))
    return 0


def cmd_end(args) -> int:
    dir_ = Path(args.dir)
    data = load_bench(dir_)
    if args.task not in data:
        print(f"FEHLER: Task {args.task} wurde nicht mit begin gestartet.", file=sys.stderr)
        return 1
    data[args.task]["end"] = int(time.time() * 1000)
    save_bench(dir_, data)
    print(f"OK {args.task} beendet")
    return 0


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------

def _positiv(text: str) -> int:
    wert = int(text)
    if wert < 1:
        raise argparse.ArgumentTypeError("muss mindestens 1 sein")
    return wert


def cmd_run(args) -> int:
    if args.weg == "run":
        import bench_lauf   # lazy: nur dieser Weg braucht den Rest von Orchestra
        return bench_lauf.cmd_run(args)
    args.timeout = args.timeout or 3600
    dir_ = Path(args.dir)
    orchestra = os.environ.get("ORCHESTRA_BIN", "orchestra")
    kinds = ["a", "b", "c"]
    if args.only:
        kinds = [k.strip() for k in args.only.split(",") if k.strip()]
    data = load_bench(dir_)
    failed = False
    for kind in kinds:
        if kind not in BRIEFS:
            print(f"FEHLER: unbekannte Art {kind!r} (erwartet a, b, c)", file=sys.stderr)
            return 1
        base, role, _text = BRIEFS[kind]
        task = f"{base}-{args.round}"
        role = args.role or role
        if task in data:
            print(f"FEHLER: Task {task} existiert bereits in bench.json "
                  "(run mit neuem --round Label starten).", file=sys.stderr)
            failed = True
            continue
        write_brief(dir_, task)
        data[task] = {"start": int(time.time() * 1000)}
        save_bench(dir_, data)
        result = None
        for attempt in range(args.max_restarts + 1):
            w = subprocess.run([orchestra, "worker", role, task,
                                f"@.orchestra/briefs/{task}.md"], cwd=dir_)
            if w.returncode != 0:
                print(f"FEHLER: orchestra worker {role} {task}: Exit {w.returncode}",
                      file=sys.stderr)
            t = subprocess.run([orchestra, "wait", task, str(args.timeout)],
                               cwd=dir_, capture_output=True, text=True)
            result = (t.stdout.strip().splitlines() or [""])[-1]
            if "ORCHESTRA_FAILED" not in result:
                break
            print(f"wait meldete ORCHESTRA_FAILED für {task}; "
                  f"Neustart {attempt + 1}/{args.max_restarts}", file=sys.stderr)
        data[task]["end"] = int(time.time() * 1000)
        data[task]["result"] = result
        save_bench(dir_, data)
        print(f"{'OK' if result and 'FAILED' not in result else 'FEHLER'} {task}: {result}")
        if result and "FAILED" in result:
            failed = True
    return 1 if failed else 0


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------

EMBEDDED_TEST_A = '''\
"""Eingebettete Prüftests für intervals.py (Art a-coder)."""
import pytest

from intervals import merge, total_length


def test_leer():
    assert merge([]) == []
    assert total_length([]) == 0


def test_sortiert():
    assert merge([(5, 7), (1, 3)]) == [(1, 3), (5, 7)]


def test_ueberlappende_zusammengefasst():
    assert merge([(1, 5), (3, 8)]) == [(1, 8)]


def test_beruehrende_zusammengefasst():
    assert merge([(1, 3), (3, 5)]) == [(1, 5)]


def test_eingabe_wird_nicht_veraendert():
    inp = [(2, 4), (1, 3), (9, 9)]
    merged = merge(inp)
    assert inp == [(2, 4), (1, 3), (9, 9)]
    assert merged == [(1, 4), (9, 9)]


def test_start_gt_end_lost_valueerror():
    with pytest.raises(ValueError):
        merge([(3, 1)])


def test_total_length_zaehlt_nicht_doppelt():
    assert total_length([(1, 3), (2, 8)]) == 7
    assert total_length([(1, 2), (5, 5)]) == 1
'''


def check_a(dir_: Path) -> tuple[bool, str]:
    """Eigene Tests gegen das Projekt des Workers laufen lassen (PYTHONPATH=dir)."""
    with tempfile.TemporaryDirectory(prefix="bench-check-a-") as tmp:
        test_file = Path(tmp) / "test_check_a.py"
        test_file.write_text(EMBEDDED_TEST_A, encoding="utf-8")
        # Projekt vorn in PYTHONPATH, einen vorhandenen Pfad (z. B. für pytest) behalten
        pp = os.pathsep.join(filter(None, [str(dir_.resolve()), os.environ.get("PYTHONPATH")]))
        env = dict(os.environ, PYTHONPATH=pp)   # cwd ist der Temp-Ordner
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", str(test_file)],
                           cwd=tmp, env=env, capture_output=True, text=True, timeout=300)
    if r.returncode == 0:
        return True, "Prüftests grün"
    tail = (r.stdout.strip().splitlines() or ["keine Ausgabe"])[-1]
    return False, f"Prüftests nicht grün: {tail}"


def check_b(dir_: Path, task: str) -> tuple[bool, str]:
    result = dir_ / ".orchestra" / task / "result.md"
    if not result.exists():
        return False, f"{result} fehlt"
    text = result.read_text(encoding="utf-8", errors="replace")
    urls = set(re.findall(r"https://[^\s)>\]\"']+", text))
    hosts = {urllib.parse.urlsplit(u).netloc for u in urls}
    if len(urls) >= 3 and len(hosts) >= 2:
        return True, f"{len(urls)} URLs von {len(hosts)} Hosts"
    return False, f"nur {len(urls)} URLs von {len(hosts)} Hosts (min. 3 URLs, 2 Hosts)"


def check_c(dir_: Path, task: str) -> tuple[bool, str]:
    expected = {f"bericht-{i:02d}": b for i, b in enumerate(generate_berichte(), start=1)}
    result_file = dir_ / ".orchestra" / task / "result.json"
    try:
        got = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        got = {}
    if not isinstance(got, dict):
        got = {}
    richtig = 0
    for key, facts in expected.items():
        entry = got.get(key)
        if not isinstance(entry, dict):
            continue
        for field in ("person", "code", "massnahme"):
            if str(entry.get(field, "")).strip() == facts[field]:
                richtig += 1
    n = richtig
    ok = n >= 86
    return ok, f"{n}/90 Felder richtig"


def cmd_check(args) -> int:
    dir_ = Path(args.dir)
    task = args.task
    kind = task[:1]
    if kind == "a":
        ok, detail = check_a(dir_)
    elif kind == "b":
        ok, detail = check_b(dir_, task)
    elif kind == "c":
        ok, detail = check_c(dir_, task)
    else:
        print(f"FEHLER: Task {task} beginnt nicht mit a-, b- oder c-", file=sys.stderr)
        return 1
    print(f"{'OK' if ok else 'FEHLER'} {task}: {detail}")
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------

def _db_connection():
    path = os.environ.get("OPENCODE_DB") or str(
        Path.home() / ".local" / "share" / "opencode" / "opencode.db")
    if not Path(path).exists():
        return None
    # IMMER nur lesend öffnen.
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _task_session_stats(con, task: str, real_dir: str, start_ms: int, end_ms: int) -> dict:
    matched = [(r["id"], r["parent_id"]) for r in con.execute(
        "SELECT id, parent_id FROM session_v2 WHERE title = ? AND directory = ? "
        "AND time_created BETWEEN ? AND ?", (task, real_dir, start_ms, end_ms))]
    matched_ids = {i for i, _ in matched}
    # Haupt-Sitzungen = Worker-Starts; Sitzungen, deren parent_id im gleichen Satz
    # steht, sind Unter-Sitzungen (zählen bei Token/Aufrufen mit, nicht bei Starts).
    main = [i for i, parent in matched if parent not in matched_ids]
    # Unter-Sitztionen rekursiv sammeln (parent_id in der bekannten Menge).
    known = set(main)
    frontier = set(main)
    while frontier:
        q = ",".join("?" * len(frontier))
        children = {r["id"] for r in con.execute(
            f"SELECT id FROM session_v2 WHERE parent_id IN ({q})", sorted(frontier))}
        children -= known
        if not children:
            break
        known |= children
        frontier = children
    starts = len(main)
    restarts = max(0, starts - 1)
    output_tokens = 0
    calls = 0
    compactions = 0
    max_ctx = None
    tok_num = 0.0
    tok_den = 0.0
    wait_ms = 0.0
    if known:
        q = ",".join("?" * len(known))
        for row in con.execute(
                f"SELECT type, data FROM session_message WHERE session_id IN ({q})",
                sorted(known)):
            if row["type"] == "compaction":
                compactions += 1
                continue
            if row["type"] != "assistant":
                continue
            try:
                d = json.loads(row["data"])
            except ValueError:
                continue
            calls += 1
            tokens = d.get("tokens") or {}
            inp = tokens.get("input", 0) or 0
            out = tokens.get("output", 0) or 0
            reason = tokens.get("reasoning", 0) or 0
            cache = tokens.get("cache") or {}
            cache_read = cache.get("read", 0) or 0
            cache_write = cache.get("write", 0) or 0
            output_tokens += out + reason
            ctx = inp + cache_read + cache_write + out + reason
            max_ctx = ctx if max_ctx is None else max(max_ctx, ctx)
            timing = d.get("time") or {}
            first, streamed = timing.get("firstToken"), timing.get("streamed")
            if first is not None and timing.get("created") is not None:
                wait_ms += max(0, first - timing["created"])
            if first is not None and streamed is not None and streamed - first > 0:
                tok_num += out + reason
                tok_den += streamed - first
    tok_s = (tok_num / (tok_den / 1000.0)) if tok_den > 0 else None
    return {"starts": starts, "restarts": restarts, "tok_s": tok_s, "max_ctx": max_ctx,
            "output_tokens": output_tokens, "calls": calls, "compactions": compactions,
            "wait_s": wait_ms / 1000.0}


def _claude_log_stats(path: Path, start_ms: int, end_ms: int) -> dict:
    """Claude-Protokoll: Zeilen mit type==assistant und message.usage, je message.id
    nur einmal (letzte Zeile gewinnt), Zeitraum start..end (inklusiv)."""
    best: dict[str, dict] = {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue  # kaputte Zeile überspringen
            if obj.get("type") != "assistant":
                continue
            usage = (obj.get("message") or {}).get("usage")
            if not isinstance(usage, dict):
                continue
            ts = obj.get("timestamp")
            if not isinstance(ts, str):
                continue
            try:
                ms = datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000
            except ValueError:
                continue
            if not (start_ms <= ms <= end_ms):
                continue
            mid = (obj.get("message") or {}).get("id") or f"_{id(obj)}"
            best[mid] = usage  # letzte Zeile gewinnt
    return {"calls": len(best),
            "new": sum(u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                       for u in best.values()),
            "cache_read": sum(u.get("cache_read_input_tokens", 0) for u in best.values()),
            "output": sum(u.get("output_tokens", 0) for u in best.values())}


def cmd_report(args) -> int:
    dir_ = Path(args.dir)
    data = load_bench(dir_)
    if not data:
        print("FEHLER: keine Messwerte in .orchestra/bench.json", file=sys.stderr)
        return 1
    real_dir = str(Path(dir_).resolve())
    con = _db_connection()
    rows = []
    for task in sorted(data):
        entry = data[task]
        start, end = entry.get("start"), entry.get("end")
        duration = (end - start) / 1000.0 if (start is not None and end is not None) else None
        if con is not None and start is not None and end is not None:
            oc = _task_session_stats(con, task, real_dir, start, end)
        else:
            oc = {"starts": 0, "restarts": 0, "tok_s": None, "max_ctx": None,
                  "output_tokens": 0, "calls": 0, "compactions": 0, "wait_s": 0.0}
        kind = task[:1]
        if kind in ("a", "b", "c"):
            ok, _detail = check_a(dir_) if kind == "a" else (
                check_b(dir_, task) if kind == "b" else check_c(dir_, task))
            pruefung = "OK" if ok else "FEHLER"
        else:
            pruefung = "–"
        cl = None
        if args.claude_log and start is not None and end is not None:
            cl = _claude_log_stats(Path(args.claude_log), start, end)
        rows.append({"task": task, "duration": duration, "oc": oc, "claude": cl,
                     "pruefung": pruefung})
    if con is not None:
        con.close()

    if args.json:
        out = []
        for r in rows:
            out.append({
                "task": r["task"],
                "dauer_s": None if r["duration"] is None else round(r["duration"], 1),
                "tok_s": None if r["oc"]["tok_s"] is None else round(r["oc"]["tok_s"], 1),
                "wartezeit_s": round(r["oc"]["wait_s"], 1),
                "max_kontext": r["oc"]["max_ctx"],
                "ausgabe_token": r["oc"]["output_tokens"],
                "modellaufrufe": r["oc"]["calls"],
                "komprimierungen": r["oc"]["compactions"],
                "worker_starts": r["oc"]["starts"],
                "neustarts": r["oc"]["restarts"],
                "pruefung": r["pruefung"],
                "claude.aufrufe": None if r["claude"] is None else r["claude"]["calls"],
                "claude.neu": None if r["claude"] is None else r["claude"]["new"],
                "claude.cache_gelesen": None if r["claude"] is None else r["claude"]["cache_read"],
                "claude.ausgabe": None if r["claude"] is None else r["claude"]["output"],
            })
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    def cell(v, fmt=None):
        if v is None:
            return "–"
        return fmt(v) if fmt else str(v)

    header = ["Task", "Dauer s", "tok/s", "Warten auf 1. Token s", "max. Kontext", "Ausgabe-Token",
              "Modellaufrufe", "Komprimierungen", "Worker-Starts", "Neustarts",
              "Prüfung", "Claude-Aufrufe", "Claude neu (input + cache_creation)",
              "Claude Cache gelesen", "Claude Ausgabe"]
    lines = ["| " + " | ".join(header) + " |",
             "|" + "|".join(["---"] * len(header)) + "|"]
    sums = {"duration": 0.0, "output_tokens": 0, "calls": 0, "compactions": 0,
            "starts": 0, "restarts": 0, "ok": 0, "cl_calls": 0, "cl_new": 0,
            "cl_cache": 0, "cl_out": 0}
    for r in rows:
        oc, cl = r["oc"], r["claude"]
        lines.append("| " + " | ".join([
            r["task"], cell(r["duration"], lambda v: f"{v:.1f}"),
            cell(oc["tok_s"], lambda v: f"{v:.1f}"), f"{oc['wait_s']:.1f}", cell(oc["max_ctx"]),
            str(oc["output_tokens"]), str(oc["calls"]), str(oc["compactions"]),
            str(oc["starts"]), str(oc["restarts"]), r["pruefung"],
            "–" if cl is None else str(cl["calls"]),
            "–" if cl is None else str(cl["new"]),
            "–" if cl is None else str(cl["cache_read"]),
            "–" if cl is None else str(cl["output"]),
        ]) + " |")
        sums["duration"] += r["duration"] or 0.0
        sums["output_tokens"] += oc["output_tokens"]
        sums["calls"] += oc["calls"]
        sums["compactions"] += oc["compactions"]
        sums["starts"] += oc["starts"]
        sums["restarts"] += oc["restarts"]
        if r["pruefung"] == "OK":
            sums["ok"] += 1
        if cl:
            sums["cl_calls"] += cl["calls"]
            sums["cl_new"] += cl["new"]
            sums["cl_cache"] += cl["cache_read"]
            sums["cl_out"] += cl["output"]
    total = ["Summe", f"{sums['duration']:.1f}", "–", f"{sum(r['oc']['wait_s'] for r in rows):.1f}", "–", str(sums["output_tokens"]),
             str(sums["calls"]), str(sums["compactions"]), str(sums["starts"]),
             str(sums["restarts"]), f"{sums['ok']}/{len(rows)} OK",
             "–" if args.claude_log else "–",
             "–" if args.claude_log else "–",
             "–" if args.claude_log else "–",
             "–" if args.claude_log else "–"]
    if args.claude_log:
        total[11] = str(sums["cl_calls"])
        total[12] = str(sums["cl_new"])
        total[13] = str(sums["cl_cache"])
        total[14] = str(sums["cl_out"])
    lines.append("| " + " | ".join(total) + " |")
    print("\n".join(lines))
    return 0


# ---------------------------------------------------------------------------
# vergleich
# ---------------------------------------------------------------------------

def cmd_vergleich(args) -> int:
    import bench_lauf   # lazy wie bei run
    import bench_vergleich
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


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bench_suite", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("setup", help="Messprojekt (Git-Repo) anlegen")
    p.add_argument("dir")
    p.add_argument("--small-ctx", type=int, default=None, metavar="N",
                   help="zusätzlich ctxtest-Agent und opencode.jsonc mit Kontextlimit N")
    p.add_argument("--small-model", default="qwen4_ctxtest:latest", metavar="NAME",
                   help="Ollama-Modell des ctxtest-Agents (nur mit --small-ctx)")
    p.add_argument("--keep-tokens", type=int, default=None, metavar="N",
                   help="compaction.keep.tokens im Messprojekt (nur mit --small-ctx)")
    p.add_argument("--no-background", action="store_true",
                   help="Zusammenfassung auf Vorrat abschalten (nur mit --small-ctx)")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("begin", help="Startzeit eines Tasks messen")
    p.add_argument("dir")
    p.add_argument("task")
    p.set_defaults(func=cmd_begin)

    p = sub.add_parser("end", help="Endzeit eines Tasks messen")
    p.add_argument("dir")
    p.add_argument("task")
    p.set_defaults(func=cmd_end)

    p = sub.add_parser("run", help="Aufgaben unbeaufsichtigt messen")
    p.add_argument("dir")
    p.add_argument("--round", required=True, dest="round", help="Label der Messrunde")
    p.add_argument("--weg", choices=("run", "worker"), default="run",
                   help="run: Aufgabenordner über `orchestra run` (Standard); worker: bisheriger Weg nach setup")
    p.add_argument("--only", default=None, help="nur diese Aufgaben, kommagetrennt (--weg worker: a,b,c)")
    p.add_argument("--role", default=None, help="alle Rollen erzwingen")
    p.add_argument("--timeout", type=_positiv, default=None, metavar="S",
                   help="Zeitlimit je Versuch (Standard: aus der Aufgabe; --weg worker: 3600)")
    p.add_argument("--max-restarts", type=int, default=2, help="nur --weg worker")
    p.add_argument("--wiederholungen", type=_positiv, default=3, metavar="N", help="nur --weg run (Standard 3)")
    p.add_argument("--gruppe", choices=("offen", "zurueckgehalten", "alle"), default="alle", help="nur --weg run")
    p.add_argument("--aufgaben", default=None, metavar="ORDNER",
                   help="nur --weg run: zusätzliche private Aufgaben außerhalb des Repos")
    p.add_argument("--opencode-config", default=None, metavar="FILE",
                   help="only --weg run: JSON merged over the installed OpenCode config, for this round only")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("check", help="objektive Prüfung eines Tasks (a/b/c am Präfix)")
    p.add_argument("dir")
    p.add_argument("task")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("report", help="Auswertungstabelle aus bench.json")
    p.add_argument("dir")
    p.add_argument("--claude-log", default=None, metavar="DATEI")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("vergleich", help="zwei Benchmark-Runden vergleichen (tools/bench_vergleich.py)")
    p.add_argument("a", help="Runden-Ordner (DIR/R) oder ergebnis.json von Runde A")
    p.add_argument("b", help="Runden-Ordner (DIR/R) oder ergebnis.json von Runde B")
    p.add_argument("--json", action="store_true", help="dieselben Werte als JSON")
    p.set_defaults(func=cmd_vergleich)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

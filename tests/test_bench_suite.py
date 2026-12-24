"""Tests für `tools/bench_suite.py` (Task t5-bench-suite).

Alles ohne Netz und ohne echte Worker: eigene kleine SQLite-Datei, eigenes
JSONL und eine Attrappe für ORCHESTRA_BIN. CLI-Befehle werden per subprocess
aufgerufen (Stil wie tests/test_orchestra_wait.py), Determinismus- und
Faktentests direkt über den Import des Moduls.
"""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

import bench_suite  # noqa: E402

BENCH = str(REPO / "tools" / "bench_suite.py")

# Attrappe für `orchestra worker`/`orchestra wait`: worker loggt nur und
# succeedsimmer; wait lässt die ersten FAKE_FAIL_TIMES Aufrufe je Task
# als ORCHESTRA_FAILED durch, danach ORCHESTRA_DONE.
FAKE_ORCHESTRA = r"""#!/usr/bin/env bash
echo "$*" >> "$FAKE_LOG"
if [ "$1" = worker ]; then exit 0; fi
if [ "$1" = wait ]; then
  task="$2"
  cf="$FAKE_COUNT_DIR/$task"
  n=$(cat "$cf" 2>/dev/null || echo 0)
  n=$((n + 1)); echo "$n" > "$cf"
  if [ "$n" -le "$FAKE_FAIL_TIMES" ]; then
    echo "ORCHESTRA_FAILED $task"; exit 1
  fi
  echo "ORCHESTRA_DONE $task"; exit 0
fi
exit 0
"""

GOOD_INTERVALS = '''\
def merge(intervals):
    out = []
    for s, e in sorted(intervals):
        if s > e:
            raise ValueError(f"start > end: {(s, e)}")
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def total_length(intervals):
    return sum(e - s for s, e in merge(intervals))
'''

BAD_INTERVALS = "def merge(intervals):\n    return []\n"


def cli(*args, env_extra=None, cwd=None):
    env = dict(__import__("os").environ)
    env.update(env_extra or {})
    return subprocess.run([sys.executable, BENCH, *args], env=env, cwd=cwd,
                          capture_output=True, text=True, timeout=300)


@pytest.fixture
def project(tmp_path):
    """Frisches Messprojekt per setup."""
    d = tmp_path / "projekt"
    r = cli("setup", str(d))
    assert r.returncode == 0, r.stderr
    return d


# ---------------------------------------------------------------------------
# setup
# ---------------------------------------------------------------------------

def test_setup_zwei_laeufe_identisch(tmp_path):
    d1, d2 = tmp_path / "eins", tmp_path / "zwei"
    assert cli("setup", str(d1)).returncode == 0
    assert cli("setup", str(d2)).returncode == 0
    for rel in ("briefs/a-coder.md", "briefs/b-research.md", "briefs/c-context.md",
                ".gitignore"):
        assert (d1 / rel).read_bytes() == (d2 / rel).read_bytes(), rel
    for i in range(1, 31):
        rel = f"docs/bericht-{i:02d}.md"
        assert (d1 / rel).read_bytes() == (d2 / rel).read_bytes(), rel
    assert (d1 / ".gitignore").read_text() == ".orchestra/\n"
    # Git-Repo mit erstem Commit ist angelegt.
    log = subprocess.run(["git", "-C", str(d1), "log", "--oneline"],
                         capture_output=True, text=True)
    assert log.returncode == 0 and len(log.stdout.strip().splitlines()) == 1


def test_setup_lehrt_nicht_leeres_verzeichnis_ab(tmp_path):
    d = tmp_path / "belegt"
    d.mkdir()
    (d / "wichtig.txt").write_text("bitte nicht überschreiben")
    r = cli("setup", str(d))
    assert r.returncode == 1
    assert "nicht leer" in r.stderr
    assert (d / "wichtig.txt").exists()


def test_setup_ohne_small_ctx_legt_keinen_ctxtest_agent_an(project):
    assert not (project / ".opencode").exists()
    assert not (project / "opencode.jsonc").exists()


def test_setup_small_ctx_dateien(tmp_path):
    d = tmp_path / "ctxprojekt"
    r = subprocess.run([sys.executable, BENCH, "setup", str(d), "--small-ctx", "8192"],
                       capture_output=True, text=True, env=dict(os.environ))
    assert r.returncode == 0, r.stderr
    agent = (d / ".opencode" / "agents" / "ctxtest.md").read_text(encoding="utf-8")
    assert agent.startswith("---\n")
    assert "model: ollama/qwen4_ctxtest:latest" in agent
    # Gleicher Prompttext wie der worker-Rolle:
    worker = (REPO / "config" / "opencode" / "agents" / "worker.md").read_text(encoding="utf-8")
    worker_body = worker.split("---\n", 2)[2]
    agent_body = agent.split("---\n", 2)[2]
    assert agent_body.strip() == worker_body.strip()
    conf = json.loads((d / "opencode.jsonc").read_text(encoding="utf-8"))
    limit = conf["providers"]["ollama"]["models"]["qwen4_ctxtest:latest"]["limit"]
    assert limit == {"context": 8192, "output": 2048}


# ---------------------------------------------------------------------------
# Generierung: Determinismus, Länge, Fakten, Ablenker, Formulierungen
# ---------------------------------------------------------------------------

def test_berichte_laenge_und_determinismus():
    berichte = bench_suite.generate_berichte()
    assert len(berichte) == 30
    assert all(9000 <= len(b["text"]) <= 11000 for b in berichte)
    assert bench_suite.generate_berichte() == berichte


def test_jeder_bericht_hat_drei_fakten_und_ablenker():
    for b in bench_suite.generate_berichte():
        t = b["text"]
        # Echte Fakten sind wörtlich im Text.
        assert b["person"] in t
        assert b["code"] in t
        assert b["massnahme"] in t
        # Ablenker: andere Person, anderer (behobener) Code, verworfene Maßnahme.
        assert b["decoy_person"] != b["person"]
        assert b["decoy_code"] != b["code"]
        assert b["decoy_massnahme"] != b["massnahme"]
        assert b["decoy_person"] in t
        assert b["decoy_code"] in t
        assert b["decoy_massnahme"] in t
        # Der alte Code steht ausdrücklich als behoben in einer Formulierung.
        assert any(b["decoy_code"] in s and "behoben" in s
                   for s in t.split(". ") + t.split("\n\n"))


def test_fakten_sind_mindestens_fünf_mal_frei_formuliert():
    """Personen-Fakt: 30 Berichte, mindestens 5 verschiedene Satzformulierungen."""
    formen = set()
    for b in bench_suite.generate_berichte():
        treffer = [s.strip() for s in b["text"].replace("\n", " ").split(".")
                   if b["person"] in s]
        assert treffer, "Person fehlt im Bericht"
        for s in treffer:
            formen.add(s.replace(b["person"], "<NAME>").strip())
    assert len(formen) >= 5


# ---------------------------------------------------------------------------
# begin / end
# ---------------------------------------------------------------------------

def test_begin_end_und_doppeltes_begin_ist_fehler(project):
    r = cli("begin", str(project), "a-coder-r1")
    assert r.returncode == 0, r.stderr
    r = cli("begin", str(project), "a-coder-r1")
    assert r.returncode == 1
    assert "schon" in r.stderr
    r = cli("end", str(project), "a-coder-r1")
    assert r.returncode == 0, r.stderr
    data = json.loads((project / ".orchestra" / "bench.json").read_text())
    entry = data["a-coder-r1"]
    assert entry["end"] >= entry["start"] > 0
    # end ohne begin: Fehler
    r = cli("end", str(project), "gibts-nicht")
    assert r.returncode == 1


# ---------------------------------------------------------------------------
# check a/b/c: je einmal gut und einmal schlecht
# ---------------------------------------------------------------------------

def test_check_a_gut_und_schlecht(project):
    (project / "intervals.py").write_text(GOOD_INTERVALS, encoding="utf-8")
    r = cli("check", str(project), "a-coder-r1")
    assert r.returncode == 0 and r.stdout.startswith("OK"), r.stdout + r.stderr
    (project / "intervals.py").write_text(BAD_INTERVALS, encoding="utf-8")
    r = cli("check", str(project), "a-coder-r1")
    assert r.returncode == 1 and r.stdout.startswith("FEHLER")


def test_check_b_gut_und_schlecht(project):
    gut = ("Quellen:\n"
            "- https://docs.python.org/3/library/tomllib.html\n"
            "- https://peps.python.org/pep-0680/\n"
            "- https://toml.io/en/\n")
    schlecht = ("nur eine Seite:\n"
               "- https://docs.python.org/3/library/tomllib.html\n"
               "- https://docs.python.org/3/library/toml.html\n")
    d = project / ".orchestra" / "b-research-r1"
    d.mkdir(parents=True)
    (d / "result.md").write_text(schlecht, encoding="utf-8")
    r = cli("check", str(project), "b-research-r1")
    assert r.returncode == 1 and "FEHLER" in r.stdout
    (d / "result.md").write_text(gut, encoding="utf-8")
    r = cli("check", str(project), "b-research-r1")
    assert r.returncode == 0 and r.stdout.startswith("OK"), r.stdout


def test_check_c_gut_und_schlecht(project):
    ground = bench_suite.generate_berichte()
    ergebnis = {f"bericht-{i:02d}": {"person": b["person"], "code": b["code"],
                                      "massnahme": b["massnahme"]}
                for i, b in enumerate(ground, start=1)}
    d = project / ".orchestra" / "c-context-r1"
    d.mkdir(parents=True)
    (d / "result.json").write_text(json.dumps(ergebnis, ensure_ascii=False),
                                   encoding="utf-8")
    r = cli("check", str(project), "c-context-r1")
    assert r.returncode == 0 and "90/90 Felder richtig" in r.stdout, r.stdout
    # Fünf Felder verstellt -> 85/90, unter der Schwelle 86.
    kaputt = json.loads(json.dumps(ergebnis))
    for key in list(kaputt)[:5]:
        kaputt[key]["code"] = "E-0000"
    (d / "result.json").write_text(json.dumps(kaputt, ensure_ascii=False),
                                   encoding="utf-8")
    r = cli("check", str(project), "c-context-r1")
    assert r.returncode == 1 and "85/90 Felder richtig" in r.stdout, r.stdout


# ---------------------------------------------------------------------------
# report: tok/s, max. Kontext, Neustarts, Komprimierungen, Claude-Token
# ---------------------------------------------------------------------------

TASK = "b-research-r1"
START_MS, END_MS = 1000, 5000


def make_fake_db(path: Path, project: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE session_v2 (id TEXT, parent_id TEXT, title TEXT,"
                " directory TEXT, time_created INTEGER)")
    con.execute("CREATE TABLE session_message (session_id TEXT, type TEXT, seq INTEGER, data TEXT)")
    real = str(project.resolve())
    con.executemany("INSERT INTO session_v2 VALUES (?,?,?,?,?)", [
        ("s1", None, TASK, real, 2000),        # Worker-Start 1
        ("s2", None, TASK, real, 4000),        # Worker-Start 2 (Neustart)
        ("s3", "s1", TASK, real, 2500),        # Unter-Sitzung: Token zählen, kein Start
        ("s4", None, "andere-aufgabe", real, 3000),   # anderer Titel: zählt nicht
        ("s5", None, TASK, real, 9000),        # außerhalb des Zeitfensters: zählt nicht
    ])

    def assistant(tokens, first=None, streamed=None):
        d = {"tokens": tokens}
        if first is not None:
            d["time"] = {"created": first - 500, "firstToken": first, "streamed": streamed}
        return json.dumps(d)

    con.executemany("INSERT INTO session_message VALUES (?,?,?,?)", [
        ("s1", "assistant", 1, assistant(
            {"input": 100, "output": 50, "reasoning": 10,
             "cache": {"read": 200, "write": 300}}, 0, 2000)),
        ("s2", "assistant", 1, assistant({"input": 100, "output": 100})),  # ohne Zeiten
        ("s3", "assistant", 1, assistant(
            {"input": 500, "output": 25, "reasoning": 5,
             "cache": {"read": 0, "write": 0}}, 0, 1000)),
        ("s1", "compaction", 2, "{}"),
        ("s1", "assistant", 3, "kein kaputtes json"),  # muss übersprungen werden
    ])
    con.commit()
    con.close()


def make_fake_claude_log(path: Path) -> None:
    def line(mid, usage, ts, type_="assistant"):
        return json.dumps({"type": type_,
                           "message": {"id": mid, "usage": usage},
                           "timestamp": ts})
    u1 = {"input_tokens": 10, "cache_creation_input_tokens": 5,
          "cache_read_input_tokens": 100, "output_tokens": 50}
    u1_neu = {"input_tokens": 99, "cache_creation_input_tokens": 99,
              "cache_read_input_tokens": 99, "output_tokens": 99}
    u2 = {"input_tokens": 1, "cache_creation_input_tokens": 0,
          "cache_read_input_tokens": 7, "output_tokens": 2}
    path.write_text("\n".join([
        line("m1", u1, "1970-01-01T00:00:02Z"),        # im Fenster
        line("m2", u2, "1970-01-01T00:00:04Z"),        # im Fenster
        line("m3", u1, "1970-01-01T00:00:00.1Z"),      # vor dem Fenster: zählt nicht
        "kaputte Zeile ohne json",                      # wird übersprungen
        line("m1", u1_neu, "1970-01-01T00:00:03Z"),    # gleiche id: letzte gewinnt
        line("m4", u1, "1970-01-01T00:00:03Z", "user"),  # kein assistant
    ]) + "\n", encoding="utf-8")


def table_rows(stdout: str) -> list[list[str]]:
    rows = []
    for line in stdout.strip().splitlines():
        if line.startswith("|") and not set(line) <= set("|-: "):
            rows.append([c.strip() for c in line.strip().strip("|").split("|")])
    return rows


def test_report_ohne_claude_log(project, tmp_path):
    db = tmp_path / "opencode.db"
    make_fake_db(db, project)
    (project / ".orchestra").mkdir(exist_ok=True)
    (project / ".orchestra" / "bench.json").write_text(json.dumps(
        {TASK: {"start": START_MS, "end": END_MS}}), encoding="utf-8")
    r = cli("report", str(project), env_extra={"OPENCODE_DB": str(db)})
    assert r.returncode == 0, r.stderr
    rows = table_rows(r.stdout)
    head = rows[0]
    assert head[:11] == ["Task", "Dauer s", "tok/s", "Warten auf 1. Token s",
                         "max. Kontext", "Ausgabe-Token",
                         "Modellaufrufe", "Komprimierungen", "Worker-Starts",
                         "Neustarts", "Prüfung"]
    assert head[11:] == ["Claude-Aufrufe", "Claude neu (input + cache_creation)",
                         "Claude Cache gelesen", "Claude Ausgabe"]
    data = rows[1]
    # tok/s = (50+10 + 25+5) über 3 s = 30.0; max. Kontext = 100+200+300+50+10 = 660
    assert data == [TASK, "4.0", "30.0", "1.0", "660", "190", "3", "1", "2", "1", "FEHLER",
                    "–", "–", "–", "–"], data
    assert rows[2][0] == "Summe"


def test_report_mit_claude_log_und_json(project, tmp_path):
    db = tmp_path / "opencode.db"
    make_fake_db(db, project)
    log = tmp_path / "claude.jsonl"
    make_fake_claude_log(log)
    (project / ".orchestra").mkdir(exist_ok=True)
    (project / ".orchestra" / "bench.json").write_text(json.dumps(
        {TASK: {"start": START_MS, "end": END_MS}}), encoding="utf-8")
    r = cli("report", str(project), "--claude-log", str(log),
            env_extra={"OPENCODE_DB": str(db)})
    assert r.returncode == 0, r.stderr
    rows = table_rows(r.stdout)
    data = rows[1]
    # Claude: m1 (letzte Fassung gewinnt: 99+99=198 neu, 99 cache, 99 aus) + m2 (1, 7, 2)
    assert data[11:] == ["2", "199", "106", "101"], data
    # --json liefert dieselben Werte
    r = cli("report", str(project), "--claude-log", str(log), "--json",
            env_extra={"OPENCODE_DB": str(db)})
    assert r.returncode == 0, r.stderr
    entries = json.loads(r.stdout)
    assert len(entries) == 1
    e = entries[0]
    assert e["task"] == TASK
    assert e["dauer_s"] == 4.0
    assert e["tok_s"] == 30.0
    assert e["max_kontext"] == 660
    assert e["ausgabe_token"] == 190
    assert e["wartezeit_s"] == 1.0
    assert e["modellaufrufe"] == 3
    assert e["komprimierungen"] == 1
    assert e["worker_starts"] == 2
    assert e["neustarts"] == 1
    assert e["claude.aufrufe"] == 2
    assert e["claude.neu"] == 199
    assert e["claude.cache_gelesen"] == 106
    assert e["claude.ausgabe"] == 101


# ---------------------------------------------------------------------------
# run: Neustarts bei ORCHESTRA_FAILED, {TASK}-Ersetzung, ORCHESTRA_BIN
# ---------------------------------------------------------------------------

@pytest.fixture
def fake_orchestra(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "orchestra"
    fake.write_text(FAKE_ORCHESTRA)
    fake.chmod(0o755)
    count = tmp_path / "counts"
    count.mkdir()
    return {"ORCHESTRA_BIN": str(fake), "FAKE_LOG": str(tmp_path / "calls.log"),
            "FAKE_COUNT_DIR": str(count), "FAKE_FAIL_TIMES": "2"}


def test_run_startet_bei_failed_neu_und_merkt_sich_das_ergebnis(project, fake_orchestra):
    env = dict(fake_orchestra, FAKE_FAIL_TIMES="2")
    r = cli("run", str(project), "--round", "r1", "--weg", "worker", "--only", "a", env_extra=env)
    assert r.returncode == 0, r.stdout + r.stderr
    calls = Path(fake_orchestra["FAKE_LOG"]).read_text().splitlines()
    workers = [c for c in calls if c.startswith("worker")]
    waits = [c for c in calls if c.startswith("wait")]
    # 1 Start + 2 Neustarts, alle drei Tasks der Art a… hier nur Art a:
    assert len(workers) == 3
    assert len(waits) == 3
    assert all("coder a-coder-r1" in c for c in workers)
    data = json.loads((project / ".orchestra" / "bench.json").read_text())
    assert data["a-coder-r1"]["result"] == "ORCHESTRA_DONE a-coder-r1"
    assert data["a-coder-r1"]["end"] >= data["a-coder-r1"]["start"]


def test_run_schoepft_neue_kopie_mit_gelöstem_task_platzhalter(project, fake_orchestra):
    env = dict(fake_orchestra, FAKE_FAIL_TIMES="0")
    r = cli("run", str(project), "--round", "r1", "--weg", "worker", "--only", "b,c", env_extra=env)
    assert r.returncode == 0, r.stdout + r.stderr
    brief = (project / ".orchestra" / "briefs" / "b-research-r1.md").read_text(encoding="utf-8")
    assert ".orchestra/b-research-r1/result.md" in brief
    assert "{TASK}" not in brief
    data = json.loads((project / ".orchestra" / "bench.json").read_text())
    assert set(data) == {"b-research-r1", "c-context-r1"}
    # Rollen: b = researcher, c = worker (ohne --role)
    calls = Path(fake_orchestra["FAKE_LOG"]).read_text().splitlines()
    assert any(c.startswith("worker researcher b-research-r1") for c in calls)
    assert any(c.startswith("worker worker c-context-r1") for c in calls)


def test_run_schreibt_bench_json_auch_bei_schoepfen_alle_fehlschlagen(project, fake_orchestra):
    env = dict(fake_orchestra, FAKE_FAIL_TIMES="99")
    r = cli("run", str(project), "--round", "r1", "--weg", "worker", "--only", "a",
            env_extra=dict(env, FAKE_FAIL_TIMES="99"))
    # mit --max-restarts 2: maximal 3 Versuche, dann FEHLER-Exit
    assert r.returncode == 1
    data = json.loads((project / ".orchestra" / "bench.json").read_text())
    assert data["a-coder-r1"]["result"] == "ORCHESTRA_FAILED a-coder-r1"
    calls = Path(fake_orchestra["FAKE_LOG"]).read_text().splitlines()
    assert len([c for c in calls if c.startswith("worker")]) == 3


def test_begin_legt_auftrag_mit_taskname_an(project):
    r = cli("begin", str(project), "b-research-r9")
    assert r.returncode == 0, r.stderr
    brief = (project / ".orchestra" / "briefs" / "b-research-r9.md").read_text(encoding="utf-8")
    assert ".orchestra/b-research-r9/result.md" in brief and "{TASK}" not in brief


def test_setup_small_ctx_modell_und_komprimierung(tmp_path):
    d = tmp_path / "p"
    r = cli("setup", str(d), "--small-ctx", "32768", "--small-model", "m:latest",
            "--keep-tokens", "4000", "--no-background")
    assert r.returncode == 0, r.stderr
    cfg = json.loads((d / "opencode.jsonc").read_text(encoding="utf-8"))
    assert cfg["providers"]["ollama"]["models"]["m:latest"]["limit"]["context"] == 32768
    assert cfg["compaction"] == {"keep": {"tokens": 4000}, "background": False}
    assert "model: ollama/m:latest" in (d / ".opencode/agents/ctxtest.md").read_text(encoding="utf-8")

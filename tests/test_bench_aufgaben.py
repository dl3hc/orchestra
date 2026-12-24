"""Tests für `tools/bench_aufgaben.py` (Task t1a-aufgabenlader).

Generisch über alle Repo-Aufgaben (`benchmark/aufgaben/`): Künftig hinzukommende
Aufgaben werden automatisch mitgeprüft. Keine echten Worker, kein Netz, kein
`orchestra`-Aufruf — `endpruefung` startet `pruefe.py` direkt mit sys.executable.
Zur Absicherung setzt ein autouses Fixture wie tests/test_orchestra_run.py
HOME/ORCHESTRA_STATE_DIR ins Temp und HERDR_ENV=0; die OpenCode-Attrappe selbst
wird nicht gebraucht, weil kein Test orchestra startet.
"""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

import bench_aufgaben  # noqa: E402
from bench_aufgaben import (  # noqa: E402
    REPO_AUFGABEN,
    AufgabenFehler,
    endpruefung,
    lade_aufgaben,
    loesung_anwenden,
)
import bench_reports  # noqa: E402  (generate_berichte als Ground Truth)

ERWARTETE_NAMEN = {"intervalle", "recherche-tomllib", "berichte-auswerten"}


# ---------------------------------------------------------------------------
# Helfer
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def isolierte_umgebung(tmp_path, monkeypatch):
    """HOME/ORCHESTRA_STATE_DIR zeigen ins Temp, kein Herdr (Muster test_orchestra_run)."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ORCHESTRA_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HERDR_ENV", "0")


@pytest.fixture
def aufgaben():
    """Alle Repo-Aufgaben (frisch geladen; Lader-Fehler schlagen hier auf)."""
    return lade_aufgaben()


def _by_name(aufgaben, name):
    for a in aufgaben:
        if a["name"] == name:
            return a
    raise AssertionError(f"Aufgabe '{name}' nicht geladen: {[a['name'] for a in aufgaben]}")


def _snapshot(wurzel: Path) -> dict:
    """Alle Dateien unter wurzel: relativer Pfad -> Bytes (für 'verändert nichts')."""
    return {str(p.relative_to(wurzel)): p.read_bytes()
            for p in sorted(wurzel.rglob("*")) if p.is_file()}


def _worker_ordner(tmp_path: Path, aufgabe: dict) -> Path:
    """Frischer Worker-Ordner, gefüllt mit ausgangsstand/ (falls vorhanden)."""
    worker = tmp_path / "worker"
    worker.mkdir(parents=True)
    quelle = Path(aufgabe["ordner"]) / "ausgangsstand"
    if quelle.is_dir():
        shutil.copytree(quelle, worker, dirs_exist_ok=True)
    return worker


def _baue_aufgabe(root: Path, name: str, pruefe_inhalt=None, felder=None) -> Path:
    """Gültigen Aufgaben-Ordner `root/<name>/` anlegen; gibt den Ordner zurück.

    `pruefe_inhalt=None` lässt pruefung/pruefe.py fehlen (Fehlerfall-Test).
    `felder` überschreiben/ergänzen Felder der aufgabe.json (auch `name`).
    """
    ordner = root / name
    (ordner / "pruefung").mkdir(parents=True)
    (ordner / "auftrag.md").write_text("# Auftrag\n", encoding="utf-8")
    if pruefe_inhalt is not None:
        (ordner / "pruefung" / "pruefe.py").write_text(pruefe_inhalt, encoding="utf-8")
    daten = {"name": name, "rolle": "coder", "pruefbefehl": None,
             "zeitlimit_s": 60, "gruppe": "offen"}
    if felder:
        daten.update(felder)
    (ordner / "aufgabe.json").write_text(json.dumps(daten, ensure_ascii=False), encoding="utf-8")
    return ordner


def _setze_feld(ordner: Path, **felder):
    meta = ordner / "aufgabe.json"
    daten = json.loads(meta.read_text(encoding="utf-8"))
    daten.update(felder)
    meta.write_text(json.dumps(daten, ensure_ascii=False), encoding="utf-8")


def _erwarte_fehler(root: Path, teilmuster: str):
    """lade_aufgaben(zusatz=root) muss mit AufgabenFehler scheitern; Meldung nennt Grund."""
    with pytest.raises(AufgabenFehler) as excinfo:
        lade_aufgaben(zusatz=root)
    assert teilmuster in str(excinfo.value)


# ---------------------------------------------------------------------------
# Lader: gültige Repo-Aufgaben
# ---------------------------------------------------------------------------

def test_lade_aufgaben_repo_gueltig(aufgaben):
    namen = [a["name"] for a in aufgaben]
    assert namen == sorted(namen), "Aufgaben müssen nach Name sortiert sein"
    assert len(namen) == len(set(namen)), "doppelte Namen"
    assert ERWARTETE_NAMEN <= set(namen)

    for a in aufgaben:
        ordner = a["ordner"]
        assert isinstance(ordner, Path) and ordner.is_absolute()
        assert ordner.is_dir() and ordner.name == a["name"]
        assert ordner == REPO_AUFGABEN / a["name"]
        assert a["rolle"] in ("coder", "worker", "researcher")
        assert a["pruefbefehl"] is None or isinstance(a["pruefbefehl"], str)
        assert isinstance(a["zeitlimit_s"], int) and a["zeitlimit_s"] > 0
        assert a["gruppe"] in ("offen", "zurueckgehalten")
        assert a["erwarteter_status"] in ("DONE", "BLOCKED")
        assert isinstance(a["braucht_netz"], bool)
        assert a["ausgabe"] is None or isinstance(a["ausgabe"], str)


def test_die_drei_aufgaben_haben_die_festgelegten_werte(aufgaben):
    for name in ERWARTETE_NAMEN:
        a = _by_name(aufgaben, name)
        assert a["gruppe"] == "offen"
        assert a["zeitlimit_s"] == 3600

    interv = _by_name(aufgaben, "intervalle")
    assert interv["pruefbefehl"] == "python3 -m unittest"
    assert interv["ausgabe"] is None
    assert interv["braucht_netz"] is False

    recherch = _by_name(aufgaben, "recherche-tomllib")
    assert recherch["braucht_netz"] is True
    assert recherch["ausgabe"] == "ergebnis/result.md"
    assert "test -r" in recherch["pruefbefehl"]

    berichte = _by_name(aufgaben, "berichte-auswerten")
    assert berichte["ausgabe"] == "ergebnis/result.json"
    assert "test -r" in berichte["pruefbefehl"]


def test_lade_aufgaben_zusatz_wird_mitgeladen(tmp_path, aufgaben):
    zusatz = tmp_path / "zusatz"
    zusatz.mkdir()
    _baue_aufgabe(zusatz, "zusatz-aufgabe", pruefe_inhalt="import sys; sys.exit(0)\n")
    combined = lade_aufgaben(zusatz=zusatz)
    namen = [a["name"] for a in combined]
    assert "zusatz-aufgabe" in namen
    assert ERWARTETE_NAMEN <= set(namen)
    assert namen == sorted(namen)
    # Ohne Zusatz bleiben die Repo-Aufgaben die gleichen.
    assert [a["name"] for a in combined] == sorted(namen)
    assert lade_aufgaben(zusatz=None) == aufgaben


def test_lade_aufgaben_lose_dateien_ignoriert(tmp_path):
    zusatz = tmp_path / "zusatz"
    zusatz.mkdir()
    _baue_aufgabe(zusatz, "gut", pruefe_inhalt="import sys; sys.exit(0)\n")
    (zusatz / "notiz.txt").write_text("lose Datei, wird ignoriert", encoding="utf-8")
    namen = [a["name"] for a in lade_aufgaben(zusatz=zusatz)]
    assert "gut" in namen


# ---------------------------------------------------------------------------
# Lader: Fehlerfälle
# ---------------------------------------------------------------------------

def test_lade_aufgaben_versteckte_ordner_ignoriert(tmp_path, aufgaben):
    """Ein privater Aufgaben-Ordner darf ein Git-Repo sein."""
    (tmp_path / ".git").mkdir()
    assert len(bench_aufgaben.lade_aufgaben(tmp_path)) == len(aufgaben)


def test_lade_aufgaben_nicht_vorhandener_zusatz(tmp_path):
    with pytest.raises(AufgabenFehler):
        lade_aufgaben(zusatz=tmp_path / "gibt-es-nicht")


def test_lade_aufgaben_ungueltiges_json(tmp_path):
    zusatz = tmp_path / "zusatz"
    ordner = _baue_aufgabe(zusatz, "kaputt", pruefe_inhalt="import sys; sys.exit(0)\n")
    (ordner / "aufgabe.json").write_text("{kein json", encoding="utf-8")
    _erwarte_fehler(zusatz, "ungültiges JSON")


def test_lade_aufgaben_oberste_ebene_kein_objekt(tmp_path):
    zusatz = tmp_path / "zusatz"
    ordner = _baue_aufgabe(zusatz, "liste", pruefe_inhalt="import sys; sys.exit(0)\n")
    (ordner / "aufgabe.json").write_text("[1, 2, 3]", encoding="utf-8")
    _erwarte_fehler(zusatz, "Objekt")


def test_lade_aufgaben_unbekanntes_feld(tmp_path):
    zusatz = tmp_path / "zusatz"
    _baue_aufgabe(zusatz, "gut", pruefe_inhalt="import sys; sys.exit(0)\n",
                  felder={"unbkannt": 1})
    _erwarte_fehler(zusatz, "unbekanntes Feld")


@pytest.mark.parametrize("feld", ["name", "rolle", "pruefbefehl", "zeitlimit_s", "gruppe"])
def test_lade_aufgaben_pflichtfeld_fehlt(tmp_path, feld):
    zusatz = tmp_path / "zusatz"
    ordner = _baue_aufgabe(zusatz, "gut", pruefe_inhalt="import sys; sys.exit(0)\n")
    daten = json.loads((ordner / "aufgabe.json").read_text(encoding="utf-8"))
    del daten[feld]
    (ordner / "aufgabe.json").write_text(json.dumps(daten), encoding="utf-8")
    _erwarte_fehler(zusatz, "Pflichtfeld")


@pytest.mark.parametrize("felder", [
    {"name": "Großschreibung"},          # nur a-z0-9-
    {"name": "a" * 31},                  # höchstens 30 Zeichen
    {"name": "unter_strich"},             # nur a-z0-9-
    {"rolle": "köchin"},                  # nicht erlaubt
    {"pruefbefehl": 5},                   # String oder null
    {"zeitlimit_s": "3600"},              # ganze Zahl
    {"zeitlimit_s": True},                # bool ist keine gültige Zahl
    {"zeitlimit_s": 0},                   # positiv
    {"zeitlimit_s": -5},                  # positiv
    {"gruppe": "geheim"},                 # offen|zurueckgehalten
    {"ausgabe": 5},                       # String
    {"erwarteter_status": "WART"},        # DONE|BLOCKED
    {"braucht_netz": "ja"},                # true/false
])
def test_lade_aufgaben_falscher_wertoder_typ(tmp_path, felder):
    zusatz = tmp_path / "zusatz"
    _baue_aufgabe(zusatz, "gut", pruefe_inhalt="import sys; sys.exit(0)\n", felder=felder)
    with pytest.raises(AufgabenFehler):
        lade_aufgaben(zusatz=zusatz)


def test_lade_aufgaben_name_ungleich_ordner(tmp_path):
    zusatz = tmp_path / "zusatz"
    ordner = _baue_aufgabe(zusatz, " Ordner ".strip(), pruefe_inhalt="import sys; sys.exit(0)\n")
    _setze_feld(ordner, name="andere")
    _erwarte_fehler(zusatz, "aber der Ordner heißt")


def test_lade_aufgaben_doppelter_name(tmp_path):
    zusatz = tmp_path / "zusatz"
    # Duplikat zu einer Repo-Aufgabe: gleicher Ordnername wie im Repo.
    _baue_aufgabe(zusatz, "intervalle", pruefe_inhalt="import sys; sys.exit(0)\n")
    _erwarte_fehler(zusatz, "doppelter Name")


@pytest.mark.parametrize("was_fehlt", ["auftrag.md", "pruefung/pruefe.py"])
def test_lade_aufgaben_fehlende_dateien(tmp_path, was_fehlt):
    zusatz = tmp_path / "zusatz"
    ordner = _baue_aufgabe(zusatz, "gut", pruefe_inhalt="import sys; sys.exit(0)\n")
    ziel = ordner / was_fehlt
    ziel.unlink()
    _erwarte_fehler(zusatz, was_fehlt)


def test_lade_aufgaben_aufgabe_json_fehlt(tmp_path):
    zusatz = tmp_path / "zusatz"
    ordner = zusatz / "leer"
    (ordner / "pruefung").mkdir(parents=True)
    (ordner / "auftrag.md").write_text("# Auftrag\n", encoding="utf-8")
    (ordner / "pruefung" / "pruefe.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
    _erwarte_fehler(zusatz, "aufgabe.json fehlt")


# ---------------------------------------------------------------------------
# Endprüfung: generisch über alle Repo-Aufgaben
# ---------------------------------------------------------------------------

def test_endpruefung_faellt_auf_ausgangsstand_durch(aufgaben, tmp_path):
    for a in aufgaben:
        worker = _worker_ordner(tmp_path / ("aus-" + a["name"]), a)
        ok, begruendung = endpruefung(a, worker)
        assert ok is False, \
            f"{a['name']}: Prüfung sollte auf Ausgangsstand durchfallen: {begruendung}"
        assert isinstance(begruendung, str) and begruendung


def test_endpruefung_besteht_mit_loesung(aufgaben, tmp_path):
    for a in aufgaben:
        worker = _worker_ordner(tmp_path / ("loesung-" + a["name"]), a)
        loesung_anwenden(a, worker, "test-task")
        ok, begruendung = endpruefung(a, worker)
        assert ok is True, f"{a['name']}: Prüfung sollte mit Lösung bestehen: {begruendung}"
        assert isinstance(begruendung, str) and begruendung


def test_endpruefung_veraendert_worker_ordner_nicht(aufgaben, tmp_path):
    for a in aufgaben:
        worker = _worker_ordner(tmp_path / a["name"], a)
        # Ausgangsstand: Prüfung darf nichts anlegen (auch kein __pycache__).
        vor = _snapshot(worker)
        endpruefung(a, worker)
        assert _snapshot(worker) == vor, f"{a['name']}: Endprüfung hat den Worker-Ordner verändert"
        # Mit Lösung: ebenso unverändert.
        loesung_anwenden(a, worker, "test-task")
        vor = _snapshot(worker)
        endpruefung(a, worker)
        assert _snapshot(worker) == vor, f"{a['name']}: Endprüfung hat den Worker-Ordner verändert"


def test_pruefbefehl_besteht_mit_loesung(aufgaben, tmp_path):
    """Sichtbarer Prüfbefehl (geht als --check an orchestra run) besteht mit Lösung."""
    geprüft = 0
    for a in aufgaben:
        if a["pruefbefehl"] is None or a["erwarteter_status"] != "DONE":
            continue
        geprüft += 1
        worker = _worker_ordner(tmp_path / ("pb-" + a["name"]), a)
        loesung_anwenden(a, worker, "test-task")
        r = subprocess.run(a["pruefbefehl"], shell=True, cwd=worker,
                           capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, f"{a['name']}: Prüfbefehl besteht nicht: {r.stderr}"
    assert geprüft >= 1


def test_pruefbefehl_von_intervalle_scheitert_ohne_tests(aufgaben, tmp_path):
    """`python3 -m unittest` im leeren Worker-Ordner (keine Tests) muss scheitern."""
    a = _by_name(aufgaben, "intervalle")
    worker = tmp_path / "worker"
    worker.mkdir()
    r = subprocess.run(a["pruefbefehl"], shell=True, cwd=worker,
                       capture_output=True, text=True, timeout=300)
    assert r.returncode != 0, "Prüfbefehl sollte ohne Tests scheitern"


# ---------------------------------------------------------------------------
# Endprüfung: Defekt und Zeitüberschreitung (synthetische Aufgaben)
# ---------------------------------------------------------------------------

def test_endpruefung_defekte_pruefung_gibt_none_zurueck(tmp_path):
    # Unbehandelter Fehler in pruefe.py: Exit 1 mit Traceback -> None.
    absturz = tmp_path / "absturz"
    _baue_aufgabe(absturz, "stuerzt-ab", pruefe_inhalt="raise RuntimeError('kaputt')\n")
    ok, begr = endpruefung({"name": "stuerzt-ab", "ordner": absturz / "stuerzt-ab"},
                           tmp_path / "worker")
    assert ok is None and "Traceback" in begr
    # Unerwarteter Exit-Code (2) -> None.
    exit2 = tmp_path / "exit2"
    _baue_aufgabe(exit2, "exit-zwei", pruefe_inhalt="import sys; sys.exit(2)\n")
    ok, begr = endpruefung({"name": "exit-zwei", "ordner": exit2 / "exit-zwei"},
                           tmp_path / "worker2")
    assert ok is None and "Exit-Code 2" in begr


def test_endpruefung_ohne_pruefe_py_wirft_aufgabenfehler(tmp_path):
    zusatz = tmp_path / "zusatz"
    _baue_aufgabe(zusatz, "ohne-pruefung", pruefe_inhalt=None)
    with pytest.raises(AufgabenFehler):
        lade_aufgaben(zusatz=zusatz)
    ordner = zusatz / "ohne-pruefung"
    with pytest.raises(AufgabenFehler):
        endpruefung({"name": "ohne-pruefung", "ordner": ordner}, tmp_path / "worker")


def test_endpruefung_zeitueberschreitung_toetet_prozessgruppe(tmp_path, monkeypatch):
    marker = tmp_path / "marke"
    monkeypatch.setenv("MARKE_PFAAD", str(marker))
    pruefe = """\
import os, subprocess, sys, time
# Kindprozess soll später eine Marke legen; überlebt die Prüfung nicht.
subprocess.Popen([sys.executable, "-c",
    "import os, time; time.sleep(2); open(os.environ['MARKE_PFAAD'], 'w').write('x')"])
time.sleep(60)
"""
    zusatz = tmp_path / "zusatz"
    _baue_aufgabe(zusatz, "hangt", pruefe_inhalt=pruefe)
    worker = tmp_path / "worker"
    worker.mkdir()
    t0 = time.time()
    ok, begr = endpruefung({"name": "hangt", "ordner": zusatz / "hangt"}, worker, zeitlimit=1)
    elapsed = time.time() - t0
    assert ok is False
    assert "Zeitüberschreitung" in begr
    assert elapsed < 30, f"Timeout wurde nicht rechtzeitig beendet: {elapsed:.1f}s"
    # Die ganze Prozessgruppe wurde beendet: Das Kind hat die Marke nie geschrieben.
    time.sleep(3.0)
    assert not marker.exists(), "Kindprozess der Prüfung hat überlebt (Prozessgruppe nicht beendet)"


# ---------------------------------------------------------------------------
# loesung_anwenden
# ---------------------------------------------------------------------------

def test_loesung_anwenden_handoff_wird_verschoben(tmp_path):
    zusatz = tmp_path / "zusatz"
    ordner = _baue_aufgabe(zusatz, "mit-handoff", pruefe_inhalt="import sys; sys.exit(0)\n")
    loesung = ordner / "loesung"
    loesung.mkdir()
    (loesung / "datei.txt").write_text("inhalt", encoding="utf-8")
    (loesung / "_handoff.md").write_text("# Handoff der Lösung", encoding="utf-8")
    worker = tmp_path / "worker"
    worker.mkdir()
    loesung_anwenden({"name": "mit-handoff", "ordner": ordner}, worker, "mein-task")
    assert (worker / "datei.txt").read_text(encoding="utf-8") == "inhalt"
    assert (worker / ".orchestra" / "mein-task" / "handoff.md").read_text(encoding="utf-8") \
        == "# Handoff der Lösung"
    assert not (worker / "_handoff.md").exists(), "_handoff.md gehört nicht in die Wurzel"


def test_loesung_anwenden_ohne_loesung_ordner_macht_nichts(tmp_path):
    zusatz = tmp_path / "zusatz"
    ordner = _baue_aufgabe(zusatz, "ohne-loesung", pruefe_inhalt="import sys; sys.exit(0)\n")
    worker = tmp_path / "worker"
    worker.mkdir()
    loesung_anwenden({"name": "ohne-loesung", "ordner": ordner}, worker, "mein-task")
    assert _snapshot(worker) == {}


# ---------------------------------------------------------------------------
# Inhalte: Berichte gleich generate_berichte(), Aufträge nennen keine Prüfung
# ---------------------------------------------------------------------------

def test_berichte_gleich_generate_berichte():
    """Die 30 ausgegebenen Berichte sind exakt generate_berichte() (Seed 42)."""
    docs = REPO_AUFGABEN / "berichte-auswerten" / "ausgangsstand" / "docs"
    berichte = bench_reports.generate_berichte()
    assert len(berichte) == 30
    dateien = sorted(docs.glob("bericht-*.md"))
    assert len(dateien) == 30
    for i, fakt in enumerate(berichte, start=1):
        text = (docs / f"bericht-{i:02d}.md").read_text(encoding="utf-8")
        assert text == fakt["text"], f"bericht-{i:02d}.md weicht von generate_berichte() ab"


def test_loesung_der_berichte_aufgabe_ist_korrekt():
    """Die Lösung von berichte-auswerten enthält 90/90 richtige Felder."""
    ergebnis = REPO_AUFGABEN / "berichte-auswerten" / "loesung" / "ergebnis" / "result.json"
    bekommen = json.loads(ergebnis.read_text(encoding="utf-8"))
    erwartet = {f"bericht-{i:02d}": b for i, b in enumerate(bench_reports.generate_berichte(), start=1)}
    assert set(bekommen) == set(erwartet)
    richtig = 0
    for key, fakt in erwartet.items():
        eintrag = bekommen[key]
        for feld in ("person", "code", "massnahme"):
            if str(eintrag.get(feld, "")).strip() == fakt[feld]:
                richtig += 1
    assert richtig == 90


def test_auftraege_nennen_keine_pruefung_oder_loesung(aufgaben):
    """auftrag.md nennt weder Endprüfung noch Lösung (Formatvorgabe)."""
    for a in aufgaben:
        text = (Path(a["ordner"]) / "auftrag.md").read_text(encoding="utf-8").lower()
        for wort in ("endprüfung", "pruefe", "lösung", "loesung"):
            assert wort not in text, f"{a['name']}: auftrag.md nennt '{wort}'"


def test_fehler_ohne_test_importfehler_ist_kein_beleg(aufgaben, tmp_path):
    """Tests, die nur wegen einer neuen Hilfsfunktion am Original scheitern, decken den Fehler nicht ab."""
    aufgabe = next(a for a in aufgaben if a["name"] == "fehler-ohne-test")
    ordner = tmp_path / "w"
    shutil.copytree(aufgabe["ordner"] / "ausgangsstand", ordner)
    shutil.copy(aufgabe["ordner"] / "loesung" / "bestellung" / "staffeln.py", ordner / "bestellung")
    with open(ordner / "bestellung" / "staffeln.py", "a", encoding="utf-8") as fh:
        fh.write("\n\ndef neu():\n    return 1\n")
    (ordner / "test_neu.py").write_text(
        "import unittest\nfrom bestellung.staffeln import neu\n\n\nclass T(unittest.TestCase):\n"
        "    def test_neu(self):\n        self.assertEqual(neu(), 1)\n", encoding="utf-8")
    ok, grund = endpruefung(aufgabe, ordner)
    assert ok is False and "decken den Fehler nicht ab" in grund

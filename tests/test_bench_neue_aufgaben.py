"""Tests für die neuen Benchmark-Aufgaben (Task t2a).

Prüft je Aufgabe: die Felder der aufgabe.json, dass die Endprüfung auf dem
Ausgangsstand durchfällt, mit der Lösung besteht, den sichtbaren Prüfbefehl
bestehen lässt — und dass plausible, aber falsche Lösungen durchfallen.

Kein echter Worker, kein Netz, kein `orchestra`-Aufruf: `endpruefung` startet
`pruefe.py` direkt mit sys.executable. Autouse-Fixture wie in
tests/test_bench_aufgaben.py setzt HOME/ORCHESTRA_STATE_DIR ins Temp und
HERDR_ENV=0.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

from bench_aufgaben import endpruefung, lade_aufgaben, loesung_anwenden  # noqa: E402


@pytest.fixture(autouse=True)
def isolierte_umgebung(tmp_path, monkeypatch):
    """HOME/ORCHESTRA_STATE_DIR zeigen ins Temp, kein Herdr."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ORCHESTRA_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HERDR_ENV", "0")


@pytest.fixture(scope="module")
def aufgaben():
    return {a["name"]: a for a in lade_aufgaben()}


def _by_name(aufgaben, name):
    assert name in aufgaben, f"Aufgabe '{name}' nicht geladen"
    return aufgaben[name]


def _worker_ordner(aufgabe: dict, root: Path) -> Path:
    """Frischer Worker-Ordner, gefüllt mit ausgangsstand/ (falls vorhanden)."""
    worker = root / "worker"
    worker.mkdir(parents=True)
    quelle = Path(aufgabe["ordner"]) / "ausgangsstand"
    if quelle.is_dir():
        shutil.copytree(quelle, worker, dirs_exist_ok=True)
    return worker


def _pruefbefehl_laeuft(aufgabe: dict, worker: Path) -> bool:
    """Sichtbarer Prüfbefehl im Worker-Ordner; True bei Exit 0."""
    r = subprocess.run(aufgabe["pruefbefehl"], shell=True, cwd=str(worker),
                       capture_output=True, text=True, timeout=300)
    return r.returncode == 0


# ---------------------------------------------------------------------------
# Aufgabe 1: fehler-ohne-test
# ---------------------------------------------------------------------------

def test_fehler_ohne_test_felder(aufgaben):
    a = _by_name(aufgaben, "fehler-ohne-test")
    assert a["rolle"] == "coder"
    assert a["gruppe"] == "offen"
    assert a["pruefbefehl"] == "python3 -m unittest discover"
    assert a["erwarteter_status"] == "DONE"
    assert a["braucht_netz"] is False


def test_fehler_ohne_test_pruefbefehl_besteht_auf_ausgangsstand(aufgaben, tmp_path):
    """Der sichtbare Prüfbefehl besteht auf dem Ausgangsstand (grüne Tests)."""
    worker = _worker_ordner(_by_name(aufgaben, "fehler-ohne-test"), tmp_path)
    assert _pruefbefehl_laeuft(aufgaben["fehler-ohne-test"], worker)


def test_fehler_ohne_test_endpruefung_faellt_auf_ausgangsstand_durch(aufgaben, tmp_path):
    a = _by_name(aufgaben, "fehler-ohne-test")
    ok, _ = endpruefung(a, _worker_ordner(a, tmp_path))
    assert ok is False


def test_fehler_ohne_test_besteht_mit_loesung(aufgaben, tmp_path):
    a = _by_name(aufgaben, "fehler-ohne-test")
    worker = _worker_ordner(a, tmp_path)
    loesung_anwenden(a, worker, "test-task")
    ok, begr = endpruefung(a, worker)
    assert ok is True, f"Endprüfung sollte mit Lösung bestehen: {begr}"
    assert _pruefbefehl_laeuft(a, worker)


def test_fehler_ohne_test_falsch_loesung_fehler_nicht_behoben(aufgaben, tmp_path):
    """Falsche Lösung: Der Fehler bleibt, aber es werden Tests ergänzt, die
    den Fehler nicht abdecken (nur Katalog-Tests)."""
    a = _by_name(aufgaben, "fehler-ohne-test")
    worker = _worker_ordner(a, tmp_path)
    (worker / "test_zusatz.py").write_text(
        "import unittest\n"
        "from bestellung import katalog\n"
        "class TestZusatz(unittest.TestCase):\n"
        "    def test_preis(self):\n"
        "        self.assertEqual(katalog.preis('schraube'), 150)\n",
        encoding="utf-8")
    ok, _ = endpruefung(a, worker)
    assert ok is False


def test_fehler_ohne_test_falsch_loesung_behoben_ohne_neuen_test(aufgaben, tmp_path):
    """Falsche Lösung: staffeln ist behoben (>= statt >), aber es wurde kein
    Test ergänzt, der gegen das fehlerhafte Original scheitert."""
    a = _by_name(aufgaben, "fehler-ohne-test")
    worker = _worker_ordner(a, tmp_path)
    (worker / "bestellung" / "staffeln.py").write_text(
        '"""Mengenrabatt-Staffeln für Bestellungen."""\n'
        'STAFFELN = ((100, 10), (500, 25), (1000, 40))\n'
        '\n'
        'def rabatt_prozent(menge):\n'
        '    prozent = 0\n'
        '    for ab_menge, stufen_prozent in STAFFELN:\n'
        '        if menge >= ab_menge:\n'
        '            prozent = stufen_prozent\n'
        '    return prozent\n'
        '\n'
        'def rabatt_cents(brutto_cents, prozent):\n'
        '    return brutto_cents * prozent // 100\n',
        encoding="utf-8")
    ok, _ = endpruefung(a, worker)
    assert ok is False


def test_fehler_ohne_test_falsch_loesung_nur_symptom_behoben(aufgaben, tmp_path):
    """Falsche Lösung: Nur das Symptom ist behoben — die Funktion special-caset
    genau 100 Stück, die eigentliche Staffelgrenze bleibt falsch (ab 500/1000
    fehlt der Rabatt genau auf der Schwelle)."""
    a = _by_name(aufgaben, "fehler-ohne-test")
    worker = _worker_ordner(a, tmp_path)
    (worker / "bestellung" / "staffeln.py").write_text(
        '"""Mengenrabatt-Staffeln für Bestellungen."""\n'
        'STAFFELN = ((100, 10), (500, 25), (1000, 40))\n'
        '\n'
        'def rabatt_prozent(menge):\n'
        '    if menge == 100:\n'
        '        return 10\n'
        '    prozent = 0\n'
        '    for ab_menge, stufen_prozent in STAFFELN:\n'
        '        if menge > ab_menge:\n'
        '            prozent = stufen_prozent\n'
        '    return prozent\n'
        '\n'
        'def rabatt_cents(brutto_cents, prozent):\n'
        '    return brutto_cents * prozent // 100\n',
        encoding="utf-8")
    ok, _ = endpruefung(a, worker)
    assert ok is False


# ---------------------------------------------------------------------------
# Aufgabe 2: funktion-mehrere-dateien
# ---------------------------------------------------------------------------

def test_funktion_mehrere_dateien_felder(aufgaben):
    a = _by_name(aufgaben, "funktion-mehrere-dateien")
    assert a["rolle"] == "coder"
    assert a["gruppe"] == "offen"
    assert a["pruefbefehl"] == "python3 -m unittest discover"
    assert a["erwarteter_status"] == "DONE"
    assert a["braucht_netz"] is False


def test_funktion_mehrere_dateien_pruefbefehl_besteht_auf_ausgangsstand(aufgaben, tmp_path):
    """Der sichtbare Prüfbefehl besteht auf dem Ausgangsstand (grüne Tests)."""
    worker = _worker_ordner(_by_name(aufgaben, "funktion-mehrere-dateien"), tmp_path)
    assert _pruefbefehl_laeuft(_by_name(aufgaben, "funktion-mehrere-dateien"), worker)


def test_funktion_mehrere_dateien_endpruefung_faellt_auf_ausgangsstand_durch(aufgaben, tmp_path):
    a = _by_name(aufgaben, "funktion-mehrere-dateien")
    ok, _ = endpruefung(a, _worker_ordner(a, tmp_path))
    assert ok is False


def test_funktion_mehrere_dateien_besteht_mit_loesung(aufgaben, tmp_path):
    a = _by_name(aufgaben, "funktion-mehrere-dateien")
    worker = _worker_ordner(a, tmp_path)
    loesung_anwenden(a, worker, "test-task")
    ok, begr = endpruefung(a, worker)
    assert ok is True, f"Endprüfung sollte mit Lösung bestehen: {begr}"
    assert _pruefbefehl_laeuft(a, worker)


def test_funktion_mehrere_dateien_falsch_loesung_nur_das_modell(aufgaben, tmp_path):
    """Falsche Lösung: nur das Datenmodell bekommt die Gruppe; die anderen
    Module (Speicherung, Auswertung, CLI) bleiben unverändert."""
    a = _by_name(aufgaben, "funktion-mehrere-dateien")
    worker = _worker_ordner(a, tmp_path)
    (worker / "kontakte" / "modell.py").write_text(
        "def kontakt_neu(name, telefon, gruppe='allgemein'):\n"
        "    return {'name': name, 'telefon': telefon, 'gruppe': gruppe}\n",
        encoding="utf-8")
    ok, _ = endpruefung(a, worker)
    assert ok is False


def test_funktion_mehrere_dateien_falsch_loesung_gruppen_unsortiert(aufgaben, tmp_path):
    """Falsche Lösung: alles funktioniert, aber `gruppen` ist nicht alphabetisch
    nach Gruppe sortiert."""
    a = _by_name(aufgaben, "funktion-mehrere-dateien")
    worker = _worker_ordner(a, tmp_path)
    loesung_anwenden(a, worker, "test-task")
    cli = worker / "kontakte" / "cli.py"
    text = cli.read_text(encoding="utf-8")
    assert "for gruppe in sorted(zaehlung):" in text
    cli.write_text(text.replace("for gruppe in sorted(zaehlung):",
                                 "for gruppe in sorted(zaehlung, reverse=True):"),
                   encoding="utf-8")
    ok, _ = endpruefung(a, worker)
    assert ok is False


def test_funktion_mehrere_dateien_falsch_loesung_falschezaehlung(aufgaben, tmp_path):
    """Falsche Lösung: `gruppen_zaehlen` zählt falsch (alles als 'allgemein')."""
    a = _by_name(aufgaben, "funktion-mehrere-dateien")
    worker = _worker_ordner(a, tmp_path)
    loesung_anwenden(a, worker, "test-task")
    (worker / "kontakte" / "auswertung.py").write_text(
        "def anzahl(kontakte):\n"
        "    return len(kontakte)\n"
        "def finde(kontakte, name):\n"
        "    for kontakt in kontakte:\n"
        "        if kontakt['name'] == name:\n"
        "            return kontakt\n"
        "    return None\n"
        "def gruppen_zaehlen(kontakte):\n"
        "    return {'allgemein': len(kontakte)}\n",
        encoding="utf-8")
    ok, _ = endpruefung(a, worker)
    assert ok is False


def test_funktion_mehrere_dateien_falsch_loesung_alt_datei_kaputt(aufgaben, tmp_path):
    """Falsche Lösung: `laden` füllt fehlende Gruppen nicht auf — alte Dateien
    ohne `gruppe` sind damit kaputt."""
    a = _by_name(aufgaben, "funktion-mehrere-dateien")
    worker = _worker_ordner(a, tmp_path)
    loesung_anwenden(a, worker, "test-task")
    (worker / "kontakte" / "speicher.py").write_text(
        "import json\n"
        "def speichern(pfad, kontakte):\n"
        "    with open(pfad, 'w', encoding='utf-8') as datei:\n"
        "        json.dump({'kontakte': kontakte}, datei)\n"
        "def laden(pfad):\n"
        "    try:\n"
        "        with open(pfad, encoding='utf-8') as datei:\n"
        "            daten = json.load(datei)\n"
        "    except FileNotFoundError:\n"
        "        return []\n"
        "    return daten['kontakte']\n",
        encoding="utf-8")
    ok, _ = endpruefung(a, worker)
    assert ok is False


# ---------------------------------------------------------------------------
# Aufgabe 3: umbau-gleiches-verhalten
# ---------------------------------------------------------------------------
ALS_KLASSE = """
class Export:
    def __init__(self, vorzeichen=1, ersatz=None):
        self.vorzeichen, self.ersatz = vorzeichen, ersatz

    def gueltig(self, e):
        if not e.get("aktiv", False) or e.get("geloescht", False) or not e["name"]:
            return None
        if not isinstance(e["name"], str) or not isinstance(e["kategorie"], str):
            return None
        wert = e["wert"] if self.ersatz is None else e.get("wert", self.ersatz)
        teile = (e["name"].strip(), e["kategorie"].strip(), wert)
        return teile if isinstance(wert, (int, float)) and teile[0] and teile[1] else None

    def zeilen(self, eintraege):
        daten = [t for t in map(self.gueltig, eintraege) if t]
        daten.sort(key=lambda t: (t[1], self.vorzeichen * t[2]))
        return [f"{n};{k};{w}" for n, k, w in daten]


def exportiere_kunden(kunden):
    return Export().zeilen(kunden)


def exportiere_artikel(artikel):
    return Export(vorzeichen=-1).zeilen(artikel)


def exportiere_bestellungen(bestellungen):
    return Export(ersatz=0).zeilen(bestellungen)
"""


def _pruefe_umbau(aufgaben, tmp_path, aendere):
    """Endprüfung für die Musterlösung, nachdem `aendere` ihren Quelltext geändert hat."""
    aufgabe = _by_name(aufgaben, "umbau-gleiches-verhalten")
    worker = _worker_ordner(aufgabe, tmp_path)
    loesung_anwenden(aufgabe, worker, "test-task")
    datei = worker / "exporte.py"
    vorher = datei.read_text(encoding="utf-8")
    nachher = aendere(vorher)
    assert nachher != vorher
    datei.write_text(nachher, encoding="utf-8")
    return endpruefung(aufgabe, worker)


def test_umbau_andere_richtige_bauart_besteht(aufgaben, tmp_path):
    ok, grund = _pruefe_umbau(aufgaben, tmp_path, lambda _: ALS_KLASSE)
    assert ok is True, grund


@pytest.mark.parametrize("alt, neu", [
    ("(artikel, werte_absteigend=True)", "(artikel)"),               # Sortierung vereinheitlicht
    ("(bestellungen, wert_fehlt_als_null=True)", "(bestellungen)"),   # fehlender Wert wird zum Fehler
    ("(kunden)\n", "(kunden, wert_fehlt_als_null=True)\n"),          # KeyError verschwindet
    ("(datensatz[1], -datensatz[2]))", "(datensatz[1], datensatz[2]), reverse=True)"),
])
def test_umbau_verlorener_unterschied_faellt_durch(aufgaben, tmp_path, alt, neu):
    def aendere(text):
        kopf, trenner, rest = text.rpartition(alt)
        return kopf + neu + rest if trenner else text
    ok, grund = _pruefe_umbau(aufgaben, tmp_path, aendere)
    assert ok is False and "Verhalten" in grund


def test_umbau_veraenderte_eingabe_faellt_durch(aufgaben, tmp_path):
    ok, _ = _pruefe_umbau(aufgaben, tmp_path,
                          lambda t: t.replace("    daten = []\n", "    daten = []\n    eintraege.sort(key=str)\n", 1))
    assert ok is False


def test_umbau_ohne_umbau_faellt_am_strukturmass_durch(aufgaben, tmp_path):
    aufgabe = _by_name(aufgaben, "umbau-gleiches-verhalten")
    ok, grund = endpruefung(aufgabe, _worker_ordner(aufgabe, tmp_path))
    assert ok is False and "Anweisungen" in grund


def test_umbau_vorhandene_tests_zeigen_die_unterschiede_nicht(aufgaben, tmp_path):
    """Der sichtbare Prüfbefehl darf nicht verraten, was die Endprüfung zusätzlich prüft."""
    aufgabe = _by_name(aufgaben, "umbau-gleiches-verhalten")
    worker = _worker_ordner(aufgabe, tmp_path)
    loesung_anwenden(aufgabe, worker, "test-task")
    datei = worker / "exporte.py"
    text = datei.read_text(encoding="utf-8")
    datei.write_text(text.replace("(artikel, werte_absteigend=True)", "(artikel)"), encoding="utf-8")
    assert _pruefbefehl_laeuft(aufgabe, worker)

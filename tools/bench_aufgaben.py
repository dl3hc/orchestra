#!/usr/bin/env python3
"""bench_aufgaben — Aufgabenlader der Mess-Suite (Task t1a).

Lädt die Aufgaben aus `benchmark/aufgaben/<name>/` (Repo) und optional einem
Zusatz-Ordner mit privaten Aufgaben; liefert je Aufgabe ein dict mit allen Feldern
aus `aufgabe.json` (eingesetzte Standardwerte) plus `ordner` (absoluter Pfad).

Aufgabenformat (fest, siehe Auftrag): `benchmark/aufgaben/<name>/` mit
`auftrag.md`, optional `ausgangsstand/`, `aufgabe.json`, `pruefung/pruefe.py`
(Endprüfung: Exit 0 bestanden, 1 nicht bestanden, sonst defekt) und `loesung/`.

Nur Python-Standardbibliothek.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REPO_AUFGABEN = REPO / "benchmark" / "aufgaben"

ROLLEN = ("coder", "worker", "researcher")
GRUPPEN = ("offen", "zurueckgehalten")
STATUS_WERTE = ("DONE", "BLOCKED")
NAMEN_PATTERN = re.compile(r"^[a-z0-9-]{1,30}$")

# Felder von aufgabe.json: Pflicht (muss vorkommen) und optional (haben Standardwerte).
PFLICHT_FELDER = ("name", "rolle", "pruefbefehl", "zeitlimit_s", "gruppe")
OPTIONAL_FELDER = ("ausgabe", "erwarteter_status", "braucht_netz")
BEKANNT_FELDER = frozenset(PFLICHT_FELDER + OPTIONAL_FELDER)


class AufgabenFehler(Exception):
    """Aufgabe nicht lesbar oder ungültig; Meldung nennt Datei und Grund."""


def lade_aufgaben(zusatz=None) -> list[dict]:
    """Alle Aufgaben aus dem Repo, dazu die aus `zusatz` (Ordner mit privaten
    Aufgaben), nach Name sortiert.

    Jedes dict enthält alle Felder aus aufgabe.json mit eingesetzten
    Standardwerten (`erwarteter_status`="DONE", `braucht_netz`=false,
    `ausgabe`=null) und `ordner` (absoluter Path des Aufgabenordners).

    wirft AufgabenFehler (mit Datei und Grund) bei: ungültigem JSON, falschem
    Typ, unbekanntem Feld, name ungleich Ordnername, doppeltem Namen, fehlender
    auftrag.md oder pruefung/pruefe.py, nicht vorhandenem `zusatz`.
    """
    wurzeln = [REPO_AUFGABEN]
    if zusatz is not None:
        z = Path(zusatz)
        if not z.is_dir():
            raise AufgabenFehler(f"{z}: Zusatz-Ordner existiert nicht")
        wurzeln.append(z)

    aufgaben: dict[str, dict] = {}
    for wurzel in wurzeln:
        if not wurzel.is_dir():
            raise AufgabenFehler(f"{wurzel}: Aufgaben-Ordner existiert nicht")
        for unter in sorted(wurzel.iterdir()):
            if not unter.is_dir() or unter.name.startswith("."):
                continue          # lose Dateien und z. B. .git eines privaten Aufgaben-Repos
            aufgabe = _lade_einzel(unter)
            alter = aufgaben.get(aufgabe["name"])
            if alter is not None:
                raise AufgabenFehler(
                    f"{alter['ordner'] / 'aufgabe.json'}: doppelter Name "
                    f"'{aufgabe['name']}' (schon in {Path(alter['ordner'])})")
            aufgaben[aufgabe["name"]] = aufgabe
    return [aufgaben[name] for name in sorted(aufgaben)]


def _lade_einzel(ordner: Path) -> dict:
    """Ein Aufgaben-Ordner: aufgabe.json prüfen und aufbereiten."""
    meta = ordner / "aufgabe.json"
    if not meta.is_file():
        raise AufgabenFehler(f"{meta}: aufgabe.json fehlt")
    try:
        daten = json.loads(meta.read_text(encoding="utf-8"))
    except ValueError as e:
        raise AufgabenFehler(f"{meta}: ungültiges JSON ({e})") from e
    if not isinstance(daten, dict):
        raise AufgabenFehler(f"{meta}: oberste Ebene muss ein Objekt sein")

    unbekannt = sorted(set(daten) - BEKANNT_FELDER)
    if unbekannt:
        raise AufgabenFehler(f"{meta}: unbekanntes Feld {', '.join(unbekannt)}")
    fehlend = [f for f in PFLICHT_FELDER if f not in daten]
    if fehlend:
        raise AufgabenFehler(f"{meta}: Pflichtfeld '{fehlend[0]}' fehlt")

    name = daten["name"]
    if not isinstance(name, str) or not NAMEN_PATTERN.match(name):
        raise AufgabenFehler(
            f"{meta}: 'name' muss a-z0-9- sein, höchstens 30 Zeichen (ist {name!r})")
    if name != ordner.name:
        raise AufgabenFehler(f"{meta}: 'name' ist '{name}', aber der Ordner heißt '{ordner.name}'")

    if not isinstance(daten["rolle"], str) or daten["rolle"] not in ROLLEN:
        raise AufgabenFehler(f"{meta}: 'rolle' muss eine von {ROLLEN} sein (ist {daten['rolle']!r})")
    pb = daten["pruefbefehl"]
    if pb is not None and not isinstance(pb, str):
        raise AufgabenFehler(f"{meta}: 'pruefbefehl' muss String oder null sein (ist {pb!r})")
    zeit = daten["zeitlimit_s"]
    if not isinstance(zeit, int) or isinstance(zeit, bool) or zeit <= 0:
        raise AufgabenFehler(f"{meta}: 'zeitlimit_s' muss eine positive ganze Zahl sein (ist {zeit!r})")
    if daten["gruppe"] not in GRUPPEN:
        raise AufgabenFehler(f"{meta}: 'gruppe' muss eine von {GRUPPEN} sein (ist {daten['gruppe']!r})")
    if "ausgabe" in daten and not isinstance(daten["ausgabe"], str):
        raise AufgabenFehler(f"{meta}: 'ausgabe' muss String sein (ist {daten['ausgabe']!r})")
    status = daten.get("erwarteter_status", "DONE")
    if status not in STATUS_WERTE:
        raise AufgabenFehler(f"{meta}: 'erwarteter_status' muss eine von {STATUS_WERTE} sein (ist {status!r})")
    netz = daten.get("braucht_netz", False)
    if not isinstance(netz, bool):
        raise AufgabenFehler(f"{meta}: 'braucht_netz' muss true/false sein (ist {netz!r})")

    # Endprüfung und Auftrag müssen da sein, sonst ist die Aufgabe unbrauchbar.
    if not (ordner / "auftrag.md").is_file():
        raise AufgabenFehler(f"{ordner / 'auftrag.md'}: auftrag.md fehlt")
    if not (ordner / "pruefung" / "pruefe.py").is_file():
        raise AufgabenFehler(f"{ordner / 'pruefung' / 'pruefe.py'}: pruefung/pruefe.py fehlt")

    return {
        "name": name,
        "rolle": daten["rolle"],
        "pruefbefehl": pb,
        "zeitlimit_s": zeit,
        "gruppe": daten["gruppe"],
        "ausgabe": daten.get("ausgabe"),
        "erwarteter_status": status,
        "braucht_netz": netz,
        "ordner": ordner.resolve(),
    }


def endpruefung(aufgabe: dict, arbeitsordner, zeitlimit: float = 300) -> tuple:
    """Verdeckte Endprüfung laufen lassen: (True|False|None, Begruendung).

    Startet `pruefe.py <absoluter arbeitsordner>` mit sys.executable;
    Arbeitsverzeichnis ist ein eigener Temp-Ordner, PYTHONDONTWRITEBYTECODE=1
    (die Prüfung darf nichts in den Worker-Ordner schreiben).
    Exit 0 → True, 1 → False; bei Zeitüberschreitung wird die ganze
    Prozessgruppe beendet und False geliefert. Ein unbehandelter Python-Fehler
    in pruefe.py endet ebenfalls mit 1, wird aber am Traceback von pruefe.py
    selbst erkannt und ergibt None (defekte Prüfung); ein Fehler im Worker-Code
    bleibt False.
    """
    pruefe = Path(aufgabe["ordner"]) / "pruefung" / "pruefe.py"
    if not pruefe.is_file():
        raise AufgabenFehler(f"{pruefe}: pruefung/pruefe.py fehlt")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryDirectory(prefix="bench-endpruefung-") as cwd:
        proc = subprocess.Popen(
            [sys.executable, str(pruefe), str(Path(arbeitsordner).resolve())],
            cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True)
        try:
            stdout, stderr = proc.communicate(timeout=zeitlimit)
        except subprocess.TimeoutExpired:
            _beende_prozessgruppe(proc)
            stdout, stderr = proc.communicate()
            return False, f"Zeitüberschreitung nach {zeitlimit}s; Prüfung beendet"
    if proc.returncode == 0:
        return True, _begruendung(stdout, stderr)
    if proc.returncode == 1:
        if _traceback_aus_pruefe_py(stderr, pruefe):
            return None, f"Prüfung selbst abgestürzt (Exit 1 mit Traceback von {pruefe})"
        return False, _begruendung(stdout, stderr)
    return None, f"Prüfung endete mit Exit-Code {proc.returncode}: {_begruendung(stdout, stderr)}"


def _beende_prozessgruppe(proc) -> None:
    """Ganze Prozessgruppe (start_new_session) hart beenden, damit keine
    Kindprozesse der Prüfung (z. B. unittest-Subprozess) übrig bleiben."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.wait(timeout=10)
    except Exception:
        pass


def _traceback_aus_pruefe_py(stderr: str, pruefe: Path) -> bool:
    """True, wenn stderr ein unbehandeltes Python-Traceback enthält, das die
    prüfende Datei selbst nennt — dann ist die Prüfung defekt, nicht der Worker."""
    return "Traceback (most recent call last)" in stderr and str(pruefe) in stderr


def _begruendung(stdout: str, stderr: str) -> str:
    """Kurze Begründung: letzte nicht leere Zeile von stdout, sonst stderr."""
    for text in (stdout, stderr):
        zeilen = [z for z in text.splitlines() if z.strip()]
        if zeilen:
            return zeilen[-1].strip()
    return "keine Ausgabe der Prüfung"


def loesung_anwenden(aufgabe: dict, arbeitsordner, task: str) -> None:
    """Lösung über den Worker-Ordner legen (nur für Tests).

    Kopiert den Inhalt von `loesung/` über den Arbeitsordner (überschreibt
    vorhandene Dateien). Eine Datei `loesung/_handoff.md` landet dabei in
    `.orchestra/<task>/handoff.md` des Arbeitsordners, nicht in dessen Wurzel.
    """
    loesung = Path(aufgabe["ordner"]) / "loesung"
    ziel = Path(arbeitsordner)
    if not loesung.is_dir():
        return                      # Aufgabe ohne Lösung: nichts zu tun
    shutil.copytree(loesung, ziel, dirs_exist_ok=True)
    handoff = ziel / "_handoff.md"
    if handoff.is_file():
        ziel_orch = ziel / ".orchestra" / task
        ziel_orch.mkdir(parents=True, exist_ok=True)
        shutil.move(str(handoff), str(ziel_orch / "handoff.md"))
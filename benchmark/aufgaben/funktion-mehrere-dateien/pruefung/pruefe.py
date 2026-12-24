#!/usr/bin/env python3
"""Endprüfung der Aufgabe `funktion-mehrere-dateien`.

Aufruf: `pruefe.py <worker-ordner>`.

Prüft drei Dinge:
1. Das Verhalten des Pakets `kontakte` ist korrekt: neue Gruppe mit Default,
   alte Dateien ohne Gruppe bleiben lesbar, `gruppen_zaehlen` zählt korrekt.
2. Die Befehlszeile funktioniert end-to-end (hinzufuegen mit und ohne
   --gruppe, neuer Befehl gruppen in geforderter Form und Sortierung,
   Exit-Codes unverändert).
3. Die Ergänzung betrifft tatsächlich vier Module (modell, speicher,
   auswertung, cli): jedes muss sich gegen den Ausgangsstand geändert haben.

Der Worker-Ordner wird nicht verändert. Exit: 0 bestanden, 1 nicht bestanden.
Nur Python-Standardbibliothek, kein pytest.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_AUSGANG = Path(__file__).resolve().parents[1] / "ausgangsstand" / "kontakte"
MODULE = ("modell.py", "speicher.py", "auswertung.py", "cli.py")

VERHALTENSPRUEFUNG = '''\
"""Verdeckte Verhaltensprüfung für das Paket kontakte (Endprüfung)."""
import json
import tempfile
from pathlib import Path

from kontakte import auswertung, modell, speicher

with tempfile.TemporaryDirectory() as tmp:
    tmp_path = Path(tmp)

    # Datenmodell: Default-Gruppe und optionales Schlüsselwort.
    kontakt = modell.kontakt_neu("anna", "123")
    assert kontakt == {"name": "anna", "telefon": "123", "gruppe": "allgemein"}, kontakt
    assert modell.kontakt_neu("bo", "456", gruppe="familie")["gruppe"] == "familie"

    # Alten Datei-Inhalt ohne gruppe einlesen: Default wird aufgefüllt.
    alt = tmp_path / "alt.json"
    alt.write_text(json.dumps({"kontakte": [{"name": "curt", "telefon": "789"}]}),
                   encoding="utf-8")
    geladen = speicher.laden(str(alt))
    assert geladen == [{"name": "curt", "telefon": "789", "gruppe": "allgemein"}], geladen

    # Geschriebene Datei enthält die Gruppe.
    neu = tmp_path / "neu.json"
    speicher.speichern(str(neu), [kontakt])
    daten = json.loads(neu.read_text(encoding="utf-8"))
    assert daten["kontakte"] == [kontakt], daten

    # Auswertung: Anzahl pro Gruppe.
    kontakte = [
        modell.kontakt_neu("anna", "1"),
        modell.kontakt_neu("bo", "2", gruppe="familie"),
        modell.kontakt_neu("cura", "3", gruppe="arbeit"),
        modell.kontakt_neu("dido", "4"),
    ]
    assert auswertung.gruppen_zaehlen([]) == {}, "leere Liste"
    erwartet = {"allgemein": 2, "familie": 1, "arbeit": 1}
    bekommen = auswertung.gruppen_zaehlen(kontakte)
    assert dict(bekommen) == erwartet, bekommen

print("verhalten ok")
'''


def _lauf(cmd, cwd, env=None, zeitlimit=120):
    """Kommando laufen lassen; gibt (returncode, stdout, stderr) zurück."""
    umgebung = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", HERDR_ENV="0")
    if env:
        umgebung.update(env)
    try:
        r = subprocess.run(cmd, cwd=str(cwd), env=umgebung,
                           capture_output=True, text=True, timeout=zeitlimit)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "Zeitüberschreitung"


def _fehlermeldung(stdout, stderr):
    """Kurze Begründung: letzte nicht leere Zeile, sonst Standardmeldung."""
    for text in (stdout, stderr):
        zeilen = [z for z in text.splitlines() if z.strip()]
        if zeilen:
            return zeilen[-1].strip()
    return "keine Ausgabe"


def _cli_zeilen(stdout):
    """CLI-Ausgabe des Befehls gruppen als Liste (gruppe, anzahl)."""
    paare = []
    for zeile in stdout.splitlines():
        zeile = zeile.strip()
        if not zeile:
            continue
        gruppe, trenner, anzahl = zeile.partition(": ")
        if not trenner:
            raise ValueError(f"Zeile ohne Format '{{gruppe}}: {{anzahl}}': {zeile!r}")
        paare.append((gruppe, int(anzahl.strip())))
    return paare


def main() -> int:
    if len(sys.argv) != 2:
        print("Aufruf: pruefe.py <worker-ordner>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    if not worker.is_dir():
        print(f"Nicht bestanden: Worker-Ordner {worker} existiert nicht")
        return 1

    with tempfile.TemporaryDirectory(prefix="bench-funktion-mehrere-dateien-") as tmp:
        tmp_path = Path(tmp)

        # 1. Verhalten der Python-API.
        pruef_ordner = tmp_path / "verhalten"
        pruef_ordner.mkdir()
        skript = pruef_ordner / "pruefe_verhalten.py"
        skript.write_text(VERHALTENSPRUEFUNG, encoding="utf-8")
        rc, out, err = _lauf([sys.executable, str(skript)], cwd=pruef_ordner,
                             env={"PYTHONPATH": str(worker)})
        if rc != 0:
            print(f"Nicht bestanden: Verhalten von kontakte falsch: {_fehlermeldung(out, err)}")
            return 1

        # 2. Befehlszeile end-to-end.
        daten = tmp_path / "kontakte.json"
        rc, out, err = _lauf([sys.executable, "-m", "kontakte.cli", "hinzufuegen",
                              str(daten), "anna", "123"], cwd=worker)
        if rc != 0:
            print(f"Nicht bestanden: hinzufuegen scheitert: {_fehlermeldung(out, err)}")
            return 1
        rc, out, err = _lauf([sys.executable, "-m", "kontakte.cli", "hinzufuegen",
                              str(daten), "bo", "456", "--gruppe", "familie"], cwd=worker)
        if rc != 0:
            print(f"Nicht bestanden: hinzufuegen mit --gruppe scheitert: "
                  f"{_fehlermeldung(out, err)}")
            return 1

        # Alter Datei-Inhalt ohne gruppe muss über die CLI lesbar bleiben.
        alt = tmp_path / "alt.json"
        alt.write_text(json.dumps({"kontakte": [{"name": "curt", "telefon": "789"}]}),
                       encoding="utf-8")
        rc, out, err = _lauf([sys.executable, "-m", "kontakte.cli", "gruppen",
                              str(alt)], cwd=worker)
        if rc != 0:
            print(f"Nicht bestanden: gruppen auf alter Datei ohne gruppe "
                  f"scheitert: {_fehlermeldung(out, err)}")
            return 1
        try:
            paare = _cli_zeilen(out)
        except ValueError as fehler:
            print(f"Nicht bestanden: gruppen-Ausgabe falsches Format: {fehler}")
            return 1
        if paare != [("allgemein", 1)]:
            print(f"Nicht bestanden: gruppen auf alter Datei: erwartet "
                  f"[('allgemein', 1)], bekommen {paare}")
            return 1

        rc, out, err = _lauf([sys.executable, "-m", "kontakte.cli", "gruppen",
                              str(daten)], cwd=worker)
        if rc != 0:
            print(f"Nicht bestanden: gruppen scheitert: {_fehlermeldung(out, err)}")
            return 1
        try:
            paare = _cli_zeilen(out)
        except ValueError as fehler:
            print(f"Nicht bestanden: gruppen-Ausgabe falsches Format: {fehler}")
            return 1
        if paare != sorted(paare) or dict(paare) != {"allgemein": 1, "familie": 1}:
            print(f"Nicht bestanden: gruppen-Ausgabe (alphabetisch nach Gruppe "
                  f"sortiert, Format '{{gruppe}}: {{anzahl}}'): {paare}")
            return 1

        # Bestehende Befehle und Exit-Codes unverändert.
        rc, out, err = _lauf([sys.executable, "-m", "kontakte.cli", "anzahl",
                              str(daten)], cwd=worker)
        if rc != 0 or out.strip() != "2":
            print(f"Nicht bestanden: anzahl funktioniert nicht mehr: rc={rc} {out!r}")
            return 1
        rc, out, err = _lauf([sys.executable, "-m", "kontakte.cli", "liste",
                              str(daten)], cwd=worker)
        if rc != 0 or "anna" not in out or "bo" not in out:
            print(f"Nicht bestanden: liste funktioniert nicht mehr: rc={rc} {out!r}")
            return 1
        for args in (["hinzufuegen", str(daten)], ["quiz", str(daten)], []):
            rc, _out, _err = _lauf([sys.executable, "-m", "kontakte.cli", *args],
                                    cwd=worker)
            if rc != 2:
                print(f"Nicht bestanden: Exit-Code bei Fehlbenutzung {args} ist {rc}, "
                      f"erwartet 2")
                return 1

        # 3. Struktur: alle vier Module wurden geändert.
        for modul in MODULE:
            worker_datei = worker / "kontakte" / modul
            original = REPO_AUSGANG / modul
            if not worker_datei.is_file():
                print(f"Nicht bestanden: kontakte/{modul} fehlt")
                return 1
            if worker_datei.read_bytes() == original.read_bytes():
                print(f"Nicht bestanden: kontakte/{modul} wurde gegenüber dem "
                      f"Ausgangszustand nicht geändert — die Ergänzung soll "
                      f"vier Module betreffen")
                return 1

    print("Endprüfung bestanden")
    return 0


if __name__ == "__main__":
    sys.exit(main())
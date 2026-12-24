#!/usr/bin/env python3
"""Endprüfung der Aufgabe `multi-file-feature`.

Aufruf: `check.py <worker-ordner>`.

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

REPO_START_STATE = Path(__file__).resolve().parents[1] / "start_state" / "kontakte"
MODULE = ("modell.py", "speicher.py", "auswertung.py", "cli.py")

BEHAVIOR_CHECK = '''\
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


def _run(cmd, cwd, env=None, time_limit=120):
    """Kommando laufen lassen; gibt (returncode, stdout, stderr) zurück."""
    proc_env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", HERDR_ENV="0")
    if env:
        proc_env.update(env)
    try:
        r = subprocess.run(cmd, cwd=str(cwd), env=proc_env,
                           capture_output=True, text=True, timeout=time_limit)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "Zeitüberschreitung"


def _error_message(stdout, stderr):
    """Kurze Begründung: letzte nicht leere Zeile, sonst Standardmeldung."""
    for text in (stdout, stderr):
        lines = [z for z in text.splitlines() if z.strip()]
        if lines:
            return lines[-1].strip()
    return "keine Ausgabe"


def _cli_lines(stdout):
    """CLI-Ausgabe des Befehls gruppen als Liste (gruppe, anzahl)."""
    pairs = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        group, separator, count = line.partition(": ")
        if not separator:
            raise ValueError(f"Zeile ohne Format '{{gruppe}}: {{anzahl}}': {line!r}")
        pairs.append((group, int(count.strip())))
    return pairs


def main() -> int:
    if len(sys.argv) != 2:
        print("Aufruf: check.py <worker-ordner>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    if not worker.is_dir():
        print(f"Nicht bestanden: Worker-Ordner {worker} existiert nicht")
        return 1

    with tempfile.TemporaryDirectory(prefix="bench-multi-file-feature-") as tmp:
        tmp_path = Path(tmp)

        # 1. Verhalten der Python-API.
        check_folder = tmp_path / "verhalten"
        check_folder.mkdir()
        script_path = check_folder / "pruefe_verhalten.py"
        script_path.write_text(BEHAVIOR_CHECK, encoding="utf-8")
        rc, out, err = _run([sys.executable, str(script_path)], cwd=check_folder,
                             env={"PYTHONPATH": str(worker)})
        if rc != 0:
            print(f"Nicht bestanden: Verhalten von kontakte falsch: {_error_message(out, err)}")
            return 1

        # 2. Befehlszeile end-to-end.
        data = tmp_path / "kontakte.json"
        rc, out, err = _run([sys.executable, "-m", "kontakte.cli", "hinzufuegen",
                              str(data), "anna", "123"], cwd=worker)
        if rc != 0:
            print(f"Nicht bestanden: hinzufuegen scheitert: {_error_message(out, err)}")
            return 1
        rc, out, err = _run([sys.executable, "-m", "kontakte.cli", "hinzufuegen",
                              str(data), "bo", "456", "--gruppe", "familie"], cwd=worker)
        if rc != 0:
            print(f"Nicht bestanden: hinzufuegen mit --gruppe scheitert: "
                  f"{_error_message(out, err)}")
            return 1

        # Alter Datei-Inhalt ohne gruppe muss über die CLI lesbar bleiben.
        old = tmp_path / "alt.json"
        old.write_text(json.dumps({"kontakte": [{"name": "curt", "telefon": "789"}]}),
                       encoding="utf-8")
        rc, out, err = _run([sys.executable, "-m", "kontakte.cli", "gruppen",
                              str(old)], cwd=worker)
        if rc != 0:
            print(f"Nicht bestanden: gruppen auf alter Datei ohne gruppe "
                  f"scheitert: {_error_message(out, err)}")
            return 1
        try:
            pairs = _cli_lines(out)
        except ValueError as errors:
            print(f"Nicht bestanden: gruppen-Ausgabe falsches Format: {errors}")
            return 1
        if pairs != [("allgemein", 1)]:
            print(f"Nicht bestanden: gruppen auf alter Datei: erwartet "
                  f"[('allgemein', 1)], bekommen {pairs}")
            return 1

        rc, out, err = _run([sys.executable, "-m", "kontakte.cli", "gruppen",
                              str(data)], cwd=worker)
        if rc != 0:
            print(f"Nicht bestanden: gruppen scheitert: {_error_message(out, err)}")
            return 1
        try:
            pairs = _cli_lines(out)
        except ValueError as errors:
            print(f"Nicht bestanden: gruppen-Ausgabe falsches Format: {errors}")
            return 1
        if pairs != sorted(pairs) or dict(pairs) != {"allgemein": 1, "familie": 1}:
            print(f"Nicht bestanden: gruppen-Ausgabe (alphabetisch nach Gruppe "
                  f"sortiert, Format '{{gruppe}}: {{anzahl}}'): {pairs}")
            return 1

        # Bestehende Befehle und Exit-Codes unverändert.
        rc, out, err = _run([sys.executable, "-m", "kontakte.cli", "anzahl",
                              str(data)], cwd=worker)
        if rc != 0 or out.strip() != "2":
            print(f"Nicht bestanden: anzahl funktioniert nicht mehr: rc={rc} {out!r}")
            return 1
        rc, out, err = _run([sys.executable, "-m", "kontakte.cli", "liste",
                              str(data)], cwd=worker)
        if rc != 0 or "anna" not in out or "bo" not in out:
            print(f"Nicht bestanden: liste funktioniert nicht mehr: rc={rc} {out!r}")
            return 1
        for args in (["hinzufuegen", str(data)], ["quiz", str(data)], []):
            rc, _out, _err = _run([sys.executable, "-m", "kontakte.cli", *args],
                                    cwd=worker)
            if rc != 2:
                print(f"Nicht bestanden: Exit-Code bei Fehlbenutzung {args} ist {rc}, "
                      f"erwartet 2")
                return 1

        # 3. Struktur: alle vier Module wurden geändert.
        for module in MODULE:
            worker_file = worker / "kontakte" / module
            original = REPO_START_STATE / module
            if not worker_file.is_file():
                print(f"Nicht bestanden: kontakte/{module} fehlt")
                return 1
            if worker_file.read_bytes() == original.read_bytes():
                print(f"Nicht bestanden: kontakte/{module} wurde gegenüber dem "
                      f"Ausgangszustand nicht geändert — die Ergänzung soll "
                      f"vier Module betreffen")
                return 1

    print("Endprüfung bestanden")
    return 0


if __name__ == "__main__":
    sys.exit(main())
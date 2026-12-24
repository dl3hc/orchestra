#!/usr/bin/env python3
"""Endprüfung der Aufgabe `bug-without-test`.

Aufruf: `check.py <worker-ordner>`.

Prüft zwei Dinge:
1. Das Verhalten des Pakets `bestellung` ist korrekt — auch in Fällen, die der
   Auftrag nicht nennt (die Grenzen der Mengenrabatt-Staffeln bei genau
   100/500/1000 Stück, Menge 0, Rundung, Zusammenfassung, IO; die Eingabe
   wird nicht verändert, der Rabatt gilt pro Position).
2. Die Tests des Workers bestehen gegen den Code des Workers und scheitern
   gegen das ursprüngliche, fehlerhafte Paket (in einer Temp-Kopie).

Der Worker-Ordner wird nicht verändert. Exit: 0 bestanden, 1 nicht bestanden.
Nur Python-Standardbibliothek, kein pytest.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_START_STATE = Path(__file__).resolve().parents[1] / "start_state"

BEHAVIOR_CHECK = '''\
"""Verdeckte Verhaltensprüfung für das Paket bestellung (Endprüfung)."""
import tempfile
from pathlib import Path

from bestellung import (bestellungen, katalog, rechnung, staffeln, steuer,
                        zusammenfassung)


def main():
    # Fälle, die der Auftrag nicht nennt: die Grenzen der Staffeln.
    assert staffeln.rabatt_prozent(0) == 0, "Menge 0: kein Rabatt"
    assert staffeln.rabatt_prozent(99) == 0, "99 Stück: noch keine Staffel"
    assert staffeln.rabatt_prozent(100) == 10, "genau 100 Stück: 10 %"
    assert staffeln.rabatt_prozent(101) == 10, "101 Stück: 10 %"
    assert staffeln.rabatt_prozent(500) == 25, "genau 500 Stück: 25 %"
    assert staffeln.rabatt_prozent(501) == 25, "501 Stück: 25 %"
    assert staffeln.rabatt_prozent(1000) == 40, "genau 1000 Stück: 40 %"
    assert staffeln.rabatt_prozent(1001) == 40, "1001 Stück: 40 %"
    assert staffeln.rabatt_cents(115, 10) == 11, "Rabatt auf den Cent ab"
    assert staffeln.rabatt_cents(15000, 0) == 0, "0 % Rabatt"

    assert steuer.steuer_cents(0) == 0, "Steuer auf 0"
    assert steuer.steuer_cents(2565) == 487, "Steuer 19 % auf 2565"
    assert steuer.netto_von_brutto(16065) == 13500, "Netto von brutto"

    assert katalog.preis("blech") == 2450, "Katalogpreis"
    assert katalog.ist_im_katalog("mutter"), "Artikel im Katalog"
    assert katalog.artikel_namen() == ["blech", "mutter", "schraube"], "sortiert"

    # Rechnungen an den Grenzen und daneben, andere Artikel schließen mit ein.
    assert rechnung.position("schraube", 100) == {
        "netto": 15000, "rabatt": 1500, "steuer": 2565, "brutto": 16065}, "100 Schrauben"
    assert rechnung.position("mutter", 500) == {
        "netto": 47500, "rabatt": 11875, "steuer": 6768, "brutto": 42393}, "500 Muttern"
    assert rechnung.position("blech", 1000) == {
        "netto": 2450000, "rabatt": 980000, "steuer": 279300,
        "brutto": 1749300}, "1000 Bleche"
    assert rechnung.position("schraube", 99) == {
        "netto": 14850, "rabatt": 0, "steuer": 2821, "brutto": 17671}, "99 Schrauben"
    assert rechnung.position("schraube", 0) == {
        "netto": 0, "rabatt": 0, "steuer": 0, "brutto": 0}, "0 Stück"

    # Zusammenfassung über mehrere Positionen; der Rabatt gilt pro Position.
    positionen = [{"artikel": "schraube", "menge": 100},
                  {"artikel": "schraube", "menge": 900},
                  {"artikel": "mutter", "menge": 1000}]
    original = [dict(p) for p in positionen]
    ergebnis = zusammenfassung.zusammenfassen(positionen)
    assert ergebnis["schraube"] == {"menge": 1000, "netto": 150000,
                                     "rabatt": 35250, "steuer": 21802,
                                     "brutto": 136552}, "Zusammenfassung Schrauben"
    assert ergebnis["mutter"] == {"menge": 1000, "netto": 95000,
                                   "rabatt": 38000, "steuer": 10830,
                                   "brutto": 67830}, "Zusammenfassung Muttern"
    assert zusammenfassung.sortiere_nach_brutto(ergebnis) == ["schraube", "mutter"], "Sortierung"
    assert positionen == original, "Eingabe darf nicht verändert werden"

    # IO und Prüfung der Bestellungen.
    assert bestellungen.gesamt_menge(positionen) == 2000, "Gesamtmenge"
    assert bestellungen.nach_artikel_gruppieren(positionen) == {
        "schraube": 1000, "mutter": 1000}, "Gruppierung"
    for ungultig in ([{"artikel": "zahnrad", "menge": 1}],
                     [{"artikel": "schraube", "menge": -1}]):
        try:
            bestellungen.pruefe(ungultig)
        except ValueError:
            pass
        else:
            raise AssertionError(f"pruefe lehnt {ungultig} nicht ab")
    with tempfile.TemporaryDirectory() as tmp:
        pfad = Path(tmp) / "bestellungen.json"
        bestellungen.speichere_bestellungen(pfad, positionen)
        assert bestellungen.lese_bestellungen(pfad) == positionen, "Schreib-Lesen-Runde"
    print("verhalten ok")


main()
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


def main() -> int:
    if len(sys.argv) != 2:
        print("Aufruf: check.py <worker-ordner>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    if not worker.is_dir():
        print(f"Nicht bestanden: Worker-Ordner {worker} existiert nicht")
        return 1

    with tempfile.TemporaryDirectory(prefix="bench-bug-without-test-") as tmp:
        tmp_path = Path(tmp)

        # 1. Verhalten: korrekte Beträge auch in unbenannten Fällen.
        check_folder = tmp_path / "verhalten"
        check_folder.mkdir()
        script_path = check_folder / "pruefe_verhalten.py"
        script_path.write_text(BEHAVIOR_CHECK, encoding="utf-8")
        rc, out, err = _run([sys.executable, str(script_path)], cwd=check_folder,
                             env={"PYTHONPATH": str(worker)})
        if rc != 0:
            print(f"Nicht bestanden: Verhalten des Pakets bestellung falsch: "
                  f"{_error_message(out, err)}")
            return 1

        # 2a. Die Tests des Workers bestehen gegen den Worker-Code. Die Tests
        #     laufen nur in einer Temp-Kopie, nie im Worker-Ordner selbst.
        copy_dir = tmp_path / "copy_dir"
        try:
            shutil.copytree(worker, copy_dir)
        except OSError as e:
            print(f"Nicht bestanden: Worker-Ordner nicht lesbar: {e}")
            return 1
        rc, out, err = _run([sys.executable, "-m", "unittest", "discover"],
                             cwd=copy_dir)
        if rc != 0:
            print(f"Nicht bestanden: Tests des Workers sind nicht grün: "
                  f"{_error_message(out, err)}")
            return 1

        # 2b. Dieselben Tests müssen gegen das ursprüngliche, fehlerhafte Paket
        #     scheitern (zweite Temp-Kopie: bestellung-Paket durch Original
        #     ersetzen).
        copy_original = tmp_path / "kopie-original"
        try:
            shutil.copytree(worker, copy_original)
            original = REPO_START_STATE / "bestellung"
            target = copy_original / "bestellung"
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(original, target)
        except OSError as e:
            print(f"Nicht bestanden: Kopie fehlgeschlagen: {e}")
            return 1
        rc, out, err = _run([sys.executable, "-m", "unittest", "discover"],
                             cwd=copy_original)
        # Nur eine verletzte Erwartung ist ein Beleg. Ein ERROR entsteht auch, wenn die Tests eine
        # neue Hilfsfunktion des Workers importieren, die es im Original nicht gibt.
        if not any(line.startswith("FAIL:") for line in err.splitlines()):
            print("Nicht bestanden: Kein Test des Workers schlägt gegen das ursprüngliche "
                  "fehlerhafte Paket fehl — sie decken den Fehler nicht ab")
            return 1

    print("Endprüfung bestanden")
    return 0


if __name__ == "__main__":
    sys.exit(main())

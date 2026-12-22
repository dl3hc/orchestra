#!/usr/bin/env python3
"""Betriebsart des Masters: `orchestra mode [sparsam|ausgewogen|schnell]`.

Zeigt oder ändert `master.mode` für das aktuelle Projekt (.orchestra/config.toml) und gibt die Regeln aus,
nach denen der Master ab dann arbeitet. tools/run_master.py setzt dieselben Regeln in den Master-Prompt ein.
Nur Python-Standardbibliothek."""
import os
import re
import sys

import konfig

REGELN = {
    "sparsam": """**Betriebsart sparsam:** Dein Kontingent geht vor. Selbst erledigst du nur Kleines, das in ein bis zwei Aufrufen mit zusammen höchstens etwa 100 Zeilen Ausgabe sicher fertig ist (eine Stelle ändern, einen Status abfragen). Reicht das nicht, vergib, was noch offen ist. Während ein Worker läuft, wartest du auf seine Meldung.""",
    "ausgewogen": """**Betriebsart ausgewogen:** Du wartest nicht untätig. Während ein Worker läuft, erledigst du etwas, das nicht von ihm abhängt und keine seiner Dateien berührt: ein fertiges Ergebnis abnehmen, den nächsten Auftrag schreiben und einreihen, eine offene Entscheidung klären, eine kleine, klar umrissene Änderung samt Prüfung. Umfangreiches Lesen, Recherche und Fleißarbeit bleiben beim Worker. Dein Budget dafür sind etwa {budget} neu gelesene Token je Auftrag; der Kurzbericht nennt den Verbrauch. Ist es verbraucht oder gibt es nichts Sinnvolles, warte.""",
    "schnell": """**Betriebsart schnell:** Die Gesamtdauer geht vor. Was andere Schritte aufhält, erledigst du selbst, auch wenn es mehr Kontingent kostet. Worker bekommen gleichzeitig Zuarbeit, die niemanden aufhält: Tests, Dokumentation, Recherche, Gegenprüfung, Durchsicht großer Mengen.""",
}
GEMEINSAM = """In jeder Betriebsart gilt: Was du übernimmst, bekommt kein Worker, und umgekehrt. Du und ein laufender Worker ändern nie dieselbe Datei."""


def regeln(k):
    text = REGELN[konfig.gueltig(k, "master.mode")]
    budget = f"{konfig.gueltig(k, 'master.budget_tokens'):,}".replace(",", ".")
    return f"{text.format(budget=budget)} {GEMEINSAM}"


def setze(name, projekt):
    """master.mode in .orchestra/config.toml setzen, alles andere in der Datei bleibt stehen."""
    pfad = os.path.join(projekt, ".orchestra", "config.toml")
    text = ""
    if os.path.exists(pfad):
        with open(pfad, encoding="utf-8") as fh:
            text = fh.read()
    zeile = f'mode = "{name}"'
    m = re.search(r"(?ms)^[ \t]*\[master\][^\n]*\n?(.*?)(?=^[ \t]*\[|\Z)", text)
    if m is None:
        text = text.rstrip("\n") + ("\n\n" if text.strip() else "") + f"[master]\n{zeile}\n"
    else:
        block, n = re.subn(r"(?m)^[ \t]*mode[ \t]*=.*$", zeile, m.group(1), count=1)
        kopf = text[:m.start(1)]
        text = (kopf if kopf.endswith("\n") else kopf + "\n") + (block if n else f"{zeile}\n{block}") + text[m.end(1):]
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".neu", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(pfad + ".neu", pfad)


def main(argv):
    projekt = os.getcwd()
    if len(argv) > 2 or (len(argv) == 2 and argv[1] not in REGELN):
        print(f"usage: orchestra mode [{'|'.join(REGELN)}]", file=sys.stderr)
        return 2
    vorher = konfig.lade(projekt)
    if any(m["schluessel"] is None for m in vorher.fehler):   # unlesbare Datei nicht umschreiben
        for m in vorher.fehler:
            print(f"FEHLER: {m['text']}", file=sys.stderr)
        return 1
    if len(argv) == 2:
        setze(argv[1], projekt)
    print(regeln(konfig.lade(projekt)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

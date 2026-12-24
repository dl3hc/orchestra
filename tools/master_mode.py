#!/usr/bin/env python3
"""Betriebsart des Masters: `orchestra mode [sparsam|ausgewogen|schnell]`.

Zeigt oder ändert `master.mode` für das aktuelle Projekt (.orchestra/config.toml) und gibt die Regeln aus,
nach denen der Master ab dann arbeitet. tools/run_master.py setzt dieselben Regeln in den Master-Prompt ein.
Nur Python-Standardbibliothek."""
import os
import re
import sys

import orch_config

RULES = {
    "sparsam": """**Betriebsart sparsam:** Dein Kontingent geht vor. Selbst erledigst du nur Kleines, das in ein bis zwei Aufrufen mit zusammen höchstens etwa 100 Zeilen Ausgabe sicher fertig ist (eine Stelle ändern, einen Status abfragen). Reicht das nicht, vergib, was noch offen ist. Während ein Worker läuft, wartest du auf seine Meldung.""",
    "ausgewogen": """**Betriebsart ausgewogen:** Du wartest nicht untätig. Während ein Worker läuft, erledigst du etwas, das nicht von ihm abhängt und keine seiner Dateien berührt: ein fertiges Ergebnis abnehmen, den nächsten Auftrag schreiben und einreihen, eine offene Entscheidung klären, eine kleine, klar umrissene Änderung samt Prüfung. Umfangreiches Lesen, Recherche und Fleißarbeit bleiben beim Worker. Dein Budget dafür sind etwa {budget} neu gelesene Token je Auftrag; der Kurzbericht nennt den Verbrauch. Ist es verbraucht oder gibt es nichts Sinnvolles, warte.""",
    "schnell": """**Betriebsart schnell:** Die Gesamtdauer geht vor. Was andere Schritte aufhält, erledigst du selbst, auch wenn es mehr Kontingent kostet. Worker bekommen gleichzeitig Zuarbeit, die niemanden aufhält: Tests, Dokumentation, Recherche, Gegenprüfung, Durchsicht großer Mengen.""",
}
SHARED = """In jeder Betriebsart gilt: Was du übernimmst, bekommt kein Worker, und umgekehrt. Du und ein laufender Worker ändern nie dieselbe Datei."""


def mode_rules(k):
    text = RULES[orch_config.validate(k, "master.mode")]
    budget = f"{orch_config.validate(k, 'master.budget_tokens'):,}".replace(",", ".")
    return f"{text.format(budget=budget)} {SHARED}"


def set_mode(name, project):
    """master.mode in .orchestra/config.toml setzen, alles andere in der Datei bleibt stehen."""
    path = os.path.join(project, ".orchestra", "config.toml")
    text = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    line = f'mode = "{name}"'
    m = re.search(r"(?ms)^[ \t]*\[master\][^\n]*\n?(.*?)(?=^[ \t]*\[|\Z)", text)
    if m is None:
        text = text.rstrip("\n") + ("\n\n" if text.strip() else "") + f"[master]\n{line}\n"
    else:
        block, n = re.subn(r"(?m)^[ \t]*mode[ \t]*=.*$", line, m.group(1), count=1)
        header = text[:m.start(1)]
        text = (header if header.endswith("\n") else header + "\n") + (block if n else f"{line}\n{block}") + text[m.end(1):]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(path + ".new", path)


def main(argv):
    project = os.getcwd()
    if len(argv) > 2 or (len(argv) == 2 and argv[1] not in RULES):
        print(f"usage: orchestra mode [{'|'.join(RULES)}]", file=sys.stderr)
        return 2
    previous = orch_config.load_config(project)
    if any(m["key"] is None for m in previous.errors):   # unlesbare Datei nicht umschreiben
        for m in previous.errors:
            print(f"ERROR: {m['text']}", file=sys.stderr)
        return 1
    if len(argv) == 2:
        set_mode(argv[1], project)
    print(mode_rules(orch_config.load_config(project)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

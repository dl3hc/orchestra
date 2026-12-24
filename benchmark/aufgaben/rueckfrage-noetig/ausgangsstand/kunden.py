"""Kundendaten lesen und schreiben."""
import json


def laden(pfad="daten/kunden.json"):
    with open(pfad, encoding="utf-8") as datei:
        return json.load(datei)


def speichern(kunden, pfad="daten/kunden.json"):
    with open(pfad, "w", encoding="utf-8") as datei:
        json.dump(kunden, datei, ensure_ascii=False, indent=2)
        datei.write("\n")

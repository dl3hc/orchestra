"""Befehlszeile für die Kontaktverwaltung.

Benutzung:
    python3 -m kontakte.cli hinzufuegen <datei> <name> <telefon>
    python3 -m kontakte.cli liste <datei>
    python3 -m kontakte.cli anzahl <datei>
"""
import sys

from kontakte import auswertung, modell, speicher


def main(argv):
    """Kommando ausführen; Rückgabe ist der Exit-Code (0 oder 2)."""
    if len(argv) < 3:
        print("Benutzung: cli.py <hinzufuegen|liste|anzahl> <datei>", file=sys.stderr)
        return 2
    kommando, datei = argv[1], argv[2]
    if kommando == "hinzufuegen":
        if len(argv) != 5:
            print("Benutzung: cli.py hinzufuegen <datei> <name> <telefon>",
                  file=sys.stderr)
            return 2
        _, _, datei, name, telefon = argv
        kontakte = speicher.laden(datei)
        kontakte.append(modell.kontakt_neu(name, telefon))
        speicher.speichern(datei, kontakte)
        print(f"{name} gespeichert")
        return 0
    if kommando == "liste":
        if len(argv) != 3:
            print("Benutzung: cli.py liste <datei>", file=sys.stderr)
            return 2
        for kontakt in speicher.laden(datei):
            print(f"{kontakt['name']} <{kontakt['telefon']}>")
        return 0
    if kommando == "anzahl":
        if len(argv) != 3:
            print("Benutzung: cli.py anzahl <datei>", file=sys.stderr)
            return 2
        print(auswertung.anzahl(speicher.laden(datei)))
        return 0
    print(f"Unbekanntes Kommando: {kommando}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
"""Befehlszeile für die Kontaktverwaltung.

Benutzung:
    python3 -m kontakte.cli hinzufuegen <datei> <name> <telefon> [--gruppe <gruppe>]
    python3 -m kontakte.cli liste <datei>
    python3 -m kontakte.cli anzahl <datei>
    python3 -m kontakte.cli gruppen <datei>
"""
import sys

from kontakte import auswertung, modell, speicher


def _hinzufuegen(argv):
    """hinzufuegen <datei> <name> <telefon> [--gruppe <gruppe>]; gibt den Exit-Code zurück."""
    argumente = argv[1:]
    gruppe = None
    if len(argumente) == 6 and argumente[4] == "--gruppe":
        gruppe = argumente[5]
        argumente = argumente[:4]
    if len(argumente) != 4:
        print("Benutzung: cli.py hinzufuegen <datei> <name> <telefon> "
              "[--gruppe <gruppe>]", file=sys.stderr)
        return 2
    _, datei, name, telefon = argumente
    kontakte = speicher.laden(datei)
    if gruppe is None:
        kontakte.append(modell.kontakt_neu(name, telefon))
    else:
        kontakte.append(modell.kontakt_neu(name, telefon, gruppe=gruppe))
    speicher.speichern(datei, kontakte)
    print(f"{name} gespeichert")
    return 0


def main(argv):
    """Kommando ausführen; Rückgabe ist der Exit-Code (0 oder 2)."""
    if len(argv) < 3:
        print("Benutzung: cli.py <hinzufuegen|liste|anzahl|gruppen> <datei>",
              file=sys.stderr)
        return 2
    kommando, datei = argv[1], argv[2]
    if kommando == "hinzufuegen":
        return _hinzufuegen(argv)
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
    if kommando == "gruppen":
        if len(argv) != 3:
            print("Benutzung: cli.py gruppen <datei>", file=sys.stderr)
            return 2
        zaehlung = auswertung.gruppen_zaehlen(speicher.laden(datei))
        for gruppe in sorted(zaehlung):
            print(f"{gruppe}: {zaehlung[gruppe]}")
        return 0
    print(f"Unbekanntes Kommando: {kommando}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
"""Exporte für Datensätze der Vereinsdatenbank.

Die drei Exporte `exportiere_kunden`, `exportiere_artikel` und
`exportiere_bestellungen` arbeiten nach dem gleichen Ablauf: Sie gehen
die Einträge durch, filtern nach Aktiv-Flag und Lösch-Markierung,
prüfen Name, Kategorie und Wert, sortieren nach Kategorie und Wert und
bilden daraus semikolongetrennte CSV-Zeilen.

Jeder Eintrag ist ein Wörterbuch mit diesen Schlüsseln:

- ``name``:      Text, der in die Zeile soll;
- ``kategorie``: Text, der die Zeile ordnet;
- ``wert``:      Zahl (Ganzzahl oder Fließkommazahl) der Zeile;
- ``aktiv``:     nur Einträge mit wahrem Aktiv-Flag kommen in den
                 Export (fehlt der Schlüssel, gilt ``False``);
- ``geloescht``: Einträge mit wahrer Lösch-Markierung bleiben außen
                 vor (fehlt der Schlüssel, gilt ``False``).

Beispiel:

    >>> daten = [{"name": "Anna", "kategorie": "Mitglied",
    ...           "wert": 1, "aktiv": True}]
    >>> exportiere_kunden(daten)
    ['Anna;Mitglied;1']
"""


def exportiere_kunden(kunden):
    """Exportiert aktive Kunden als Liste von CSV-Zeilen.

    Der Ablauf ist der gleiche wie bei den anderen beiden Exporten:
    filtern, prüfen, sortieren, Zeilen bilden.

    Beispiel:

    >>> exportiere_kunden([{"name": "Anna", "kategorie": "Mitglied",
    ...                     "wert": 1, "aktiv": True}])
    ['Anna;Mitglied;1']
    """
    daten = []
    for eintrag in kunden:
        # Ohne Aktiv-Flag kommt der Eintrag nicht in den Export.
        if not eintrag.get("aktiv", False):
            continue
        # Gelöschte Einträge bleiben außen vor.
        if eintrag.get("geloescht", False):
            continue
        # Ein Eintrag ohne Namen lässt sich nicht bezeichnen.
        if not eintrag["name"]:
            continue
        # Namen müssen Text sein, damit die Zeile stimmt.
        if not isinstance(eintrag["name"], str):
            continue
        # Die Kategorie ordnet ein; ohne Text keine Zeile.
        if not isinstance(eintrag["kategorie"], str):
            continue
        # Der Wert muss eine Zahl sein; fehlt der Schlüssel, stimmt
        # die Zeile nicht.
        wert = eintrag["wert"]
        if not isinstance(wert, (int, float)):
            continue
        # Rand-Leerzeichen stören die Zeile nicht.
        name = eintrag["name"].strip()
        kategorie = eintrag["kategorie"].strip()
        if not name or not kategorie:
            continue
        daten.append((name, kategorie, wert))
    # Sortierung: erst Kategorie, dann Wert — aufsteigend.
    sortiert = sorted(daten, key=lambda datensatz: (datensatz[1], datensatz[2]))
    zeilen = []
    for name, kategorie, wert in sortiert:
        # Je Eintrag eine Zeile: Name; Kategorie; Wert.
        zeilen.append(f"{name};{kategorie};{wert}")
    return zeilen


def exportiere_artikel(artikel):
    """Exportiert aktive Artikel als Liste von CSV-Zeilen.

    Der Ablauf ist der gleiche wie bei den anderen beiden Exporten:
    filtern, prüfen, sortieren, Zeilen bilden.

    Beispiel:

    >>> exportiere_artikel([{"name": "Bohle", "kategorie": "Holz",
    ...                      "wert": 2, "aktiv": True}])
    ['Bohle;Holz;2']
    """
    daten = []
    for eintrag in artikel:
        # Ohne Aktiv-Flag kommt der Eintrag nicht in den Export.
        if not eintrag.get("aktiv", False):
            continue
        # Gelöschte Einträge bleiben außen vor.
        if eintrag.get("geloescht", False):
            continue
        # Ein Eintrag ohne Namen lässt sich nicht bezeichnen.
        if not eintrag["name"]:
            continue
        # Namen müssen Text sein, damit die Zeile stimmt.
        if not isinstance(eintrag["name"], str):
            continue
        # Die Kategorie ordnet ein; ohne Text keine Zeile.
        if not isinstance(eintrag["kategorie"], str):
            continue
        # Der Wert muss eine Zahl sein; fehlt der Schlüssel, stimmt
        # die Zeile nicht.
        wert = eintrag["wert"]
        if not isinstance(wert, (int, float)):
            continue
        # Rand-Leerzeichen stören die Zeile nicht.
        name = eintrag["name"].strip()
        kategorie = eintrag["kategorie"].strip()
        if not name or not kategorie:
            continue
        daten.append((name, kategorie, wert))
    # Sortierung: erst Kategorie, dann Wert — bei unterschiedlichen
    # Werten innerhalb einer Kategorie absteigend nach Wert.
    sortiert = sorted(daten, key=lambda datensatz: (datensatz[1], -datensatz[2]))
    zeilen = []
    for name, kategorie, wert in sortiert:
        # Je Eintrag eine Zeile: Name; Kategorie; Wert.
        zeilen.append(f"{name};{kategorie};{wert}")
    return zeilen


def exportiere_bestellungen(bestellungen):
    """Exportiert aktive Bestellungen als Liste von CSV-Zeilen.

    Der Ablauf ist der gleiche wie bei den anderen beiden Exporten:
    filtern, prüfen, sortieren, Zeilen bilden.

    Beispiel:

    >>> exportiere_bestellungen([{"name": "Kralle", "kategorie": "Werkzeug",
    ...                           "wert": 3, "aktiv": True}])
    ['Kralle;Werkzeug;3']
    """
    daten = []
    for eintrag in bestellungen:
        # Ohne Aktiv-Flag kommt der Eintrag nicht in den Export.
        if not eintrag.get("aktiv", False):
            continue
        # Gelöschte Einträge bleiben außen vor.
        if eintrag.get("geloescht", False):
            continue
        # Ein Eintrag ohne Namen lässt sich nicht bezeichnen.
        if not eintrag["name"]:
            continue
        # Namen müssen Text sein, damit die Zeile stimmt.
        if not isinstance(eintrag["name"], str):
            continue
        # Die Kategorie ordnet ein; ohne Text keine Zeile.
        if not isinstance(eintrag["kategorie"], str):
            continue
        # Der Wert muss eine Zahl sein; fehlt der Schlüssel, gilt er
        # als 0.
        wert = eintrag.get("wert", 0)
        if not isinstance(wert, (int, float)):
            continue
        # Rand-Leerzeichen stören die Zeile nicht.
        name = eintrag["name"].strip()
        kategorie = eintrag["kategorie"].strip()
        if not name or not kategorie:
            continue
        daten.append((name, kategorie, wert))
    # Sortierung: erst Kategorie, dann Wert — aufsteigend.
    sortiert = sorted(daten, key=lambda datensatz: (datensatz[1], datensatz[2]))
    zeilen = []
    for name, kategorie, wert in sortiert:
        # Je Eintrag eine Zeile: Name; Kategorie; Wert.
        zeilen.append(f"{name};{kategorie};{wert}")
    return zeilen
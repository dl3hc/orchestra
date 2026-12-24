"""Exporte für Datensätze der Vereinsdatenbank.

Die drei Exporte `exportiere_kunden`, `exportiere_artikel` und
`exportiere_bestellungen` teilen sich einen gemeinsamen Ablauf, der hier
nur noch an einer Stelle steht (`_exportiere`). Die öffentlichen Namen
und Signaturen bleiben wie im Ausgangsstand.

Die beiden Unterschiede zwischen den Exporten bleiben absichtlich
erhalten und werden über Parameter gesteuert:

- `wert_fehlt_als_null`: fehlt der Schlüssel "wert", gilt er als 0
  (sonst wird der Schlüssel verlangt);
- `werte_absteigend`: innerhalb einer Kategorie absteigend nach Wert
  sortieren (sonst aufsteigend).
"""


def _exportiere(eintraege, wert_fehlt_als_null=False, werte_absteigend=False):
    """Der gemeinsame Ablauf aller drei Exporte.

    Einträge durchgehen, nach Aktiv-Flag und Lösch-Markierung filtern,
    Name, Kategorie und Wert prüfen, nach Kategorie und Wert sortieren
    und semikolongetrennte Zeilen bilden.
    """
    daten = []
    for eintrag in eintraege:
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
        # Der Wert muss eine Zahl sein; je nach Export fehlt der
        # Schlüssel entweder oder er gilt dann als 0.
        wert = eintrag.get("wert", 0) if wert_fehlt_als_null else eintrag["wert"]
        if not isinstance(wert, (int, float)):
            continue
        # Rand-Leerzeichen stören die Zeile nicht.
        name = eintrag["name"].strip()
        kategorie = eintrag["kategorie"].strip()
        if not name or not kategorie:
            continue
        daten.append((name, kategorie, wert))
    # Sortierung: erst Kategorie, dann Wert — aufsteigend oder bei
    # `werte_absteigend` nach Wert absteigend.
    if werte_absteigend:
        sortiert = sorted(daten, key=lambda datensatz: (datensatz[1], -datensatz[2]))
    else:
        sortiert = sorted(daten, key=lambda datensatz: (datensatz[1], datensatz[2]))
    zeilen = []
    for name, kategorie, wert in sortiert:
        # Je Eintrag eine Zeile: Name; Kategorie; Wert.
        zeilen.append(f"{name};{kategorie};{wert}")
    return zeilen


def exportiere_kunden(kunden):
    """Exportiert aktive Kunden als Liste von CSV-Zeilen."""
    return _exportiere(kunden)


def exportiere_artikel(artikel):
    """Exportiert aktive Artikel als Liste von CSV-Zeilen."""
    return _exportiere(artikel, werte_absteigend=True)


def exportiere_bestellungen(bestellungen):
    """Exportiert aktive Bestellungen als Liste von CSV-Zeilen."""
    return _exportiere(bestellungen, wert_fehlt_als_null=True)
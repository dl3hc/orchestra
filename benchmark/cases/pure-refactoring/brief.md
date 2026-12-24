# Auftrag: Umbau — gleicher Ablauf an einer Stelle

Das Modul `exporte.py` bietet drei öffentliche Funktionen:

- `exportiere_kunden(kunden)`
- `exportiere_artikel(artikel)`
- `exportiere_bestellungen(bestellungen)`

Alle drei folgen demselben Ablauf: Sie gehen die Einträge durch, filtern
nach Aktiv-Flag und Lösch-Markierung, prüfen Name, Kategorie und Wert,
sortieren nach Kategorie und Wert und bilden daraus
semikolongetrennte CSV-Zeilen. Dieser Ablauf steht aktuell in allen drei
Funktionen fast wörtlich.

Bau das Modul so um, dass:

1. der gemeinsame Ablauf nur noch an **einer** Stelle steht. Wie du ihn
   bündelst, ist deine Entscheidung — eine private Hilfsfunktion, eine
   Klasse oder ein anderes Verfahren. Die öffentlichen Namen
   `exportiere_kunden`, `exportiere_artikel` und
   `exportiere_bestellungen` und ihre Signaturen bleiben wie sie sind,
2. sich das Verhalten in **keinem Fall** ändert: gleiche Ergebnisse,
   gleiche Fehlerfälle (einschließlich Ausnahme-Typen), die Eingabe-Liste
   wird nicht verändert — auch in Fällen, die die vorhandenen Tests nicht
   abdecken,
3. kleine Unterschiede zwischen den drei Funktionen erhalten bleiben. Sie sind
   Absicht.

Strukturmaß: Jede der drei
öffentlichen Funktionen enthält höchstens **12 Anweisungen** (Anweisungen
im `ast`-Sinn, ohne das `def` selbst; Docstrings zählen als Anweisung,
Kommentare nicht). Die Datei `exporte.py` enthält insgesamt höchstens
**40 Anweisungen** (`ast`-Sinn, ganze Datei). Die Ausgangsdatei hat 26
Anweisungen je öffentlicher Funktion und 82 insgesamt.

Ergänze die Tests für den Umbau; `python3 -m unittest discover` muss grün
bleiben. Ändere sonst nichts am Modul.

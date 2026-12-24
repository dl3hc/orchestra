# Auftrag: Falsche Beträge im Paket `bestellung` beheben

Das Paket `bestellung` rechnet Beträge von Bestellungen aus; alle Beträge
sind ganze Cent. Die vorhandenen Tests sind grün, aber ein Betrag wird
falsch ausgewiesen:

**Symptom:** Eine Bestellung mit genau 100 Schrauben (1,50 € Stück) soll
10 % Mengenrabatt erhalten. Die Rabattregeln des Shops lauten:

- ab 100 Stück: 10 %
- ab 500 Stück: 25 %
- ab 1000 Stück: 40 %

Erwartete Rechnung für 100 Schrauben: netto 15000 Cent, Rabatt 1500 Cent,
Umsatzsteuer 19 % auf 13500 Cent = 2565 Cent, brutto **16065 Cent**.
Tatsächlich wird kein Rabatt gewährt: Umsatzsteuer 2850 Cent, brutto
**17850 Cent**.

## Aufgabe

1. Finde die Ursache der falschen Beträge und behebe sie. Öffentliche API
   (Funktionsnamen, Parameter, Rückgaben) und Paketstruktur bleiben unverändert.
2. Ergänze Tests, die den Fehler abdecken: Tests, die mit dem ursprünglichen
   Code fehlschlagen und mit dem behobenen Code bestehen.

## Abnahme

`python3 -m unittest discover` ist grün. Ändere sonst nichts am Paket.

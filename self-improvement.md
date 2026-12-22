# Selbstverbesserung: Ziel und Stand

Diese Datei hält, was Orchestra leisten soll, und die Zielwerte der Kennzahlen.
Sie ist öffentlich: keine Projektnamen, keine Pfade, keine Auftragstexte und
keine Logauszüge aus Sessions — diese Regel gilt für diese Datei.
`orchestra improve` liest hier nur die Tabelle unter „Kennzahlen" und ändert
sie nie; Messwerte trägt der Mensch nach einer Session von Hand ein.

## Ziel

Der Master plant, entscheidet, nimmt ab und arbeitet mit, statt zu warten;
lokale Worker führen aus. Der Maßstab: weniger Fehlschläge und weniger
Kontingent bei gleicher Qualität der Ergebnisse.

## Kennzahlen

| Schlüssel | Bedeutung | Richtung | Zielwert | letzter Messwert |
|---|---|---|---|---|
| `erster_versuch_abgenommen` | Anteil der Aufträge, die beim ersten Versuch die Abnahme bestehen | mindestens | 80 % | 50 % (3 von 6) |
| `blockiert_wegen_komprimierungsgrenze` | Anteil beendeter Läufe, die an der Komprimierungsgrenze scheitern | höchstens | 5 % | 25 % (2 von 8) |
| `verlorene_worker_zeit` | Anteil der gesamten Worker-Zeit, der in Läufen ohne verwertbares Ergebnis steckt | höchstens | 10 % | 55 % |
| `master_token_je_auftrag` | Vom Master gelesene Token je abgeschlossenem Auftrag | sinkend | (kein Zielwert) | 2,5 Mio. |

Ausgangswerte: eine Session mit acht Läufen, gemessen mit dem Stand vor dem Umbau (Grenze 5, keine Fortschrittsprüfung),
bewusste Abbrüche nicht mitgezählt. Die Token enthalten wiederholt aus dem Cache Gelesenes.

## Offene Schwachstellen

- Aufträge zu groß zugeschnitten: 2 von 6 Aufträgen endeten an der Komprimierungsgrenze.
- Lauf bricht beim Zusammenfassen oder an der Ausgabegrenze ab: 2 Läufe.

## Entscheidungen

Übernommene oder verworfene Änderungen stehen hier: kurz, mit Messergebnis.

- (noch keine)
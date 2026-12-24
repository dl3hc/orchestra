# Orchestra: Messwerte

Gemessene Tabellen aus dem README, hier her verschoben. Alle Werte unverändert übernommen.

## Kontextlänge (gemessen am 2026-12-19 auf dem Ollama-Server, GPU ~24 GB)
Gemessen mit neuem, nicht gecachtem Prompt; „erstes Token“ = Wartezeit, bis die Antwort beginnt.

| Modell, num_ctx | Prompt 25k | Prompt 50k | Prompt 92k | im VRAM |
|---|---|---|---|---|
| qwen4 (56B), 128k | 68 tok/s, erstes Token 16 s | 64 tok/s, 19 s | **63 tok/s, 37 s** | 21/36 GB (Rest auf CPU) |
| **qwen4, 64k** ← gewählt | ~108 tok/s | – | – | komplett |
| qwen3-coder 30B, 64k | 54 tok/s, 14 s | 34 tok/s, 24 s | – | komplett |
| qwen3-coder 30B, 128k | 53 tok/s | 31 tok/s | 19 tok/s, 50 s | 24,2/24,6 GB |
| qwen3.8 27B, 128k | 30 tok/s, 28 s | 26 tok/s, 54 s | 21 tok/s, 115 s | komplett |

**Entscheidung:** qwen4 mit 64k Kontext für alle Rollen. Es liegt damit ganz im VRAM und schreibt schneller als mit 128k.
Reicht der Kontext nicht, fasst OpenCode zusammen und arbeitet weiter. Gemessen mit einem kontextlastigen Auftrag
(30 Berichte, 90 Felder), je zwei Läufe ohne Zusammenfassung auf Vorrat:

| Kontext | tok/s im Worker | Komprimierungen | richtige Felder |
|---|---|---|---|
| 128k | 87 / 81 | 0 / 1 | 90 / 90 |
| **64k** | 126 / 125 | 4 / 2 | 90 / 90 |
| 32k (1 Lauf, mit Vorrat) | – | 10 | 82 |
| 16k (1 Lauf, mit Vorrat) | – | 7 | abgebrochen |

Viele Komprimierungen kosten Genauigkeit, deshalb hält ein Worker nach mehr als 5 an. Die Zusammenfassung auf Vorrat ist
aus (`"background": false`), weil der Worker dabei bis zu 59 s stillstand. Bei 64k `num_batch` **nicht** auf 2048 setzen:
Das Modell passt dann nicht mehr in den VRAM, und das Schreiben fällt von 108 auf 55 tok/s.
Neu messen: `tools/bench_ctx.py` (Tempo) und `tools/bench_suite.py` (ganze Aufträge, siehe README, „Benchmark“).

## Parallele Worker (gemessen am 2026-12-19 auf dem Ollama-Server)
**Ein Worker zur Zeit** (durchgesetzt mit `ORCHESTRA_MAX_WORKERS=1`). Ein zweiter lohnt sich nur, wenn einer davon viel auf anderes wartet als auf das
Modell (Webseiten, lange Testläufe). Ab drei wird nur die Warteschlange länger.

Ollama arbeitet gleichzeitige Anfragen hier nacheinander ab. Je 400 Token Ausgabe, kurzer Prompt, 2 Runden:

| Gleichzeitige Anfragen | Durchsatz gesamt | letzte Antwort fertig nach |
|---|---|---|
| 1 | 69–70 tok/s | 6 s |
| 2 | 71–75 tok/s | 11 s |
| 3 | 70–72 tok/s | 17 s |

Zwei kleine Coder-Tasks (je ein Python-Modul mit Tests), erst nacheinander, dann gleichzeitig:

| Runde | nacheinander (Summe) | gleichzeitig (bis beide fertig) |
|---|---|---|
| 1 | 132 s, 9.822 Token | 92 s, 6.645 Token |
| 2 | 74 s, 5.735 Token | 210 s, 13.869 Token |
| **Durchsatz gesamt** | **76 tok/s** | **68 tok/s** |

Die Laufzeiten allein sind nicht vergleichbar: Dasselbe Modell schreibt für denselben Auftrag mal doppelt so viel wie beim
nächsten Mal. Pro Token waren zwei Worker zusammen nicht schneller, sondern etwa 10 % langsamer, und jeder einzelne lief
nur etwa halb so schnell. Es sind nur zwei Runden, die 10 % sind also ein grober Wert.

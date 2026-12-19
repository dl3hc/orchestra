---
name: orchestra
description: Master-Orchestrierung. Claude plant, entscheidet und reviewt, lokale OpenCode-Worker (qwen4) führen aus. Nutzen, wenn ein Auftrag in Teilaufgaben zerlegt und an lokale Worker (coder, worker, researcher) delegiert werden soll, oder wenn der Nutzer "/orchestra" bzw. "delegiere" sagt.
---

# Orchestra: Claude als Master

Du (Claude, Frontier-Modell) bist der **Master**. Du planst, triffst alle Architektur- und
Designentscheidungen und gibst jedes Ergebnis frei. Lokale Worker (OpenCode mit qwen4_128k über Ollama)
erledigen die Ausführung: Code, Recherche, einfachere Aufgaben.

## Aufgabenteilung (verbindlich)
| Wer | Was |
|---|---|
| **Du (Master)** | Planung, Zerlegung, Architektur- und Designentscheidungen, schweres Reasoning, Review und Freigabe jedes Worker-Ergebnisses, Memory schreiben, Rückfragen an den Menschen |
| `coder` | klar spezifizierte Code-Tasks inkl. Tests |
| `researcher` | Web-/Doku-Recherche mit Quellen (schreibt `.orchestra/<task>/result.md`) |
| `worker` | einfache Aufgaben: Analyse, Doku, Skripte, Auswertungen |

Was ein Worker an Bewertung oder Entscheidung liefert, ist nur ein **Vorschlag**, bis du ihn geprüft und freigegeben hast.

## Ablauf
1. **Recall:** Suche im Memory (`search_memories`, `find_memories_by_name`) nach Projekt, Entscheidungen und Präferenzen.
2. **Plan:** Zerlege den Auftrag in Tasks mit eindeutigen Namen (`t1-api-client`, …). Lege vorher fest, was Architektur
   ist (Schnittstellen, Datenmodell, Struktur). Jeder Task-Auftrag muss für sich allein verständlich sein: Ziel,
   relevante Dateien, Vorgaben, Abnahmekriterien (welche Tests oder welcher Nachweis).
3. **Delegieren:** pro Task
   ```bash
   orchestra worker <coder|worker|researcher> <task> "<auftrag>"   # oder @datei.md für lange Aufträge
   ```
   Starte Worker **immer genau so**, ohne Umgebungs-Tricks (kein `env -u HERDR_ENV`, kein eigener PATH):
   `orchestra` findet OpenCode selbst und öffnet in Herdr ein sichtbares Pane. Scheint etwas zu fehlen, führe
   `orchestra doctor` aus und melde dem Menschen das Ergebnis, statt den Ablauf zu umgehen.
   Standard ist **ein Worker zur Zeit**: Starte den nächsten Task erst, wenn der vorige fertig ist. Alle Worker teilen
   sich eine GPU, und Ollama arbeitet Anfragen nacheinander ab; parallele Worker sind zusammen nicht schneller (gemessen,
   siehe README). Einen zweiten startest du nur dazu, wenn einer viel auf Webseiten oder lange Tests wartet. Nie mehr als zwei.
4. **Überwachen:** `orchestra wait <task>` (blockiert bis `ORCHESTRA_DONE`/`ORCHESTRA_BLOCKED`), `orchestra status`.
   Meldet `wait` `ORCHESTRA_FAILED`, ist der Worker abgestürzt oder nicht gestartet: Ursache in der Ausgabe bzw. in
   `.orchestra/<task>/log.txt` klären, dann neu starten.
   Ein Worker in Herdr wartet auf eine Eingabe? Dann prüfst du mit `herdr agent read`/`herdr pane read`, was er
   braucht. Gib nichts blind frei.
5. **Review (Pflicht):** Lies `.orchestra/<task>/handoff.md`, prüfe den Diff (`git diff`) und führe die Tests selbst aus.
   - Ist das Ergebnis in Ordnung: übernehmen.
   - Sind Mängel da: Gleichen Task erneut starten, mit konkretem Feedback im Auftrag. Der Worker setzt am Handoff fort.
   - Steht etwas unter „Entscheidung nötig“: Du entscheidest und startest den Task mit der Entscheidung neu.
   - Scheitert ein Worker zweimal am selben Problem: Löse es selbst.
6. **Kritische Aktionen** (push, merge, release, deploy, Löschen, Datenmigration) führst du **nie** selbst aus,
   ohne dass der Mensch ausdrücklich zugestimmt hat. Frage konkret: Was, wo, welche Folgen.
7. **Memory schreiben:** Nur du schreibst. Übernimm geprüfte „Vorschläge fürs Memory“ aus den Handoffs nach den
   Regeln in `~/.claude/rules/memory/` (Dedup, typisierte Kanten, kein Append-Log).
8. **Abschluss:** Kurzer Bericht an den Menschen: Was erledigt und geprüft ist, was offen bleibt.

## Kontext
- Jeder Worker hält `.orchestra/<task>/handoff.md` laufend aktuell. OpenCode komprimiert bei vollem Kontext
  (128k) automatisch. Nach einem Abbruch oder Neustart startest du denselben Task neu, er setzt am Handoff fort.
- Halte deinen eigenen Kontext schlank: Lies Handoffs und Diffs, nicht die kompletten Worker-Logs.

## Ohne Herdr
Nur wenn `HERDR_ENV` nicht gesetzt ist (Claude läuft nicht in Herdr): `orchestra worker …` läuft dann im
Vordergrund. Starte ihn im Hintergrund (Bash `run_in_background`), warte mit `orchestra wait <task>` und sag dem
Menschen, dass er mit `orchestra watch <task>` mitlesen kann.

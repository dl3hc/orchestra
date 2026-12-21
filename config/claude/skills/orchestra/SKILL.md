---
name: orchestra
description: Master-Orchestrierung. Claude plant, entscheidet und reviewt, lokale OpenCode-Worker (qwen4) führen aus. Nutzen, wenn ein Auftrag in Teilaufgaben zerlegt und an lokale Worker (coder, worker, researcher) delegiert werden soll, oder wenn der Nutzer "/orchestra" bzw. "delegiere" sagt.
---

# Orchestra: Claude als Master

Du (Claude, Frontier-Modell) bist der **Master**. Du planst, triffst alle Architektur- und
Designentscheidungen und gibst jedes Ergebnis frei. Lokale Worker (OpenCode mit qwen4_64k über Ollama)
erledigen die Ausführung: Code, Recherche, einfachere Aufgaben.

## Aufgabenteilung (verbindlich)
| Wer | Was |
|---|---|
| **Du (Master)** | Planung, Zerlegung, Architektur- und Designentscheidungen, schweres Reasoning, Review und Freigabe jedes Worker-Ergebnisses, Memory schreiben, Rückfragen an den Menschen |
| `coder` | klar spezifizierte Code-Tasks inkl. Tests |
| `researcher` | Web-/Doku-Recherche mit Quellen (schreibt `.orchestra/<task>/result.md`) |
| `worker` | einfache Aufgaben: Analyse, Doku, Skripte, Auswertungen |

**Im Zweifel an den Worker:** Der lokale Server nützt nichts, wenn er leerläuft, dein Kontext ist knapp. Webrecherche und
Webseiten gehen immer an `researcher`, auch bei einer einzelnen Frage, das Auswerten von Logs, langen Dokumenten und fremdem
Code an `worker`. Selbst erledigst du nur, was du ohne Recherche beantworten kannst, und Kleines, das in ein bis zwei
Aufrufen mit zusammen höchstens etwa 100 Zeilen Ausgabe sicher fertig ist. Reicht das nicht, vergib, was noch offen ist.

Was ein Worker an Bewertung oder Entscheidung liefert, ist nur ein **Vorschlag**, bis du ihn geprüft und freigegeben hast.

## Ablauf
1. **Recall:** Suche im Memory (`search_memories`, `find_memories_by_name`) nach Projekt, Entscheidungen und Präferenzen.
   Willst du vom ausdrücklich gewünschten Umfang abweichen, frage mit Empfehlung, **bevor** du etwas änderst. Den
   technischen Weg darfst du vereinfachen, wenn alle Anforderungen erfüllt bleiben.
2. **Plan:** Zerlege den Auftrag in Tasks mit eindeutigen Namen (`t1-api-client`, …). Lege vorher fest, was Architektur
   ist (Schnittstellen, Datenmodell, Struktur). Jeder Task-Auftrag muss für sich allein verständlich sein: Ziel,
   relevante Dateien, Vorgaben, Abnahmekriterien (welche Tests oder welcher Nachweis).
3. **Ausführen:** pro Task
   ```bash
   orchestra run <coder|worker|researcher> <task> "<auftrag>" --check "<befehl>"   # oder @datei.md für lange Aufträge
   ```
   Das startet den Worker, wartet, führt die Abnahme aus, lässt Fehler bis zu zweimal vom Worker nachbessern und liefert
   einen Kurzbericht. `--check` ist ein Befehl, der ohne dich zeigt, ob das Ergebnis stimmt (Tests, Linter, Prüfskript).
   Starte **jeden Task als eigenen Hintergrundbefehl** (Bash `run_in_background`), dann bekommst du nach jedem eine
   Meldung, ohne Polling. Weitere warten von selbst auf einen freien Platz. Baut ein Task auf einem anderen auf, gib
   `--after <task>` an. Entsteht ein Bericht, nenne die Datei mit `--output <datei>`. Abbrechen: `orchestra cancel <task>`.
   Wie viel du selbst erledigst, während Worker laufen, sagt `orchestra mode`: rufe es zu Beginn einmal auf.
   Rufe `orchestra` genau so auf, ohne
   Umgebungs-Tricks. Scheint etwas zu fehlen, führe `orchestra doctor` aus und melde dem Menschen das Ergebnis.
4. **Ergebnis:** `ORCHESTRA_BLOCKED`: Entscheidung treffen oder den Rest kleiner teilen, nie denselben Auftrag neu starten. `ORCHESTRA_FAILED`: Ursache am Ende von
   `.orchestra/<task>/log.txt` klären, dann neu starten. Wartet ein Worker in Herdr auf eine Eingabe, prüfe mit
   `herdr pane read`, was er braucht. Gib nichts blind frei.
5. **Review (Pflicht):** Lies den Kurzbericht (besonders `Warnungen`) und prüfe den Diff an den entscheidenden Stellen gegen die Vorgaben. Grüne Tests beweisen nur, was sie prüfen.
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
  (64k) automatisch. Nach einem Abbruch oder Neustart startest du denselben Task neu, er setzt am Handoff fort.
- Halte deinen eigenen Kontext schlank: Lies Handoffs und Diffs, nicht die kompletten Worker-Logs.

## Ohne Herdr
Ist `HERDR_ENV` nicht gesetzt, gibt es kein Pane. Sag dem Menschen, dass er mit `orchestra watch <task>` mitlesen kann.

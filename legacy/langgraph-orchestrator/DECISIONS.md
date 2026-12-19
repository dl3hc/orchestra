# Architektur- und Technologieentscheidungen

Stand: 2026-12-19. Versionen geprüft über PyPI und GitHub-Releases am selben Tag.

## 1. Komponentenbewertung

| Komponente | Version / Lizenz | Bewertung | Entscheidung |
|---|---|---|---|
| **LangGraph** | 1.3.5 (18.12.2026), MIT | Ausgereifter Graph-Orchestrator mit Checkpointing (SQLite/Postgres), `interrupt()` für Human-in-the-Loop und `Send` für dynamisches Fan-out. Läuft vollständig lokal, ohne LangSmith. | **Orchestrator (Kern)** |
| langgraph-checkpoint-sqlite | 3.2.0, MIT | Persistenter Zustand pro Job (Thread); Wiederaufnahme nach Absturz | **eingesetzt** (Postgres 3.3.0 als Option für Mehrprozessbetrieb) |
| **LiteLLM** | 1.114.2, MIT | Eine OpenAI-kompatible Schnittstelle für Ollama und Anthropic, mit Fallbacks, Retries und `num_ctx` pro Modell. | **Model-Router** |
| **Ollama** | 0.40.24 | Bereits vorhanden: qwen4 (56B, Tools + Thinking, Kontext 1M nativ, geladen mit 32k), qwen3-coder 30B, qwen3.8. | **lokales Serving** (unverändert) |
| **OpenCode** | 2.6.4 (18.12.2026), MIT | Starke Coding-Harness mit Headless-Server (`/api/session…`), MCP, Permissions und Subagents. Die v2-API ist neu (breaking gegenüber v1). | **optionaler Coding-Sub-Agent**, Adapter *experimentell* |
| **Herdr** | 0.9.5, Apache-2.0 | Terminal-Runtime/Multiplexer für Coding-Agents; hält Prozesse über SSH-Abbrüche am Leben und erkennt den Agent-Status. Die Socket-API ist nicht verifiziert (Doku-Seite nicht abrufbar). | **Operator-Runtime** (Jobs und OpenCode in Herdr-Panes), keine Code-Kopplung |
| **PR-Agent** | 0.51.0, MIT (jetzt Community-Org The-PR-Agent) | Etabliertes, unabhängiges PR-Review; Modelle über LiteLLM (also auch lokal/Anthropic). | **GitHub-Review** (Workflow-Vorlage) |
| CrewAI | 1.15.54, MIT | Rollenbasierte Crews, eher deklarativ. Weniger feingranulare Kontrolle über Checkpoints, Interrupts und Session-Rotation; `requires_python <3.14`. | **nicht gewählt**. LangGraph deckt die Anforderungen besser ab. |
| **Omega** (future-agi/omega) | ~v1.5, Apache-2.0 | TypeScript-Framework für Long-Running Agents (Durable Runs, Approvals, MCP, Neo4j-Store). **Am 17.12.2026 angekündigt**; Teile sind laut Autoren „experimental“; keine verifizierten Releases. | **nicht integriert**. Neubewertung in ca. 3 Monaten (Reife, Releases, Python-Interop). |
| omega-memory (omega-memory/omega-memory) | 1.5.20, Apache-2.0 | SQLite-Memory-MCP; Multi-Agent-Funktionen nur in der kostenpflichtigen Pro-Version. Überschneidet sich mit dem vorhandenen Neo4j-Memory. | **abgelehnt** (zweites Memory = Inkonsistenz) |
| mcp-neo4j-memory | 0.4.5 (live) | Bestehendes Memory. Der Fork dl3hc (Locking/Traversal) ist gepusht, aber nicht deployt. | **unverändert genutzt** |

Eigenentwicklung beschränkt sich auf: Master-Graph (Knoten-Logik), Session-Rotation mit Handoff, Memory-Gateway, Freigabe-Policy, OpenCode-Adapter und CLI (~1.300 Zeilen Python).

## 2. Architektur

```
 Mensch ──orch run/approve/status──► Master (LangGraph, SQLite-Checkpoints)
                                      │ recall ─► plan ─► dispatch ─Send─► run_session (n parallel)
                                      │                     ▲   │            │ LLM-Worker (Tools)
                                      │                     │   │            │ oder OpenCode-Session
                                      │   approval(interrupt)◄──┤            ▼
                                      │   review (Frontier) ◄───┘     Handoff bei Kontextgrenze
                                      │   memory_writeback (einziger Schreiber) ─► Neo4j-Memory
                                      ▼
                     LiteLLM :4000 ──► Ollama :11434 (qwen4, qwen3-coder) │ Anthropic (Review/Eskalation)
```

- **Planung**: Der Planer (qwen4) zerlegt den Auftrag in 1–8 Tasks mit Abhängigkeiten. Tasks ohne gegenseitige Abhängigkeit laufen parallel (`Send`).
- **Sub-Agenten** werden pro Task dynamisch erzeugt: Rolle (`worker`/`coder`/`escalation`) und Art (`llm`/`opencode`) legt der Planer fest. Ist OpenCode nicht erreichbar, übernimmt automatisch der LLM-Worker.
- **Überwachung**: Jede Session ist ein eigener Superstep und wird gecheckpointet. Fehlgeschlagene Sessions werden wiederholt. Nach `escalate_after_failures` Fehlschlägen übernimmt das Frontier-Modell (`escalation`); danach wird der Task als `failed` markiert, abhängige Tasks kaskadieren.
- **Review/Kontrolle**: Ein Frontier-Reviewer prüft alle Ergebnisse gegen den Auftrag. Bei `revise` gehen die betroffenen Tasks mit Feedback zurück, höchstens `max_rounds` Mal, danach folgt ein **Abschluss-Review** ohne erneute Öffnung. Das tatsächlich prüfende Modell steht im Report (`reviewed_by`), weil LiteLLM-Fallbacks sonst unsichtbar wären.

## 3. Memory: direkter Lesezugriff, zentraler Schreibzugriff

**Entscheidung:** Jeder Agent liest direkt (`memory_search`, `memory_find`; OpenCode über das MCP). **Geschrieben wird nur über den Master** (`MemoryGateway`). Sub-Agenten schlagen Wissen als `memory_notes` vor.

Begründung:
1. Der live laufende Server ist das unveränderte `mcp-neo4j-memory 0.4.5`: **ohne Locking und ohne Versions-CAS**. Parallele Schreiber würden sich gegenseitig überschreiben (bekannter Upstream-Bug: `create_entities` überschreibt Observations).
2. Die Schreibregeln aus `.claude/rules/` (Dedup per exaktem Namen, typisierte Kanten, kein `RELATED_TO`, keine Self-Loops, keine leeren Ziele) werden an **einer** Stelle durchgesetzt, statt sie jedem lokalen Modell per Prompt beizubringen.
3. Lesen ist konfliktfrei und muss schnell sein; ein Umweg über den Master würde Sub-Agenten blockieren.
4. Die Konsolidierung läuft weiterhin offline. Das Gateway ändert nichts an bestehenden Daten oder Strukturen.

Upgrade-Pfad: Nach Deployment des Forks dl3hc (Locks + `_version`-CAS) können Sub-Agenten direkt schreiben (Lock pro Entity). Dazu reicht es, im `MemoryGateway` `acquire_lock`/`release_lock` zu ergänzen und es den Workern zu übergeben.

## 4. Kontext- und Session-Management

- `context.session_budget` (Standard 24k Tokens, **unter** `num_ctx` = 32k von qwen4 in LiteLLM) begrenzt jede Sub-Agent-Session.
- Gemessen wird nach jedem Schritt: `usage_metadata` des Modells, ersatzweise eine Zeichenschätzung (der größere Wert zählt).
- Ab `handoff_ratio` (75 %) und frühestens nach `min_steps_per_session` Schritten (Fortschrittsgarantie) sichert der Agent einen **strukturierten Handoff** (`summary, findings, intermediate_results, open_items, next_steps, files_touched, memory_notes`). Das geschieht über native strukturierte Ausgabe (`json_schema`), ersatzweise über JSON-Extraktion, notfalls über einen heuristischen Fallback. Handoffs, die nur die Vorlage wiedergeben, werden verworfen.
- Der Task läuft danach in einer **neuen Session** (frische Nachrichtenliste) mit Task, Handoff, Review-Feedback und Ergebnissen freigegebener Aktionen weiter, bis `finish_task` aufgerufen wird oder `max_sessions_per_task` erreicht ist.
- Persistenz: Handoffs liegen im Checkpoint **und** als Datei (`state/jobs/<job>/tasks/<task>/handoff-NNN.json`). Nach Absturz oder Neustart setzt `orch resume <job>` bzw. `orch-resume.service` (`orch resume-all`) am letzten Checkpoint fort.
- OpenCode: Auto-Compaction ist bewusst **aus** (verlustbehaftet). Der Adapter misst `/context` und erzwingt denselben Handoff.

## 5. Human-in-the-Loop

- **Kritische Shell-Befehle** (Regex-Liste `policy.critical_patterns`: `git push`, `reset --hard`, `rm -rf`, `sudo`, `systemctl`, `docker rm`, `curl|sh`, `publish`, Cypher-DELETE …) werden nicht ausgeführt, sondern als `PendingAction` eingereiht.
- **Kritische Tasks** (vom Planer als `critical` markiert) starten erst nach Freigabe.
- Der Master sammelt die Freigaben und hält per `interrupt()` an. Ausführung erfolgt erst nach `orch approve <job> --approve ID | --reject ID | --all`; die Ergebnisse gehen in die nächste Session des Tasks.
- OpenCode: zusätzlich `deny` für Push, Merge, `rm -rf`, `sudo` und alle Memory-Schreibwerkzeuge (`deploy/opencode/opencode.json`).

## 6. GitHub-Review

`deploy/github/workflows/pr-agent.yml` und `.pr_agent.toml` ins Ziel-Repo kopieren. Der Ablauf:
1. Der Agent arbeitet auf einem Branch.
2. Push bzw. PR-Erstellung erfordert eine menschliche Freigabe.
3. PR-Agent reviewt unabhängig, mit anderem Modell und anderem Prompt.
4. Merge bleibt immer beim Menschen (`gh pr merge` ist kritisch).

## 7. Validierung (2026-12-19)

| Test | Ergebnis |
|---|---|
| Unit/E2E mit geskripteten Modellen (`uv run pytest`) | 11/11 grün: Plan → parallel → Handoff bei Kontextgrenze → neue Session; Freigabe/Ablehnung; Absturz + Wiederaufnahme aus SQLite; Review-Runden + Abschluss-Review + Eskalation; Memory-Gateway-Regeln; Freigabe-Muster |
| Live gegen Ollama (qwen4/qwen3-coder direkt) | Job `smoke4` **completed**: 3 Tasks, 2 Review-Runden, Eskalation, vom Agenten erzeugte Tests 31/31 grün (unabhängig nachgeprüft) |
| Live über LiteLLM-Proxy | Tool-Calling, `json_schema`-Ausgabe und Fallback `frontier-review → local-reviewer` (ohne Anthropic-Key) funktionieren |
| Live HITL | Job `smoke5`: Push-Task als kritisch erkannt, Job hält per `interrupt()` an und wartet auf `orch approve` |
| Memory-Lesen live (Port 8000) | funktioniert (Recall in Planer- und Worker-Prompts) |

Gefundene und behobene Fehler aus den Live-Tests:
- Das Modell gab beim Handoff das Schema statt der Werte zurück.
- Ein Startprompt über dem Budget führte zu Endlos-Handoffs.
- OpenCode wurde gewählt, obwohl kein Server lief.
- Nach der letzten Überarbeitung fehlte das Abschluss-Review.

## 8. Verbleibende Einschränkungen / offene Punkte

1. **Server-Deployment steht aus**: Alles lief bisher auf einem Client gegen Ollama und Memory im Netz. → `deploy/install.sh`.
2. **OpenCode-Adapter ungetestet**: Die v2-Endpunkte stammen aus der Doku; Body-Schemata und `opencode serve`-Flags müssen gegen 2.6.4 verifiziert werden.
3. **Herdr** ist nur Laufzeit-Hülle; die Socket-API ist nicht verifiziert, daher keine Steuerung aus dem Graph.
4. **Frontier-Review** braucht `ANTHROPIC_API_KEY`; ohne Key prüft qwen4 (im Report sichtbar).
5. **Sandboxing**: Shell-Befehle laufen als Benutzer im Workspace; Schutz bieten nur Pfadgrenzen der Datei-Tools und die Freigabe-Regex. Eine echte Isolation (Container/bubblewrap) wäre der nächste Härtungsschritt.
6. Die **Parallelität** ist durch eine GPU begrenzt: parallele Sessions teilen sich Ollama (sinnvoll: `OLLAMA_NUM_PARALLEL` ≥ 2).
7. Lokale Reviewer (qwen4) sind sehr streng bzw. erfinden Anforderungen. Ein Frontier-Review ist daher klar vorzuziehen.

# agent-orchestrator

Lokal-first Agent-Orchestrierung: Ein Master-Agent (LangGraph) plant Aufträge, erzeugt dynamisch
Sub-Agenten, delegiert, überwacht und koordiniert bis zum Abschluss. Er arbeitet mit lokalen
Modellen (Ollama über LiteLLM) und nutzt Frontier-Modelle für Review und Eskalation.
Persistentes Wissen liegt im bestehenden Neo4j-Memory. Kritische Aktionen erfordern eine
menschliche Freigabe.

Entscheidungen, Bewertung der Frameworks und Einschränkungen: **[docs/DECISIONS.md](docs/DECISIONS.md)**

## Schnellstart

```bash
git clone <repo> ~/agent-orchestrator && cd ~/agent-orchestrator
./deploy/install.sh                      # optional: WITH_OPENCODE=1 WITH_HERDR=1
$EDITOR ~/.config/agent-orchestrator/env # ANTHROPIC_API_KEY eintragen
systemctl --user restart litellm
```

Benutzung (Umgebung laden: `set -a; . ~/.config/agent-orchestrator/env; set +a`):

```bash
uv run orch run "Auftrag …" --repo ~/repos/projekt   # startet einen Job
uv run orch list                                    # alle Jobs
uv run orch status <job>                            # Tasks, Sessions, Verlauf
uv run orch approve <job> --approve ID --reject ID  # kritische Aktionen freigeben (oder --all / --reject-all)
uv run orch resume <job>                            # nach Absturz/Neustart fortsetzen
```

Lange Jobs laufen am besten in einer Herdr-Session (`herdr`, mit `ctrl+b q` abkoppeln). Dann überleben
sie SSH-Abbrüche, und `orch-resume.service` setzt nach einem Neustart fort.

Ergebnisse: `state/jobs/<job>/REPORT.md`, Handoffs: `state/jobs/<job>/tasks/<task>/handoff-NNN.json`.

## Aufbau

| Datei | Zweck |
|---|---|
| `orchestrator/graph.py` | Master-Graph: recall → plan → dispatch/run_session → approval → review → memory_writeback → finalize |
| `orchestrator/worker.py` | LLM-Sub-Agent mit Kontextbudget, Handoff und Session-Rotation |
| `orchestrator/opencode.py` | OpenCode-v2-Adapter (experimentell) |
| `orchestrator/tools.py` | Workspace-Tools, Shell mit Freigabe-Policy, Memory-Lesezugriff |
| `orchestrator/memory.py` | MCP-Client + `MemoryGateway` (einziger Schreibpfad, Regeln aus `.claude/rules/`) |
| `config/orchestrator.yaml` | Rollen→Modelle, Kontextgrenzen, Review, Policy (Override: `ORCH_SEKTION__SCHLÜSSEL`) |
| `config/litellm.yaml` | Model-Router: Ollama (`num_ctx`), Anthropic, Fallbacks |
| `deploy/` | install.sh, systemd-Units, OpenCode-Konfiguration, PR-Agent-Workflow |

## Tests

```bash
uv run pytest -q      # ohne Netzwerk (geskriptete Modelle)
```

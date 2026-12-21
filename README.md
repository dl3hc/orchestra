# Orchestra: Claude als Master, lokale Worker mit Ollama

**Eine Oberfläche:** `orchestra` öffnet eine Herdr-Session (Terminal-UI). Darin läuft Claude Code als Master.
Claude plant, entscheidet, reviewt und startet für die Ausführung lokale Worker (OpenCode mit qwen4) in
eigenen Panes. Alles ist sichtbar, jederzeit übernehmbar und übersteht SSH-Abbrüche.

```
┌──────────── Herdr (Session "orchestra") ─────────────────────────────────────┐
│ Pane: Claude Code = MASTER (Frontier)  │ Pane: coder  t1-…  (OpenCode, qwen4)  │
│  plant · entscheidet · reviewt         │ Pane: researcher t2-…  (Web-Recherche)│
│  Memory schreiben · Freigaben          │ Pane: worker t3-…                     │
└──────────────────────────────────────────────────────────────────────────────┘
        │ liest/schreibt                         │ liest
        ▼                                        ▼
   Neo4j-Memory (:8000)  ◄───────────────────────┘        Ollama (:11434) qwen4_64k
```

| Rolle | Wer | Aufgaben |
|---|---|---|
| **Master** | Claude (Frontier) | Planung, Architektur und Design, schweres Reasoning, **Review und Freigabe jedes Worker-Ergebnisses**, Memory schreiben |
| `coder` | OpenCode + qwen4_64k | klar spezifizierte Code-Tasks inkl. Tests |
| `researcher` | OpenCode + qwen4_64k | Online-Recherche mit Quellenangaben |
| `worker` | OpenCode + qwen4_64k | einfachere Aufgaben (Analyse, Doku, Skripte) |

## Installieren (Linux/macOS; Windows: in WSL)
```bash
curl -fsSL https://raw.githubusercontent.com/dl3hc/orchestra/main/install.sh | bash   # klont nach ~/.local/share/orchestra
# Ollama/Memory auf einem anderen Rechner? Nur die Adressen angeben:
curl -fsSL https://raw.githubusercontent.com/dl3hc/orchestra/main/install.sh | bash -s -- \
  --ollama http://localhost:11434 --memory http://localhost:8000/mcp/ --searxng http://localhost:8888
# oder klassisch: git clone https://github.com/dl3hc/orchestra ~/orchestra && ~/orchestra/install.sh
```
Der Installer ist idempotent, du kannst ihn also jederzeit erneut ausführen. Er
- installiert, falls nötig, Claude Code, OpenCode und Herdr,
- legt in Ollama `qwen4_64k` an,
- richtet SearXNG lokal ein: per Docker, ohne nutzbares Docker als systemd-Benutzerdienst (ohne root),
- verlinkt die Konfiguration; bestehende Dateien sichert er vorher als `*.bak-<datum>`,
- und prüft am Ende alles mit `orchestra doctor`.

**Maschinenspezifisch sind nur die drei Adressen** (Ollama, Memory, SearXNG), die du `install.sh` mitgibst.
Der Installer trägt sie fest in `~/.config/opencode/opencode.jsonc` ein (eine Kopie der Vorlage
`config/opencode/opencode.jsonc`) und merkt sie sich in `~/.config/orchestra/orchestra.env`.
Alles andere ist auf allen Rechnern identisch und liegt im Repo. Nach Änderungen an der Vorlage: `install.sh` erneut ausführen.

**Windows:** Wie du WSL2 einrichtest, steht im nächsten Abschnitt.

### Windows mit WSL2
Nativ unter Windows (PowerShell) läuft orchestra nicht: Es braucht Bash und Unix-Dateisperren.
Unter WSL2 läuft es wie unter Linux (getestet).

**WSL einrichten:** PowerShell als Administrator öffnen, dann:
```powershell
wsl --install -d Ubuntu       # danach Windows neu starten
# Ubuntu nicht auf C: ablegen? Stattdessen (braucht ein aktuelles WSL, vorher `wsl --update`):
wsl --install -d Ubuntu --location D:\WSL\Ubuntu
# schon installiert? Verschieben:
wsl --shutdown
wsl --manage Ubuntu --move D:\WSL\Ubuntu
```
Ubuntu starten: Startmenü „Ubuntu“ oder `wsl -d Ubuntu` in PowerShell / Windows Terminal. Beim ersten
Start legst du den Linux-Benutzer und das Passwort an. `wsl -d Ubuntu --cd ~` startet im Linux-Home.

**Voraussetzungen in Ubuntu:** `git`, `curl`, `python3` und Node.js >= 22 (die Version aus den
Ubuntu-Paketen ist oft zu alt). Docker ist nicht nötig: Ohne Docker läuft
die Websuche als systemd-Benutzerdienst (systemd ist in aktuellem Ubuntu unter WSL2 an).

**Installieren:** wie unter Linux. Ollama und Memory auf einem anderen Rechner? Nur die Adressen angeben:
```bash
curl -fsSL https://raw.githubusercontent.com/dl3hc/orchestra/main/install.sh | bash -s -- \
  --ollama http://<server>:11434 --memory http://<server>:8000/mcp/ --searxng local
# ohne Websuche: --searxng none
```
Danach `orchestra doctor`. Claude Code braucht in WSL eine eigene Anmeldung.

Unter Windows installierte Programme (`/mnt/c/…`, z. B. OpenCode per npm) zählen in WSL nicht: Sie lesen die
Windows-Konfiguration und kennen die Worker-Rollen nicht (`Agent not found: "worker"`). Der Installer
ignoriert sie und installiert die Linux-Versionen.

**Dienste auf einem anderen Rechner:** Lauscht das Memory dort nur auf 127.0.0.1, hole es per SSH-Tunnel
aus WSL heran und halte ihn offen (eigenes Fenster): `ssh -N -L 8000:127.0.0.1:8000 <benutzer>@<server>`.
Und gib install.sh dafür `--memory http://127.0.0.1:8000/mcp/` mit. WSL hat ein eigenes `~/.ssh`: Der
Schlüssel muss dort liegen. Ein Tunnel, der unter Windows läuft, ist in WSL standardmäßig nicht über 127.0.0.1 erreichbar.

**Dateien:** Windows-Laufwerke liegen in WSL unter `/mnt/c` und `/mnt/d`; WSL-Dateien siehst du im Explorer
unter `\\wsl$\Ubuntu\home\<name>`. Projekte besser im Linux-Home ablegen: `/mnt/c` ist deutlich langsamer, und
CRLF-Zeilenenden und Dateirechte machen dort eher Ärger.

## Benutzen
```bash
cd ~/projekte/mein-projekt     # im Projekt, an dem gearbeitet werden soll
orchestra                      # Herdr öffnen (bzw. wieder verbinden)
orchestra master               # im ersten Pane: Claude als Master (oder ctrl+b alt+c für ein neues Pane)
```
Dann schreibst du Claude einfach den Auftrag, `/orchestra` musst du nicht tippen (in einem normalen `claude` geht
`/orchestra <Auftrag>` weiterhin). Claude zerlegt den Auftrag, startet Worker in eigenen Panes und prüft deren Ergebnisse.
Bei kritischen Schritten (push, merge, deploy, löschen) fragt es dich.

| Start | Was geladen wird | Startkontext |
|---|---|---|
| `orchestra master` | eigener Prompt `config/claude/master.md`, Bash/Read/Edit/Write, Memory, Einstellungen und `CLAUDE.md` des Projekts | rund 18.000 Token |
| `orchestra master --full` | zusätzlich alles aus deinem Claude Code: Nutzereinstellungen, Memory-Regeln im Volltext, Skills, Subagents, Websuche, alle Konnektoren | rund 46.000 Token und mehr |

Der Startkontext zählt bei **jedem** Aufruf neu, deshalb ist schlank der Standard. Am meisten sparst du mit einer
Sitzung pro Auftrag (danach `/clear`).

Probleme? `orchestra doctor` zeigt, was fehlt oder nicht erreichbar ist. Am Ende macht es einen echten Kurzaufruf an
OpenCode mit frischem Start (`--standalone`) und meldet so auch Startfehler wie „Unsupported package“. Das dauert meist
wenige Sekunden, höchstens 120 (änderbar mit `ORCHESTRA_DOCTOR_TIMEOUT`).

Nützlich in Herdr: `ctrl+b alt+s` zeigt den Status aller Tasks, `ctrl+b alt+o` öffnet OpenCode direkt,
`ctrl+b x` schließt ein Pane.

**Beenden oder nur abkoppeln:**
| Was | Wie |
|---|---|
| Abkoppeln, alles läuft weiter (auch laufende Worker) | `ctrl+b q`, Terminal schließen geht auch |
| Wieder verbinden | `orchestra` |
| Komplett beenden (alle Panes, Claude, Worker) | `orchestra stop` |
| Websuche (SearXNG) anhalten | Docker: `docker compose -f ~/.config/orchestra/searxng/compose.yml down`; Benutzerdienst: `systemctl --user disable --now orchestra-searxng` |

Angefangene Worker-Tasks gehen beim Beenden nicht verloren: Ihr Stand steht in `.orchestra/<task>/handoff.md`,
ein Neustart desselben Tasks setzt dort fort.

Worker auch von Hand starten (das macht Claude sonst automatisch):
```bash
orchestra run coder t1-login "Implementiere …" --check "pytest -q"   # starten, warten, prüfen, Kurzbericht
orchestra worker coder t1-login "Implementiere …"                    # nur starten
orchestra wait t1-login
orchestra watch t1-login     # Ausgabe live mitlesen
orchestra status
```

`orchestra run` führt nach dem Worker den Befehl aus `--check` aus. Schlägt er fehl, bekommt der Worker die Ausgabe und
bessert nach (höchstens `--retries`, Standard 2), ohne dass Claude etwas lesen muss. Der Kurzbericht (höchstens
6.000 Zeichen) nennt Ergebnis, Warnungen (gelöschte Dateien, entfernte oder übersprungene Tests), geänderte Dateien und
Handoff. Exit-Codes: 0 fertig, 1 abgestürzt, 2 blockiert, 3 Abnahme gescheitert, 4 Zeit abgelaufen.

Einstellbar in `~/.config/orchestra/orchestra.env`:
| Variable | Standard | Wirkung |
|---|---|---|
| `ORCHESTRA_MAX_WORKERS` | 1 | so viele Worker laufen auf dieser Maschine gleichzeitig, weitere warten |
| `ORCHESTRA_MAX_COMPACTIONS` | 5 | nach mehr Komprimierungen hält der Worker mit `ORCHESTRA_BLOCKED` an: Der Auftrag ist zu groß |

## Memory (Neo4j über MCP)
Das Memory gilt **global für alle Projekte**, kein Projektordner braucht eigene Regeln oder Docs dafür:

| Wer | Zugriff | Regeln kommen aus |
|---|---|---|
| Master (Claude) | lesen und schreiben | `config/claude/master.md` (Kurzfassung); mit `--full` und in normalem Claude Code `~/.claude/rules/memory/*.md` |
| Worker (OpenCode) | nur lesen (Schreibwerkzeuge sind gesperrt) | `~/.config/opencode/AGENTS.md`; Wissen schlagen sie im Handoff vor |

`install.sh` richtet das ein: Es trägt den MCP-Server `neo4j-memory` für Claude ein, kopiert die Regeln nach
`~/.claude/rules/memory/` und hängt Hooks in `~/.claude/settings.json` an: vor Glob/Grep im Memory suchen, und
`tools/memory_hook.py` erinnert ans Zurückschreiben. Steht nach einer Antwort ungesicherte Arbeit an, hängt die Erinnerung
an deiner nächsten Nachricht und kostet keinen eigenen Aufruf; nur nach viel Arbeit fragt der Hook sofort nach. Endet die
Sitzung vorher, legt er die letzten Antworten in `~/.local/state/orchestra/memory/` ab und meldet sie beim nächsten
Start. Andere Einstellungen und Hooks
bleiben erhalten; eine Sicherung liegt daneben als `settings.json.bak-<datum>`.
Regeln ändern: `config/claude/rules/memory/` **und** die Kurzfassung in `config/claude/master.md` bearbeiten, dann `install.sh` erneut ausführen.

Ein Projekt braucht nur dann eine eigene `CLAUDE.md`, wenn es **projektspezifische** Konventionen hat
(Build, Codestil); die Memory-Regeln gehören dort nicht hinein.

## Konfiguration: welche Datei wofür
| Was ändern? | Datei |
|---|---|
| Modell einer Rolle, Rollenbeschreibung | `config/opencode/agents/<rolle>.md` (Zeile `model:`) |
| Neue Rolle | neue Datei `config/opencode/agents/<name>.md` |
| Worker-Prompts: Regeln für alle (Handoff, Grenzen) | `config/opencode/AGENTS.md` |
| Adressen dieser Maschine, Worker-Grenzen | `~/.config/orchestra/orchestra.env` |
| Verbotene Befehle, Modell-Kontextlimit, MCP-Werkzeuge | `config/opencode/opencode.jsonc` (Vorlage, danach `install.sh`) |
| Master-Prompt: Ablauf, Review-Pflicht, Freigaben | `config/claude/master.md` (Standard), `config/claude/skills/orchestra/SKILL.md` (`--full` und `/orchestra`) |
| Memory-Regeln / Memory-Hooks | `config/claude/rules/memory/` / `config/claude/memory-hooks.json` |
| Tastenkürzel, Benachrichtigungen | `config/herdr/config.toml` |
| GitHub-PR-Review (PR-Agent mit Claude) | `config/github/` → ins Ziel-Repo kopieren |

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
Neu messen: `tools/bench_ctx.py` (Tempo) und `tools/bench_suite.py` (ganze Aufträge).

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

## Websuche (SearXNG)
SearXNG ist eine **Metasuchmaschine**. Es durchsucht nicht selbst das Web, sondern fragt Google, Bing,
DuckDuckGo, Brave, Wikipedia, GitHub, StackOverflow und weitere gleichzeitig ab und führt die Treffer zusammen.
Die Ergebnisqualität entspricht deshalb im Kern diesen Suchmaschinen, oft mit breiterer Abdeckung. Trackingfrei,
ohne API-Key, ohne Kosten.
Einschränkung: Die Quellen (vor allem Google) drosseln oder blockieren gelegentlich automatisierte Abfragen. Dann
fallen einzelne Quellen zeitweise aus, und SearXNG liefert die Treffer der übrigen. Bei einem einzelnen Nutzer
mit moderatem Volumen ist das selten ein Problem. Für sehr viele Abfragen wäre ein bezahlter Such-API-Dienst stabiler.

## Grenzen / offen
- **Praktisch geprüft** (Linux-Notebook, Ollama): OpenCode 2.6.4 mit qwen4_128k, Worker in eigenen Herdr-Panes
  (v0.9.5), `orchestra worker/wait`, Memory (nur lesen), Handoff-Datei und Websuche über SearXNG (`mcp-searxng`).
- **SearXNG:** DuckDuckGo antwortete im Test zeitweise mit einem CAPTCHA, die Suche lieferte trotzdem Treffer.
- **Eine GPU:** Parallele Worker teilen sich Ollama und bringen kaum Tempo, siehe „Parallele Worker“.
- **Isolation:** Worker laufen ohne Container. Destruktives sperrt die Deny-Liste in `opencode.jsonc`.

Der frühere Python/LangGraph-Prototyp liegt mit Begründung und Tests in `legacy/langgraph-orchestrator/`.

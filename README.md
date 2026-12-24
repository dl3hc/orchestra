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

## Schnellstart
```bash
curl -fsSL https://raw.githubusercontent.com/dl3hc/orchestra/main/install.sh | bash   # installieren; prüft am Ende mit orchestra doctor
orchestra init            # Einstellungen mit wenigen Fragen anlegen (~/.config/orchestra/config.toml)
orchestra config check    # Konfiguration prüfen
orchestra config apply    # in die OpenCode-Konfiguration übernehmen
orchestra                 # im Projekt: Herdr-Session öffnen
```

## Installieren (Linux; Windows: in WSL2)
Unterstützt sind Linux und Windows mit WSL2. **macOS ist nicht getestet:** `orchestra cancel` braucht /proc,
das gibt es dort nicht. Wir versprechen macOS deshalb nicht.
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

Jeder Auftrag läuft als eigener Hintergrundbefehl mit eigenem Ordner `.orchestra/<task>/` (Log, pid, Lauf-Status).
Manuell starten, das macht Claude sonst automatisch:
```bash
orchestra run coder t1-login "Implementiere …" --check "pytest -q"   # starten, warten, prüfen, Kurzbericht
orchestra worker coder t1-login "Implementiere …"                    # nur starten
orchestra wait t1-login
orchestra watch t1-login     # Ausgabe live mitlesen
orchestra status             # je Task ein Satz: wartet, läuft oder Ergebnis
orchestra cancel t1-login    # Worker und Aufsicht beenden, auch wartende; kein Neustart
orchestra stats              # Läufe und Kennzahlen aus dem Laufprotokoll; --task <name> filtert einen Task
```

`orchestra run` führt nach dem Worker den Befehl aus `--check` aus. Schlägt er fehl, bekommt der Worker die Ausgabe und
bessert nach (höchstens `--retries`, Standard 2), ohne dass Claude etwas lesen muss. `--output <datei>` legt fest, wohin
der Worker sein Ergebnis schreibt; fehlt sie am Ende, bessert er nach wie bei `--check`. `--after <task>[,<task>]` startet erst,
wenn alle genannten Vorgänger-Tasks desselben Projekts DONE sind, sonst nicht (Exit 6). Der Kurzbericht (höchstens
6.000 Zeichen) nennt Ergebnis, Warnungen (gelöschte Dateien, entfernte oder übersprungene Tests), geänderte Dateien und
Handoff. Exit-Codes von `run`: 0 fertig (DONE), 1 abgestürzt (FAILED), 2 blockiert (BLOCKED), 3 Abnahme gescheitert,
4 Zeit abgelaufen (Timeout), 5 abgebrochen (cancel), 6 übersprungen (--after: Vorgänger nicht DONE).

Einstellungen ansehen: `orchestra config show` zeigt jeden Wert mit seiner Quelle, `orchestra config check` meldet
Fehler. Woher die Werte kommen, steht im Abschnitt „Konfiguration“.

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
| Adressen dieser Maschine, Betriebsart, Worker-Grenzen | `~/.config/orchestra/orchestra.env` (legt install.sh an) und `~/.config/orchestra/config.toml` (legt `orchestra init` an) |
| Verbotene Befehle, Modell-Kontextlimit, MCP-Werkzeuge | `config/opencode/opencode.jsonc` (Vorlage, danach `install.sh`) |
| Master-Prompt: Ablauf, Review-Pflicht, Freigaben | `config/claude/master.md` (Standard), `config/claude/skills/orchestra/SKILL.md` (`--full` und `/orchestra`) |
| Memory-Regeln / Memory-Hooks | `config/claude/rules/memory/` / `config/claude/memory-hooks.json` |
| Tastenkürzel, Benachrichtigungen | `config/herdr/config.toml` |
| GitHub-PR-Review (PR-Agent mit Claude) | `config/github/` → ins Ziel-Repo kopieren |

### config.toml: Beispiel
`orchestra init` legt `~/.config/orchestra/config.toml` an (höchstens fünf Fragen, je eine mit Vorschlag;
Enter übernimmt den Vorschlag). Ohne Terminal werden keine Fragen gestellt; `--yes` übernimmt alle Vorschläge.
Profile setzen nur den Kontext: `--profil klein` (32768, nicht gemessen), `mittel` (65536, gemessen, Grafikkarte
mit 24 GB), `groß` (131072, nicht gemessen). Die Datei braucht Python 3.11 (tomllib); ohne sie läuft alles Weitere.

```toml
[master]
mode = "ausgewogen"            # sparsam | ausgewogen | schnell

[workers]
max_parallel = 1               # so viele Worker laufen gleichzeitig
model = "ollama/qwen4_64k:latest"
context = 65536
max_compactions = 3            # Komprimierungsgrenze, siehe unten
timeout_minutes = 60

[services]
ollama = "http://127.0.0.1:11434"
memory = "http://127.0.0.1:8000/mcp/"   # auch "none"
search = "http://127.0.0.1:8888"         # auch "none"
```

### Reihenfolge der Quellen
Das Spätere gewinnt:
1. Standardwerte (in `tools/konfig.py`)
2. `~/.config/orchestra/orchestra.env` — maschinenspezifische Adressen, legt install.sh an. Gilt weiter;
   wird nur als Text gelesen (KEY=WERT), nie ausgeführt und nie geändert.
3. `~/.config/orchestra/config.toml` — Nutzer-Konfiguration, legt `orchestra init` an.
4. `<projekt>/.orchestra/config.toml` — Projektdatei. Darf nur `master.mode`, `workers.max_compactions` und
   `workers.timeout_minutes` setzen; alles andere wird ignoriert und gemeldet. Grund: Ein fremdes Repository
   soll weder Adressen noch Modelle umleiten können.
5. Umgebungsvariablen: `ORCHESTRA_MAX_WORKERS`, `ORCHESTRA_MAX_COMPACTIONS`, `ORCHESTRA_OLLAMA_URL`,
   `ORCHESTRA_MEMORY_URL`, `SEARXNG_URL`.

Nach einer Modelländerung (oder einer Änderung, die OpenCode betrifft) `orchestra config apply` ausführen:
es erzeugt `~/.config/opencode/opencode.jsonc` aus der Vorlage und der aktuellen Konfiguration.

### Betriebsarten und Komprimierungsgrenze
`orchestra mode [sparsam|ausgewogen|schnell]` zeigt oder ändert die Betriebsart für das aktuelle Projekt.
Standard ist **ausgewogen**:
| Betriebsart | Was der Master tut |
|---|---|
| sparsam | schont das Kontingent: erledigt nur Kleines selbst, wartet sonst auf die Worker |
| ausgewogen | nutzt Wartezeiten für Unabhängiges (Abnehmen, nächste Aufträge einreihen), mit Token-Budget je Auftrag |
| schnell | übernimmt, was andere Schritte aufhält, und verbraucht mehr Kontingent |

Das Budget (`master.budget_tokens`, Standard 30.000 neue Token je Auftrag in der Betriebsart ausgewogen) ist ein
Startwert; der Mehrverbrauch ist noch nicht gemessen. Der Kurzbericht von `orchestra run` nennt den Verbrauch.

Komprimierungsgrenze: `workers.max_compactions`, Standard 3. Hält ein Worker länger als die Grenze an, gilt der
Auftrag als zu groß und er stoppt mit BLOCKED — außer das Ergebnis wächst von einer Komprimierung zur nächsten;
auch dann nie über 5.

## Kontextlänge (gemessen)
Gemessen am Ollama-Server (GPU ~24 GB): qwen4 mit 64k Kontext liegt ganz im VRAM und schreibt schneller als mit
128k (rund 108 tok/s); kleinere Kontexte werden durch Komprimierungen langsamer und ungenauer. Alle Tabellen:
[docs/messwerte.md](docs/messwerte.md).

## Parallele Worker (gemessen)
Gemessen: Ollama arbeitet gleichzeitige Anfragen hier nacheinander ab; zwei Worker zusammen waren pro Token etwa
10 % langsamer als einer allein. Deshalb ist ein Worker zur Zeit der Standard. Alle Tabellen:
[docs/messwerte.md](docs/messwerte.md).

## Websuche (SearXNG)
SearXNG ist eine **Metasuchmaschine**. Es durchsucht nicht selbst das Web, sondern fragt Google, Bing,
DuckDuckGo, Brave, Wikipedia, GitHub, StackOverflow und weitere gleichzeitig ab und führt die Treffer zusammen.
Die Ergebnisqualität entspricht deshalb im Kern diesen Suchmaschinen, oft mit breiterer Abdeckung. Trackingfrei,
ohne API-Key, ohne Kosten.
Einschränkung: Die Quellen (vor allem Google) drosseln oder blockieren gelegentlich automatisierte Abfragen. Dann
fallen einzelne Quellen zeitweise aus, und SearXNG liefert die Treffer der übrigen. Bei einem einzelnen Nutzer
mit moderatem Volumen ist das selten ein Problem. Für sehr viele Abfragen wäre ein bezahlter Such-API-Dienst stabiler.

## Selbstverbesserung
`orchestra improve [--session ID] [--nur-messen]` gleicht eine Session mit den Zielen aus `self-improvement.md` ab:
Erstens ohne Modellaufruf messen, dann den Worker bitten zu bewerten. Es schreibt den Abgleich nach
`<state>/verbesserung/<session>/abgleich.md` und startet nur bei gescheiterten Läufen oder verfehlten Zielen einen
Worker (`orchestra run worker selbstauswertung`), der Belege sammelt. Es ändert nie selbst Code oder Prompts.
`/self-improvement` in Claude Code macht dasselbe: Der Master startet `orchestra improve` im Hintergrund, prüft
jeden Vorschlag an seinem Beleg und legt dir höchstens drei Änderungen vor. **Jede Änderung braucht deine Freigabe.**

Sind in einer Session mindestens zwei Tasks gescheitert, fordert der Kurzbericht den Master auf, die Auswertung nach
dem letzten Task einmal zu starten.

Was automatisch passiert: Jeder Worker-Versuch wird im Laufprotokoll festgehalten (Start, Ende, Ergebnis; Datei
`~/.local/state/orchestra/laeufe.jsonl`, liegt nur auf dieser Maschine). `orchestra stats` rechnet die Kennzahlen
daraus zusammen. Einträge älter als 90 Tage werden beim Start eines Laufs entfernt. `orchestra stats --task <name>`
zeigt nur die Läufe eines Tasks: Name exakt (kein Teiltreffer), kombinierbar mit `--session` und `--json`;
gleichnamige Tasks aus mehreren Projekten erscheinen gemeinsam. Mit `--task` sind die Master-Token je Auftrag nicht
messbar — die Token der Session lassen sich keinem einzelnen Task zuordnen.

### Benchmark: Änderungen messen
Ob eine Änderung an Orchestra, Modell oder Einstellungen etwas bringt, zeigt ein fester Satz von Aufgaben:

```bash
python3 tools/bench_suite.py run ~/bench --round vorher       # jede Aufgabe 3-mal, über orchestra run
python3 tools/bench_suite.py run ~/bench --round nachher      # nach der Änderung
python3 tools/bench_suite.py vergleich ~/bench/vorher ~/bench/nachher   # oder mit --json
```

- **Auswahl:** `--wiederholungen N`, `--only name,name`, `--gruppe offen|zurueckgehalten|alle`, `--timeout S`. Zurückgehaltene
  Aufgaben sind zum Bestätigen da: Stimme nichts auf sie ab.
- **Unterbrechen:** Strg-C beendet auch den laufenden Worker. Derselbe Aufruf setzt die Runde fort. Mit anderem
  Orchestra-Stand oder anderen Einstellungen braucht es eine neue `--round`.
- **Gleichzeitige Arbeit:** Während einer Wiederholung hält der Benchmark alle Worker-Plätze. Normale Worker warten so lange und
  kommen zwischen zwei Wiederholungen dran. Der Benchmark schreibt in ein eigenes Laufprotokoll, `orchestra stats` bleibt unverfälscht.
- **Ergebnisordner:** muss außerhalb jedes Git-Repos liegen, sonst sähe der Worker fremde Dateien.
- **Nicht Messbares** steht als `null` da, nie als 0.
- **Bisheriger Weg:** `--weg worker` (nach `setup`) startet wie früher `orchestra worker` ohne Abnahme und Nachbessern.

Aufgaben liegen in `benchmark/aufgaben/<name>/`, private in einem eigenen Ordner, den `--aufgaben ORDNER` zusätzlich lädt:

| Datei | Inhalt |
|---|---|
| `auftrag.md` | Text für den Worker |
| `ausgangsstand/` | Dateien, mit denen jede Wiederholung frisch beginnt |
| `aufgabe.json` | `name`, `rolle`, `pruefbefehl` (sichtbar, als `--check`; oder `null`), `zeitlimit_s`, `gruppe`; optional `ausgabe` (`--output`), `erwarteter_status` (`DONE`/`BLOCKED`), `braucht_netz` |
| `pruefung/pruefe.py` | verdeckte Endprüfung, bekommt den Worker-Ordner als Argument: Exit 0 bestanden, 1 nicht bestanden, sonst Prüfung defekt |
| `loesung/` | Musterlösung, nur für die Tests der Aufgabe |

Endprüfung und Lösung kopiert der Benchmark nie in den Worker-Ordner. Er ist aber keine Sandbox: Ein Worker, der gezielt die
Festplatte durchsucht, könnte sie finden.

## Grenzen / offen
- **Praktisch geprüft** (Linux-Notebook, Ollama): OpenCode 2.6.4 mit qwen4_128k, Worker in eigenen Herdr-Panes
  (v0.9.5), `orchestra worker/wait`, Memory (nur lesen), Handoff-Datei und Websuche über SearXNG (`mcp-searxng`).
- **SearXNG:** DuckDuckGo antwortete im Test zeitweise mit einem CAPTCHA, die Suche lieferte trotzdem Treffer.
- **Eine GPU:** Parallele Worker teilen sich Ollama und bringen kaum Tempo, siehe „Parallele Worker“.
- **Isolation:** Worker laufen ohne Container. Destruktives sperrt die Deny-Liste in `opencode.jsonc`.

Der frühere Python/LangGraph-Prototyp liegt mit Begründung und Tests in `legacy/langgraph-orchestrator/`.

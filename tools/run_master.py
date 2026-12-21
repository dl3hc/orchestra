#!/usr/bin/env python3
"""Startet Claude Code als schlanken Master: eigener System-Prompt (config/claude/master.md), nur die nötigen
Werkzeuge, nur das Memory als MCP-Server. Spart rund 40 % Startkontext, den sonst jeder Aufruf neu liest.

Aufruf: run_master.py [claude-args]   (macht `orchestra master`; `orchestra master --full` geht daran vorbei)
Nicht geladen werden ~/.claude/settings.json, ~/.claude/rules, Skills und Plugins; Einstellungen und CLAUDE.md des Projekts schon.
"""
import json
import os
import platform
import sys
import time
from pathlib import Path

import konfig
import modus

REPO = Path(os.path.realpath(__file__)).parent.parent
TOOLS = "Bash,Read,Edit,Write"
# Ganzer Graph als Text und Sperren (Fork, nur für mehrere Schreiber nötig): kosten Kontext, der Master braucht sie nicht
NO_TOOLS = ",".join(f"mcp__neo4j-memory__{t}" for t in ("read_graph", "acquire_lock", "release_lock", "lock_status"))


def build(extra, home=None, cwd=None):
    home = Path(home or Path.home())
    prompt = (REPO / "config/claude/master.md").read_text(encoding="utf-8")
    for key, value in (("{{CWD}}", str(cwd or os.getcwd())), ("{{DATE}}", time.strftime("%Y-%m-%d")),
                       ("{{OS}}", platform.system())):
        prompt = prompt.replace(key, value)
    k = konfig.lade(str(cwd or os.getcwd()))
    prompt = prompt.replace("{{MODUS}}", modus.regeln(k))
    memory = k.werte["services.memory"]
    if memory == "none":
        a, b = prompt.index("# Memory ("), prompt.index("# Grenzen")
        prompt = prompt[:a] + "# Memory\nAbgeschaltet: Schritte zu Recall und Memory entfallen.\n\n" + prompt[b:]
    hook = {"type": "command", "command": f"python3 '{REPO}/tools/memory_hook.py'", "timeout": 10}
    hooks = {e: [{"hooks": [hook]}] for e in ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd")} if memory != "none" else {}
    herdr = home / ".claude/hooks/herdr-agent-state.sh"   # Statusanzeige in Herdr, kommt sonst aus den Nutzereinstellungen
    if herdr.is_file():
        hooks.setdefault("SessionStart", []).append({"hooks": [{"type": "command", "command": f"bash '{herdr}' session", "timeout": 10}]})
    mcp = {"mcpServers": {"neo4j-memory": {"type": "http", "url": memory}} if memory != "none" else {}}
    # ~/.claude/rules lädt Claude Code sonst trotzdem, weil Projekte unter $HOME liegen; master.md enthält die Kurzfassung
    settings = {"hooks": hooks, "claudeMdExcludes": [f"{home}/.claude/rules/**", f"{home}/.claude/CLAUDE.md"]}
    modell = konfig.gueltig(k, "master.model")
    extra = ([] if modell == "default" else ["--model", modell]) + list(extra)
    return ["claude", "--system-prompt", prompt, "--setting-sources", "project,local",
            "--settings", json.dumps(settings), "--tools", TOOLS, "--disallowedTools", NO_TOOLS,
            "--strict-mcp-config", "--mcp-config", json.dumps(mcp), *extra]


if __name__ == "__main__":
    k = konfig.lade(os.getcwd())
    fehler = [m["text"] for m in k.fehler if m["schluessel"] is None]
    if konfig.gueltig(k, "master.backend") != "claude-code":
        fehler.append(f"master.backend = {k.werte['master.backend']!r} gibt es noch nicht, nur \"claude-code\"")
    if fehler:
        sys.exit("orchestra: " + "\n".join(fehler))
    os.environ["BASH_MAX_OUTPUT_LENGTH"] = str(konfig.gueltig(k, "master.max_output"))   # große Ausgaben kosten Kontingent
    args = build(sys.argv[1:])
    os.environ["PATH"] = f"{REPO / 'bin'}:{os.environ.get('PATH', '')}"   # der Master nutzt dasselbe orchestra, das ihn startet
    os.execvp(args[0], args)

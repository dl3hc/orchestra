#!/usr/bin/env python3
"""Starts Claude Code as a lean master: own system prompt (config/claude/master.md), only the needed
tools, only memory as MCP server. Saves about 40 % of start context that every call would otherwise read fresh.

Usage: run_master.py [claude-args]   (implements `orchestra master`; `orchestra master --full` bypasses it)
~/.claude/settings.json, ~/.claude/rules, skills and plugins are not loaded; project settings and CLAUDE.md are.
"""
import json
import os
import platform
import sys
import time
from pathlib import Path

import orch_config
import master_mode
import memory_service
import models

REPO = Path(os.path.realpath(__file__)).parent.parent
TOOLS = "Bash,Read,Edit,Write"
# Whole graph as text and locks (fork, only needed for multiple writers): costs context the master does not need
NO_TOOLS = ",".join(f"mcp__{memory_service.CLAUDE_NAME}__{t}" for t in ("read_graph", "acquire_lock", "release_lock", "lock_status"))


def build(extra, home=None, cwd=None):
    home = Path(home or Path.home())
    prompt = (REPO / "config/claude/master.md").read_text(encoding="utf-8")
    for key, value in (("{{CWD}}", str(cwd or os.getcwd())), ("{{DATE}}", time.strftime("%Y-%m-%d")),
                       ("{{OS}}", platform.system())):
        prompt = prompt.replace(key, value)
    k = orch_config.load_config(str(cwd or os.getcwd()))
    prompt = prompt.replace("{{MODUS}}", master_mode.mode_rules(k))
    try:
        context = models.for_profile(k, "write").context
    except models.ModelError:
        context = k.values["workers.context"]      # reported by `orchestra config check`
    prompt = prompt.replace("{{CONTEXT}}", f"{context // 1024}k")
    memory = k.values["services.memory"]
    if memory == "none":
        a, b = prompt.index("# Memory ("), prompt.index("# Boundaries")
        prompt = prompt[:a] + "# Memory\nSwitched off: skip the steps for recall and memory.\n\n" + prompt[b:]
    hook = {"type": "command", "command": f"python3 '{REPO}/tools/memory_hook.py'", "timeout": 10}
    hooks = {e: [{"hooks": [hook]}] for e in ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd")} if memory != "none" else {}
    herdr = home / ".claude/hooks/herdr-agent-state.sh"   # status display in Herdr, otherwise comes from user settings
    if herdr.is_file():
        hooks.setdefault("SessionStart", []).append({"hooks": [{"type": "command", "command": f"bash '{herdr}' session", "timeout": 10}]})
    mcp = {"mcpServers": {memory_service.CLAUDE_NAME: memory_service.claude_entry(k)} if memory != "none" else {}}
    # ~/.claude/rules would still be loaded by Claude Code because projects live under $HOME; master.md contains the short version
    settings = {"hooks": hooks, "claudeMdExcludes": [f"{home}/.claude/rules/**", f"{home}/.claude/CLAUDE.md"]}
    model = orch_config.validate(k, "master.model")
    extra = ([] if model == "default" else ["--model", model]) + list(extra)
    return ["claude", "--system-prompt", prompt, "--setting-sources", "project,local",
            "--settings", json.dumps(settings), "--tools", TOOLS, "--disallowedTools", NO_TOOLS,
            "--strict-mcp-config", "--mcp-config", json.dumps(mcp), *extra]


if __name__ == "__main__":
    k = orch_config.load_config(os.getcwd())
    errors = [m["text"] for m in k.errors if m["key"] is None]
    if orch_config.validate(k, "master.backend") != "claude-code":
        errors.append(f"master.backend = {k.values['master.backend']!r} does not exist yet, only \"claude-code\"")
    if errors:
        sys.exit("orchestra: " + "\n".join(errors))
    os.environ["BASH_MAX_OUTPUT_LENGTH"] = str(orch_config.validate(k, "master.max_output"))   # large output costs quota
    args = build(sys.argv[1:])
    os.environ["PATH"] = f"{REPO / 'bin'}:{os.environ.get('PATH', '')}"   # the master uses the same orchestra that started it
    os.execvp(args[0], args)

#!/usr/bin/env python3
"""The long-term memory: the only place that knows its server name, address, sign-in and tools.

From here come the MCP entry for OpenCode, the MCP configuration of the master and the hooks. The write locks of the workers are in config/opencode/opencode.jsonc.
services.memory = "none" switches it off everywhere. services.memory_key_file names a file (mode 0600) with a bearer token.

Command line (orchestra memory …): test | set <url|none>
Internal: headers (JSON for Claude Code, so the token never appears in a command line),
hook (PreToolUse hook of Claude Code: memory hits for a file search)
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request

OPENCODE_NAME = "memory"
CLAUDE_NAME = "neo4j-memory"
READ_TOOLS = ("search_memories", "find_memories_by_name")           # must exist


def enabled(config):
    return config.values["services.memory"] != "none"


def _key_file(config):
    return os.path.expanduser(config.values.get("services.memory_key_file") or "")


def headers(config):
    path = _key_file(config)
    if not path:
        return {}
    with open(path, encoding="utf-8") as fh:
        return {"Authorization": f"Bearer {fh.read().strip()}"}


def opencode_entry(config):
    entry = {"type": "remote", "url": config.values["services.memory"], "oauth": False}
    if _key_file(config):
        entry["headers"] = {"Authorization": "Bearer {file:%s}" % _key_file(config)}
    return entry


def claude_entry(config):
    entry = {"type": "http", "url": config.values["services.memory"]}
    if _key_file(config):
        entry["headersHelper"] = f"python3 '{os.path.realpath(__file__)}' headers"
    return entry


class Client:
    """Minimal MCP client (streamable HTTP): enough to list tools and to read."""

    def __init__(self, config, time_limit=5.0):
        self.url, self.time_limit = config.values["services.memory"], time_limit
        self.headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **headers(config)}
        self.number = 0

    def call(self, method, params=None, notify=False):
        self.number += 1
        body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            body["id"] = self.number
        request = urllib.request.Request(self.url, data=json.dumps(body).encode(), headers=self.headers)
        with urllib.request.urlopen(request, timeout=self.time_limit) as answer:
            session = answer.headers.get("Mcp-Session-Id")
            if session:
                self.headers["Mcp-Session-Id"] = session
            text = answer.read().decode("utf-8", "replace")
        if notify:
            return None
        lines = [z[5:].strip() for z in text.splitlines() if z.startswith("data:")] or [text]
        for line in lines:
            data = json.loads(line)
            if data.get("id") == self.number:
                if "error" in data:
                    raise ValueError(data["error"].get("message", "error without a message"))
                return data["result"]
        raise ValueError("no answer to the request")

    def start(self):
        self.call("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                 "clientInfo": {"name": "orchestra", "version": "1"}})
        self.call("notifications/initialized", notify=True)
        return self

    def search(self, words):
        result = self.call("tools/call", {"name": "search_memories", "arguments": {"query": words}})
        if result.get("isError"):
            raise ValueError("search failed")
        return json.loads(result["content"][0]["text"]).get("entities", [])


def reachable(config, time_limit=3.0):
    """None when the memory answers (or is off), otherwise the reason."""
    if not enabled(config):
        return None
    try:
        Client(config, time_limit).start()
    except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        return str(exc)
    return None


def test(config):
    """Reachable, signed in, tools there, search works. Writes nothing."""
    if not enabled(config):
        print("Memory is off (services.memory = none)")
        return 0
    step = "connection"
    try:
        client = Client(config).start()
        print(f"✓ connected: {client.url}")
        step = "tools"
        tools = {t["name"] for t in client.call("tools/list")["tools"]}
        missing = [t for t in READ_TOOLS if t not in tools]
        if missing:
            print(f"✗ tools missing: {', '.join(missing)}", file=sys.stderr)
            return 1
        print(f"✓ {len(tools)} tools")
        step = "search"
        print(f"✓ search works ({len(client.search('orchestra'))} hits for a test word)")
        return 0
    except urllib.error.HTTPError as exc:
        reason = "sign-in refused (services.memory_key_file)" if exc.code in (401, 403) else str(exc)
        print(f"✗ {step}: {reason}", file=sys.stderr)
    except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        print(f"✗ {step}: {exc}", file=sys.stderr)
    return 1


def hook(config, text):
    """Answer for the PreToolUse hook: memory hits for the pattern of a Glob or Grep call. Never blocks the search."""
    try:
        pattern = (json.loads(text).get("tool_input") or {}).get("pattern") or ""
    except (ValueError, AttributeError):
        pattern = ""
    words = " ".join([w for w in re.split(r"[^A-Za-z0-9_]+", pattern) if len(w) > 1][:8])
    if not enabled(config):
        return None
    if not words:
        note = "No searchable pattern extracted - proceeding with file search."
    else:
        try:
            hits = Client(config).start().search(words)[:5]
            lines = [f"- {e['name']} ({e.get('type')})" + (f" - {e['observations'][0][:150]}" if e.get("observations") else "")
                     for e in hits]
            note = f"Memory hits for '{words}':\n" + "\n".join(lines) if hits \
                else f"No memory hits for '{words}' - proceeding with file search."
        except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError):
            note = "Memory search failed - proceeding with file search."
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}}


def set_address(address):
    import models
    import orch_config
    if address != "none" and not address.startswith(("http://", "https://")):
        print(f"ERROR: {address!r} is neither an http(s) address nor none", file=sys.stderr)
        return 1
    try:
        models.update_user_config("services", "memory", address)
    except (models.ModelError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    now = orch_config.load_config()
    if now.values["services.memory"] != address:
        print(f"ERROR: {now.origin['services.memory']} still sets {now.values['services.memory']!r}", file=sys.stderr)
        return 1
    status = orch_config.main(["apply"])
    print(f"Memory: {address}. A running master keeps its connection until it is restarted.")
    return status


def main(argv):
    import orch_config
    if len(argv) == 3 and argv[1] == "set":
        return set_address(argv[2])
    config = orch_config.load_config()
    if argv[1:] == ["test"]:
        return test(config)
    if argv[1:] == ["headers"]:
        print(json.dumps(headers(config)))
        return 0
    if argv[1:] == ["hook"]:
        answer = hook(config, sys.stdin.read())
        if answer:
            print(json.dumps(answer, ensure_ascii=False))
        return 0
    print("usage: orchestra memory [test | set <url|none>]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))

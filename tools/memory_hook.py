#!/usr/bin/env python3
"""Memory hook for Claude Code (marker: # orchestra-memory). Open items are deferred, never discarded.

Stop            : blocks only if much work accumulated since the last write/reminder, no background run is open
                  and no report from `orchestra run` in this brief has reminded yet
UserPromptSubmit: attaches the open reminder to the request that is due anyway (no extra call)
SessionEnd      : stores open items as a file; SessionStart reports them to the next session
"""
import json, os, re, sys, time
from pathlib import Path
STATE = Path(os.environ.get("ORCHESTRA_MEMORY_STATE", Path.home() / ".local/state/orchestra/memory"))
MIN_TOOLS, MIN_CHARS = 5, 15000    # from here on Stop asks immediately (costs one call)
OPEN_TOOLS, OPEN_CHARS = 3, 3000   # from here on work counts as open (reminder in passing / filing at the end)
WRITE = {"add_observations", "create_entities", "create_relations", "delete_observations", "delete_entities", "delete_relations"}
MARK = "MEMORY-CHECK"
NOTE = "Before the final report: MEMORY-CHECK"   # appears at the end of every report from `orchestra run`
ASK = (MARK + ": Work has accumulated since the last memory entry. Is there durable, verified knowledge "
       "(decision, finding, structure, status change) in it? Then write it now. If not: write nothing.")

def text_of(c):
    if isinstance(c, str): return c
    return " ".join(p.get("text", "") for p in c or [] if p.get("type") == "text")

def scan(lines):
    """Work since the last memory write or the last reminder."""
    tools = chars = 0; bg = set(); last = []; names = {}; noted = False
    for l in lines:
        try: d = json.loads(l)
        except ValueError: continue
        if d.get("isSidechain"): continue
        m = d.get("message") or {}; c = m.get("content"); t = d.get("type")
        if t == "assistant":
            for p in c or []:
                if not isinstance(p, dict): continue
                if p.get("type") == "tool_use":
                    n = p["name"].split("__")[-1]; names[p["id"]] = n
                    if n in WRITE: tools = chars = 0; last = []
                    else: tools += 1
                elif p.get("type") == "text" and p["text"].strip(): last.append(p["text"])
        elif t == "user" or t == "attachment":
            msg_text = text_of(c) if t == "user" else json.dumps(d.get("attachment"), ensure_ascii=False)
            if "<task-notification>" in msg_text: bg = {b for b in bg if b not in msg_text}
            elif t == "user" and msg_text.strip(): noted = False   # new message: earlier reminder no longer applies
            if MARK in msg_text or "RULE 3 (write-back)" in msg_text: tools = chars = 0; last = []
            if t == "user" and not isinstance(c, str):
                for p in c or []:
                    if p.get("type") == "tool_result" and names.get(p.get("tool_use_id")) not in WRITE:
                        x = json.dumps(p.get("content"), ensure_ascii=False); chars += len(x)
                        noted = noted or NOTE in x
                        bg |= set(re.findall(r"running in background with ID: (\w+)", x))
    return {"tools": tools, "chars": chars, "bg": len(bg), "last": last, "noted": noted}

def decide_stop(s):
    return not s["bg"] and not s["noted"] and (s["tools"] >= MIN_TOOLS or s["chars"] >= MIN_CHARS)

def is_open(s):
    return s["tools"] >= OPEN_TOOLS or (s["tools"] > 0 and s["chars"] >= OPEN_CHARS)

def main():
    inp = json.load(sys.stdin); ev = inp["hook_event_name"]; out = None
    if ev == "SessionStart":
        f = sorted(STATE.glob("*.md")) if STATE.is_dir() else []
        if f: out = {"hookSpecificOutput": {"hookEventName": ev, "additionalContext":
            "Open from earlier sessions, not yet checked for memory: " + ", ".join(map(str, f[-5:])) +
            ". Read it when convenient, record what is durable, delete the file."}}
    else:
        p = Path(inp.get("transcript_path", ""))
        s = scan(p.open()) if p.is_file() else {"tools": 0, "chars": 0, "bg": 0, "last": [], "noted": False}
        if ev == "Stop" and not inp.get("stop_hook_active") and decide_stop(s): out = {"decision": "block", "reason": ASK}
        elif ev == "UserPromptSubmit" and is_open(s):
            out = {"hookSpecificOutput": {"hookEventName": ev, "additionalContext": ASK + " No separate step needed, do it in passing."}}
        elif ev == "SessionEnd" and is_open(s) and s["last"]:
            STATE.mkdir(parents=True, exist_ok=True)
            (STATE / f"{time.strftime('%Y%m%d-%H%M')}-{inp['session_id'][:8]}.md").write_text(
                f"# Session {inp['session_id']} in {inp.get('cwd')}\nRun log: {p}\n\n" + "\n\n---\n\n".join(s["last"][-3:])[:6000] + "\n")
    if out: print(json.dumps(out, ensure_ascii=False))

if __name__ == "__main__": main()

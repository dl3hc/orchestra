#!/usr/bin/env python3
"""Memory-Hook für Claude Code (Marke: # orchestra-memory). Offenes wird aufgeschoben, nie verworfen.

Stop            : blockiert nur, wenn seit letztem Schreiben/Erinnern viel Arbeit anfiel, kein Hintergrundlauf offen ist
                  und kein Bericht von `orchestra run` in diesem Auftrag schon erinnert hat
UserPromptSubmit: hängt die offene Erinnerung an die ohnehin fällige Anfrage (kein Zusatzaufruf)
SessionEnd      : legt Offenes als Datei ab; SessionStart meldet es der nächsten Sitzung
"""
import json, os, re, sys, time
from pathlib import Path
STATE = Path(os.environ.get("ORCHESTRA_MEMORY_STATE", Path.home() / ".local/state/orchestra/memory"))
MIN_TOOLS, MIN_CHARS = 5, 15000    # ab hier fragt Stop sofort nach (kostet einen Aufruf)
OPEN_TOOLS, OPEN_CHARS = 3, 3000   # ab hier gilt Arbeit als offen (Erinnerung nebenbei bzw. Ablage am Ende)
WRITE = {"add_observations", "create_entities", "create_relations", "delete_observations", "delete_entities", "delete_relations"}
MARK = "MEMORY-CHECK"
NOTE = "Before the final report: MEMORY-CHECK"   # steht am Ende jedes Berichts von `orchestra run`
ASK = (MARK + ": Seit dem letzten Memory-Eintrag ist Arbeit angefallen. Gibt es daraus dauerhaftes, geprüftes Wissen "
       "(Entscheidung, Befund, Struktur, Statuswechsel)? Dann jetzt schreiben. Wenn nicht: nichts schreiben.")

def text_of(c):
    if isinstance(c, str): return c
    return " ".join(p.get("text", "") for p in c or [] if p.get("type") == "text")

def scan(lines):
    """Arbeit seit dem letzten Memory-Schreiben bzw. der letzten Erinnerung."""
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
            elif t == "user" and msg_text.strip(): noted = False   # neue Nachricht: frühere Erinnerung gilt nicht mehr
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
            ". Bei Gelegenheit lesen, Dauerhaftes eintragen, Datei löschen."}}
    else:
        p = Path(inp.get("transcript_path", ""))
        s = scan(p.open()) if p.is_file() else {"tools": 0, "chars": 0, "bg": 0, "last": [], "noted": False}
        if ev == "Stop" and not inp.get("stop_hook_active") and decide_stop(s): out = {"decision": "block", "reason": ASK}
        elif ev == "UserPromptSubmit" and is_open(s):
            out = {"hookSpecificOutput": {"hookEventName": ev, "additionalContext": ASK + " Kein eigener Schritt nötig, erledige es nebenbei."}}
        elif ev == "SessionEnd" and is_open(s) and s["last"]:
            STATE.mkdir(parents=True, exist_ok=True)
            (STATE / f"{time.strftime('%Y%m%d-%H%M')}-{inp['session_id'][:8]}.md").write_text(
                f"# Sitzung {inp['session_id']} in {inp.get('cwd')}\nProtokoll: {p}\n\n" + "\n\n---\n\n".join(s["last"][-3:])[:6000] + "\n")
    if out: print(json.dumps(out, ensure_ascii=False))

if __name__ == "__main__": main()

#!/usr/bin/env python3
"""Fügt die Memory-Hooks aus config/claude/memory-hooks.json in ~/.claude/settings.json ein.

Idempotent: Vorher eingefügte Hooks (Marke "# orchestra-memory") werden ersetzt, alle anderen
Einstellungen und Hooks bleiben unverändert. Aufruf: merge_claude_hooks.py <hooks.json> <settings.json> <memory-url>
"""
import json, os, shutil, sys, time

MARK = "# orchestra-memory"
src, dst, url = sys.argv[1:4]
repo = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
ours = json.loads(open(src, encoding="utf-8").read().replace("__MEMORY_URL__", url).replace("__REPO__", repo))["hooks"]
settings = json.load(open(dst, encoding="utf-8")) if os.path.exists(dst) else {}
if os.path.exists(dst):
    shutil.copy2(dst, f"{dst}.bak-{time.strftime('%Y%m%d%H%M%S')}")

hooks = settings.setdefault("hooks", {})
for event in list(hooks):  # alte eigene Hooks entfernen
    groups = []
    for g in hooks[event]:
        g["hooks"] = [h for h in g.get("hooks", []) if MARK not in h.get("command", "")]
        if g["hooks"]:
            groups.append(g)
    hooks[event] = groups
for event, groups in ours.items():
    hooks.setdefault(event, []).extend(groups)

os.makedirs(os.path.dirname(dst), exist_ok=True)
with open(dst, "w", encoding="utf-8") as f:
    json.dump(settings, f, indent=2, ensure_ascii=False)
    f.write("\n")
print(f"  Memory-Hooks in {dst} eingetragen ({', '.join(ours)})")

#!/usr/bin/env python3
"""Inserts the memory hooks from config/claude/memory-hooks.json into ~/.claude/settings.json.

Idempotent: previously inserted hooks (marker "# orchestra-memory") are replaced, all other
settings and hooks stay unchanged. Usage: merge_claude_hooks.py <hooks.json> <settings.json> <memory-url|none>;
none removes the hooks.
"""
import json, os, shutil, sys, time

MARK = "# orchestra-memory"
src, dst, url = sys.argv[1:4]
repo = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
ours = json.loads(open(src, encoding="utf-8").read().replace("__REPO__", repo))["hooks"] if url != "none" else {}
settings = json.load(open(dst, encoding="utf-8")) if os.path.exists(dst) else {}
if os.path.exists(dst):
    shutil.copy2(dst, f"{dst}.bak-{time.strftime('%Y%m%d%H%M%S')}")

hooks = settings.setdefault("hooks", {})
for event in list(hooks):  # remove old own hooks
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
print(f"  Memory hooks written into {dst} ({', '.join(ours)})" if ours else f"  No memory hooks in {dst}")

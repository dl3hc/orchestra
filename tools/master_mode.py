#!/usr/bin/env python3
"""Master mode: `orchestra mode [sparsam|ausgewogen|schnell]`.

Shows or changes `master.mode` for the current project (.orchestra/config.toml) and prints the rules the master
works by from then on. tools/run_master.py embeds the same rules into the master prompt.
Python standard library only."""
import os
import re
import sys

import orch_config

RULES = {
    "sparsam": """**Mode sparsam:** Your quota comes first. You do only small things yourself that you can reliably finish in one or two calls with at most about 100 lines of output in total (change one place, query a status). If that is not enough, assign what is still open. While a worker runs, you wait for its message.""",
    "ausgewogen": """**Mode ausgewogen:** You do not wait idle. While a worker runs, you do something that does not depend on it and touches none of its files: accept a finished result, write and queue the next brief, clarify an open decision, make a small, clearly scoped change with its check. Extensive reading, research and grunt work stay with the worker. Your budget for this is about {budget} newly read tokens per brief; the short report names the usage. If it is used up or there is nothing useful to do, wait.""",
    "schnell": """**Mode schnell:** Total duration comes first. What blocks other steps, you do yourself, even if it costs more quota. Workers get supporting work at the same time that blocks nobody: tests, documentation, research, cross-checks, reviewing large volumes.""",
}
SHARED = """In every mode: what you take over, no worker gets, and vice versa. You and a running worker never change the same file."""


def mode_rules(k):
    text = RULES[orch_config.validate(k, "master.mode")]
    budget = f"{orch_config.validate(k, 'master.budget_tokens'):,}".replace(",", ".")
    return f"{text.format(budget=budget)} {SHARED}"


def set_mode(name, project):
    """Set master.mode in .orchestra/config.toml; everything else in the file stays."""
    path = os.path.join(project, ".orchestra", "config.toml")
    text = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    line = f'mode = "{name}"'
    m = re.search(r"(?ms)^[ \t]*\[master\][^\n]*\n?(.*?)(?=^[ \t]*\[|\Z)", text)
    if m is None:
        text = text.rstrip("\n") + ("\n\n" if text.strip() else "") + f"[master]\n{line}\n"
    else:
        block, n = re.subn(r"(?m)^[ \t]*mode[ \t]*=.*$", line, m.group(1), count=1)
        header = text[:m.start(1)]
        text = (header if header.endswith("\n") else header + "\n") + (block if n else f"{line}\n{block}") + text[m.end(1):]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(path + ".new", path)


def main(argv):
    project = os.getcwd()
    if len(argv) > 2 or (len(argv) == 2 and argv[1] not in RULES):
        print(f"usage: orchestra mode [{'|'.join(RULES)}]", file=sys.stderr)
        return 2
    previous = orch_config.load_config(project)
    if any(m["key"] is None for m in previous.errors):   # do not overwrite an unreadable file
        for m in previous.errors:
            print(f"ERROR: {m['text']}", file=sys.stderr)
        return 1
    if len(argv) == 2:
        set_mode(argv[1], project)
    print(mode_rules(orch_config.load_config(project)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

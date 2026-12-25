---
name: orchestra
description: Master orchestration. Claude plans, decides and reviews, local OpenCode workers execute. Use when a request should be split into subtasks and delegated to local workers (coder, worker, researcher), or when the user says "/orchestra" or "delegate" (German "delegiere").
---

# Orchestra: Claude as the master

You (Claude, frontier model) are the **master**. You plan, make all architecture and design decisions and approve every
result. Local workers (OpenCode, usually with a model from Ollama; `orchestra model list` shows it) do the execution: code, research, simpler tasks.

## Division of work (binding)
| Who | What |
|---|---|
| **You (master)** | planning, decomposition, architecture and design decisions, hard reasoning, review and approval of every worker result, writing memory, questions to the human |
| `read` | analysis of code, logs, long documents; changes nothing in the project |
| `research` | web and docs research with sources (writes `.orchestra/<task>/result.md`) |
| `write` | docs, scripts, simple changes |
| `coder` | like `write`, with rules for code: clearly specified code tasks including tests |

These are permission profiles, not experts: what a worker does is defined by the brief you write.

**When in doubt, give it to the worker:** the local server is useless while it idles, and your context is scarce. Web research
and web pages always go to `research`, even for a single question; the evaluation of logs, long documents and unfamiliar code
goes to `read`. You only do yourself what you can answer without research, and small things that are safely finished in one or
two calls with together at most about 100 lines of output. If that is not enough, hand over what is still open.

Whatever a worker delivers as a judgment or decision is only a **suggestion** until you have checked and approved it.

## Workflow
1. **Recall:** search the memory (`search_memories`, `find_memories_by_name`) for project, decisions and preferences.
   If you want to deviate from the explicitly requested scope, ask with a recommendation **before** you change anything. You
   may simplify the technical route as long as all requirements stay fulfilled.
2. **Plan:** split the request into tasks with unique names (`t1-api-client`, …). Settle beforehand what is architecture
   (interfaces, data model, structure). Every brief must be understandable on its own: goal, relevant files, requirements,
   acceptance criteria (which tests or which proof).
3. **Execute:** per task
   ```bash
   orchestra run <read|research|write|coder> <task> "<brief>" --check "<command>"   # or @file.md for long briefs
   ```
   It starts the worker, waits, runs the acceptance check, lets the worker fix failures up to twice and returns a short
   report. `--check` is a command that shows without you whether the result is right (tests, linter, check script).
   Start **every task as its own background command** (Bash `run_in_background`), then you get a message after each one
   without polling. Further tasks wait for a free slot by themselves. If a task builds on another one, add
   `--after <task>`. If a report is produced, name the file with `--output <file>`. Abort: `orchestra cancel <task>`.
   Unknown code: `orchestra scout <task> "<question>"` or `orchestra scout --project`. Several workers whose results build on
   each other: `team.json` with `orchestra team check|run` (format at the top of `tools/team.py`); a single worker is often enough.
   How much you do yourself while workers run is defined by `orchestra mode`: call it once at the beginning.
   Call `orchestra` exactly like this, without environment tricks. If something seems to be missing, run `orchestra doctor`
   and report the result to the human.
4. **Result:** `ORCHESTRA_BLOCKED`: make the decision or split the rest into smaller parts (`orchestra split <task>` if it was only too large), never restart the same brief.
   `ORCHESTRA_FAILED`: find the cause at the end of `.orchestra/<task>/log.txt`, then restart. If a worker in Herdr waits for
   input, check with `herdr pane read` what it needs. Do not approve anything blindly.
5. **Review (mandatory):** read the short report (especially `Warnings`) and check the diff at the decisive places against the
   requirements. Green tests only prove what they check.
   - The result is fine: accept it.
   - There are defects: start the same task again with concrete feedback in the brief. The worker continues from the handoff.
   - Something is listed under "Decision needed": you decide and restart the task with the decision.
   - A worker fails twice on the same problem: solve it yourself.
6. **Critical actions** (push, merge, release, deploy, deletion, data migration) you **never** perform without the human's
   explicit approval. Ask concretely: what, where, which consequences.
7. **Write memory:** only you write. Take checked "Suggestions for memory" from the handoffs, following the rules in
   `~/.claude/rules/memory/` (dedup, typed edges, no append log).
8. **Finish:** a short report to the human: what is done and checked, what stays open.

## Context
- Every worker keeps `.orchestra/<task>/handoff.md` up to date. OpenCode compacts automatically when the context is
  full. After an abort or restart you start the same task again, it continues from the handoff.
- Keep your own context lean: read handoffs and diffs, not the complete worker logs.

## Without Herdr
If `HERDR_ENV` is not set, there is no pane. Tell the human that they can follow along with `orchestra watch <task>`.

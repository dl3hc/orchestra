"""Master-Agent als LangGraph-Graph.

    recall -> plan -> dispatch ──(Send je bereitem Task)──> run_session ─┐
                        ^  │                                           │
                        │  ├─ ausstehende Freigaben -> approval (interrupt) -> execute_actions ─┤
                        │  └─ alle Tasks terminal -> review ──revise──────────────────────────┤
                        │                              └─pass─> memory_writeback -> finalize  │
                        └──────────────────────────────────────────────────────────────────────┘

Jede Sub-Agent-Session ist ein eigener Superstep und wird gecheckpointet: ein Absturz verliert
höchstens die laufende Session; `orch resume` setzt am letzten Checkpoint fort.
"""
from __future__ import annotations

import json
import logging
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Send, interrupt

from . import opencode
from .memory import MemoryClient, MemoryGateway
from .models import get_model
from .state import JobState, PendingAction, Task, save_handoff
from .tools import ToolContext
from .worker import _parse_json_obj, run_session as run_llm_session

log = logging.getLogger("orchestrator.graph")

PLANNER_PROMPT = """Du bist der Master-Agent einer Agent-Orchestrierung. Zerlege den Auftrag in Tasks für Sub-Agenten.

Regeln:
- Möglichst wenige, klar abgegrenzte Tasks (1–8). Jeder Task muss allein verständlich sein (Sub-Agenten sehen nur ihren Task).
- deps: IDs von Tasks, deren Ergebnis vorher vorliegen muss. Unabhängige Tasks laufen parallel.
- kind: "llm" (Standard; Recherche, Analyse, Dateien, Shell) oder "opencode" (größere Codeänderungen in einem Repo).
- role: "worker" (allgemein) oder "coder" (Code).
- critical: true, wenn der Task selbst riskant ist (Deployment, Datenmigration, Löschen, Veröffentlichen).
- Letzter Task: Ergebnisse prüfen/validieren (Tests, Konsistenz), falls sinnvoll.

Antworte NUR mit JSON:
{"tasks": [{"id": "t1", "title": "...", "description": "...", "kind": "llm", "role": "worker", "deps": [], "critical": false}]}"""

REVIEW_PROMPT = """Du bist ein unabhängiger Reviewer (Frontier-Modell) einer lokalen Agent-Orchestrierung.
Prüfe, ob die Task-Ergebnisse den Auftrag korrekt, vollständig und überprüft erfüllen. Sei streng, aber konkret.

Antworte NUR mit JSON:
{"verdict": "pass" | "revise", "summary": "...", "tasks": [{"id": "t1", "ok": true, "feedback": "konkret, was fehlt/falsch ist"}]}"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _tasks(state: JobState) -> dict[str, Task]:
    return {k: Task.model_validate(v) for k, v in (state.get("tasks") or {}).items()}


def _actions(state: JobState) -> dict[str, PendingAction]:
    return {k: PendingAction.model_validate(v) for k, v in (state.get("actions") or {}).items()}


def build_graph(cfg: dict[str, Any], checkpointer=None):
    mem_url = cfg["memory"]["mcp_url"]
    memory = MemoryClient(mem_url) if mem_url else None
    ctx_cfg = cfg["context"]
    rev_cfg = cfg["review"]
    patterns = cfg["policy"]["critical_patterns"]
    state_dir = cfg["paths"]["state_dir"]

    # ---------------------------------------------------------------- recall
    def recall(state: JobState) -> dict:
        text = memory.recall_text(state["goal"], limit=cfg["memory"]["recall_limit"]) if memory else ""
        return {"memory_context": text, "status": "planning", "log": [f"{_now()} recall: {len(text)} Zeichen"]}

    # ------------------------------------------------------------------ plan
    def plan(state: JobState) -> dict:
        model = get_model(cfg, "planner")
        resp = model.invoke([SystemMessage(PLANNER_PROMPT), HumanMessage(
            f"# Auftrag\n{state['goal']}\n\n# Workspace\n{state['workspace']}\n\n# Memory\n{state.get('memory_context', '')}")])
        data = _parse_json_obj(str(resp.content)) or {}
        tasks: dict[str, dict] = {}
        actions: dict[str, dict] = {}
        oc_ok = opencode.available(cfg)
        for i, raw in enumerate(data.get("tasks") or [], 1):
            try:
                t = Task.model_validate({**raw, "id": str(raw.get("id") or f"t{i}")})
            except Exception as exc:
                log.warning("ungültiger Task im Plan: %s (%s)", raw, exc)
                continue
            if t.kind == "opencode" and not oc_ok:
                t.kind = "llm"  # OpenCode nicht erreichbar -> verifizierter LLM-Worker
            if t.critical:
                t.status = "blocked"
                a = PendingAction(id=uuid.uuid4().hex[:8], task_id=t.id, kind="start_task",
                                  reason=f"Kritischer Task: {t.title}")
                actions[a.id] = a.model_dump()
            tasks[t.id] = t.model_dump()
        known = set(tasks)
        for t in tasks.values():
            t["deps"] = [d for d in t["deps"] if d in known and d != t["id"]]
        if not tasks:  # Fallback: ein Task = ganzer Auftrag
            tasks["t1"] = Task(id="t1", title="Auftrag bearbeiten", description=state["goal"]).model_dump()
        return {"tasks": tasks, "actions": actions, "status": "running",
                "log": [f"{_now()} plan: {len(tasks)} Tasks"]}

    # -------------------------------------------------------------- dispatch
    def dispatch(state: JobState) -> dict:
        tasks = _tasks(state)
        updates: dict[str, dict] = {}
        changed = True
        while changed:  # fehlgeschlagene Abhängigkeiten kaskadieren
            changed = False
            for t in tasks.values():
                if t.status == "pending" and any(tasks[d].status == "failed" for d in t.deps if d in tasks):
                    t.status, t.error = "failed", "Abhängigkeit fehlgeschlagen"
                    updates[t.id] = t.model_dump()
                    changed = True
        return {"tasks": updates} if updates else {}

    def route(state: JobState):
        tasks = _tasks(state)
        ready = [t for t in tasks.values()
                 if t.status == "pending" and all(tasks[d].status == "done" for d in t.deps if d in tasks)]
        if ready:
            return [Send("run_session", {"task": t.model_dump(), "goal": state["goal"],
                                         "workspace": state["workspace"], "job_id": state["job_id"],
                                         "memory_context": state.get("memory_context", "")}) for t in ready]
        if any(a.status in ("pending", "approved") for a in _actions(state).values()):
            return "approval"
        if all(t.status in ("done", "failed") for t in tasks.values()):
            return "review"
        return "finalize"  # blockiert ohne Ausweg

    # ----------------------------------------------------------- run_session
    def run_session(payload: dict) -> dict:
        task = Task.model_validate(payload["task"])
        task.sessions += 1
        ws = Path(payload["workspace"])
        if task.kind == "opencode":
            out = opencode.run_session(cfg, task, payload["goal"], payload["memory_context"], str(ws))
        else:
            tctx = ToolContext(task_id=task.id, workspace=ws, memory=memory, critical_patterns=patterns,
                               shell_timeout=cfg["policy"].get("shell_timeout", 600))
            out = run_llm_session(get_model(cfg, task.role), task, payload["goal"], payload["memory_context"],
                                  tctx, ctx_cfg["session_budget"], ctx_cfg["handoff_ratio"],
                                  ctx_cfg["max_steps_per_session"], ctx_cfg.get("min_steps_per_session", 4))
        task.memory_notes = task.memory_notes + out.memory_notes
        line = f"{_now()} {task.id} session {task.sessions} [{task.role}]: {out.kind} (peak≈{out.peak_context} tok, {out.steps} steps)"
        if out.kind == "done":
            task.status, task.result, task.error = "done", out.result, None
        elif out.kind == "handoff":
            task.handoff = out.handoff
            save_handoff(state_dir, payload["job_id"], task.id, task.sessions, out.handoff)
            task.status = "blocked" if out.pending else "pending"
        else:
            task.failures += 1
            task.error = out.error
            line += f" — {out.error}"
            if task.failures >= rev_cfg["escalate_after_failures"] and task.role != "escalation":
                task.role = "escalation"
                line += " -> Eskalation an Frontier-Modell"
            elif task.failures > rev_cfg["escalate_after_failures"] + 1:
                task.status = "failed"
        if task.status in ("pending", "blocked") and task.sessions >= ctx_cfg["max_sessions_per_task"]:
            task.status, task.error = "failed", f"max_sessions_per_task ({task.sessions}) erreicht"
        task.action_results = []  # wurden dieser Session im Prompt übergeben
        return {"tasks": {task.id: task.model_dump()},
                "actions": {a.id: a.model_dump() for a in out.pending},
                "log": [line]}

    # ----------------------------------------------------- approval (HITL)
    def approval(state: JobState) -> dict:
        actions = _actions(state)
        pending = [a for a in actions.values() if a.status == "pending"]
        decisions: dict[str, Any] = {}
        if pending:
            decisions = interrupt({"type": "approval", "job_id": state["job_id"],
                                   "actions": [a.model_dump() for a in pending]}) or {}
        updates = {}
        default = decisions.get("*")
        for a in pending:
            d = str(decisions.get(a.id, default) or "reject").lower()
            a.status = "approved" if d in ("approve", "approved", "yes", "y", "true") else "rejected"
            updates[a.id] = a.model_dump()
        return {"actions": updates, "log": [f"{_now()} approval: " + ", ".join(
            f"{a['id']}={a['status']}" for a in updates.values())]}

    def execute_actions(state: JobState) -> dict:
        tasks = _tasks(state)
        act_updates, task_updates, lines = {}, {}, []
        for a in _actions(state).values():
            if a.status not in ("approved", "rejected"):
                continue
            t = tasks.get(a.task_id)
            if a.kind == "start_task":
                if t:
                    t.status = "pending" if a.status == "approved" else "failed"
                    t.error = None if a.status == "approved" else "Start vom Menschen abgelehnt"
                a.result = a.status
            elif a.status == "approved":
                try:
                    p = subprocess.run(a.command, shell=True, cwd=state["workspace"], capture_output=True,
                                       text=True, timeout=cfg["policy"].get("shell_timeout", 600),
                                       encoding="utf-8", errors="replace")
                    a.result = f"exit={p.returncode}\n{p.stdout[-4000:]}\n{p.stderr[-2000:]}".strip()
                except Exception as exc:
                    a.result = f"Fehler: {exc}"
                if t:
                    t.action_results.append(f"[{a.id}] `{a.command}` (freigegeben) -> {a.result}")
            else:
                a.result = "vom Menschen abgelehnt"
                if t:
                    t.action_results.append(f"[{a.id}] `{a.command}` -> ABGELEHNT, nicht ausgeführt")
            if a.kind == "shell" and t and t.status == "blocked":
                t.status = "pending"
            a.status = "executed"
            act_updates[a.id] = a.model_dump()
            if t:
                task_updates[t.id] = t.model_dump()
            lines.append(f"{_now()} action {a.id} ({a.kind}): {a.result[:200] if a.result else ''}")
        return {"actions": act_updates, "tasks": task_updates, "log": lines}

    # ---------------------------------------------------------------- review
    def review(state: JobState) -> Command:
        tasks = _tasks(state)
        done = [t for t in tasks.values() if t.status == "done"]
        rounds = max((t.review_rounds for t in tasks.values()), default=0)
        if not rev_cfg["enabled"] or not done:
            return Command(goto="memory_writeback", update={"review": {"verdict": "skipped"}})
        final_round = rounds >= rev_cfg["max_rounds"]  # Abschluss-Review: bewertet, öffnet nichts mehr
        body = "\n\n".join(f"## {t.id}: {t.title}\nAufgabe: {t.description}\nStatus: {t.status}\n"
                           f"Ergebnis: {t.result or t.error}" for t in tasks.values())
        try:
            resp = get_model(cfg, "reviewer").invoke([SystemMessage(REVIEW_PROMPT), HumanMessage(
                f"# Auftrag\n{state['goal']}\n\n# Task-Ergebnisse\n{body}")])
            data = _parse_json_obj(str(resp.content)) or {"verdict": "pass", "summary": str(resp.content)[:2000]}
            # LiteLLM-Fallbacks sind transparent -> tatsächlich prüfendes Modell festhalten.
            data["reviewed_by"] = (resp.response_metadata or {}).get("model_name", "?")
        except Exception as exc:
            log.warning("Review fehlgeschlagen: %s", exc)
            return Command(goto="memory_writeback", update={
                "review": {"verdict": "unreviewed", "error": str(exc)},
                "log": [f"{_now()} review: FEHLER {exc} — Ergebnis NICHT reviewt"]})
        updates = {}
        if data.get("verdict") == "revise" and final_round:
            data["verdict"] = "revise_unresolved"
        if data.get("verdict") == "revise":
            for item in data.get("tasks", []):
                t = tasks.get(str(item.get("id")))
                if t and t.status == "done" and not item.get("ok", True):
                    t.status, t.review_feedback = "pending", item.get("feedback", "")
                    t.review_rounds += 1
                    t.failures += 1
                    if t.failures >= rev_cfg["escalate_after_failures"]:
                        t.role = "escalation"
                    updates[t.id] = t.model_dump()
        line = f"{_now()} review [{data.get('reviewed_by')}]: {data.get('verdict')} — {len(updates)} Tasks zur Überarbeitung"
        if updates:
            return Command(goto="dispatch", update={"tasks": updates, "review": data, "log": [line]})
        return Command(goto="memory_writeback", update={"review": data, "log": [line]})

    # ------------------------------------------------------ memory_writeback
    def memory_writeback(state: JobState) -> dict:
        if not (memory and cfg["memory"].get("write_enabled", True)):
            return {"log": [f"{_now()} memory: Schreiben deaktiviert"]}
        gw = MemoryGateway(memory)
        lines = []
        for t in _tasks(state).values():
            if t.status != "done":
                continue
            for note in t.memory_notes:
                try:
                    rep = gw.write_note(note.model_dump())
                    lines.append(f"{_now()} memory: {rep}")
                except Exception as exc:
                    lines.append(f"{_now()} memory: Fehler bei {note.entity}: {exc}")
        return {"log": lines or [f"{_now()} memory: keine Notizen"]}

    # -------------------------------------------------------------- finalize
    def finalize(state: JobState) -> dict:
        tasks = _tasks(state)
        ok = all(t.status == "done" for t in tasks.values())
        rv = state.get("review") or {}
        status = "failed" if not ok else (
            "completed" if rv.get("verdict") == "pass" else f"completed_{rv.get('verdict', 'unreviewed')}")
        lines = [f"# Job {state['job_id']} — {status}", "", f"**Auftrag:** {state['goal']}", "",
                 f"**Review** (Modell: {rv.get('reviewed_by', '-')}): {rv.get('verdict', '-')} "
                 f"{rv.get('summary', '') or rv.get('error', '')}", "",
                 "## Tasks"]
        for t in tasks.values():
            lines += [f"### {t.id} {t.title} — {t.status} ({t.sessions} Sessions, Rolle {t.role})",
                      t.result or t.error or "", ""]
        lines += ["## Verlauf", *[f"- {l}" for l in state.get("log", [])]]
        report = "\n".join(lines)
        d = Path(state_dir) / "jobs" / state["job_id"]
        d.mkdir(parents=True, exist_ok=True)
        (d / "REPORT.md").write_text(report, encoding="utf-8")
        return {"status": status, "report": report}

    g = StateGraph(JobState)
    for name, fn in [("recall", recall), ("plan", plan), ("dispatch", dispatch), ("run_session", run_session),
                     ("approval", approval), ("execute_actions", execute_actions),
                     ("memory_writeback", memory_writeback), ("finalize", finalize)]:
        g.add_node(name, fn)
    g.add_node("review", review, destinations=("dispatch", "memory_writeback"))
    g.add_edge(START, "recall")
    g.add_edge("recall", "plan")
    g.add_edge("plan", "dispatch")
    g.add_conditional_edges("dispatch", route, ["run_session", "approval", "review", "finalize"])
    g.add_edge("run_session", "dispatch")
    g.add_edge("approval", "execute_actions")
    g.add_edge("execute_actions", "dispatch")
    g.add_edge("memory_writeback", "finalize")
    g.add_edge("finalize", END)
    return g.compile(checkpointer=checkpointer)

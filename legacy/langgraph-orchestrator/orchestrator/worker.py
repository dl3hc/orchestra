"""LLM-Sub-Agent: eine Session = frische Nachrichtenliste mit begrenztem Kontextbudget.

Ablauf einer Session:
1. Prompt aus Task, Job-Ziel, Memory-Kontext, letztem Handoff, Review-Feedback, Aktionsergebnissen.
2. Tool-Loop. Nach jedem Modellaufruf wird die Kontextgröße gemessen (usage_metadata, sonst Schätzung).
3. finish_task  -> Outcome "done".
   Budget erreicht (handoff_ratio * session_budget) oder max_steps -> strukturierter Handoff,
   Outcome "handoff"; der Master startet den Task in einer neuen Session neu.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from .state import Handoff, MemoryNote, PendingAction, Task
from .tools import ToolContext, build_tools, finish_tool_schema

log = logging.getLogger("orchestrator.worker")

SYSTEM_PROMPT = """Du bist ein Sub-Agent in einer Multi-Agent-Orchestrierung. Du bearbeitest genau EINEN Task.

Regeln:
- Arbeite im Workspace mit den Werkzeugen. Prüfe Ergebnisse (Tests, Ausgaben), bevor du abschließt.
- Persistentes Memory: Nutze memory_search / memory_find, BEVOR du Annahmen triffst oder Dateien durchsuchst.
  Memory ist maßgeblich für Entscheidungen/Design/Status; der Workspace ist maßgeblich für den aktuellen Stand.
- Du schreibst NICHT direkt ins Memory. Schlage dauerhaftes Wissen über memory_notes in finish_task vor
  (atomare Fakten; Verbindungen als relations mit Typ HAS_PART, DEPENDS_ON, USES, CONNECTS_TO, PRECEDES, CAUSES …;
  niemals RELATED_TO; keine Datums-/Änderungslogs).
- Kritische Aktionen (git push, rm -rf, sudo, Deployments …) werden automatisch zur menschlichen Freigabe eingereiht.
- Dein Kontext ist auf ca. {budget} Tokens begrenzt. Arbeite zielgerichtet; lies Dateien ausschnittsweise.
- Wenn alles erledigt ist: finish_task(result=..., memory_notes=[...]) aufrufen."""

HANDOFF_PROMPT = """KONTEXTGRENZE ERREICHT. Beende die Arbeit in dieser Session JETZT und sichere deinen
Arbeitsstand. Die nächste Session sieht NUR diesen Handoff plus die Task-Beschreibung — sei vollständig und
konkret (Dateipfade, Befehle, Zwischenwerte, was bereits geprüft ist, was noch fehlt).
Antworte ausschließlich mit einem ausgefüllten JSON-Objekt nach diesem Muster (Werte ersetzen, NICHT das Schema zurückgeben):
{schema}"""

HANDOFF_EXAMPLE = json.dumps({
    "summary": "<aktueller Stand in 1–3 Sätzen>",
    "findings": ["<Erkenntnis>"],
    "intermediate_results": ["<Zwischenergebnis mit Pfad/Wert>"],
    "open_items": ["<was fehlt/kaputt ist>"],
    "next_steps": ["<konkreter nächster Schritt>"],
    "files_touched": ["<relativer Pfad>"],
    "memory_notes": []}, ensure_ascii=False, indent=1)


@dataclass
class SessionOutcome:
    kind: str                                   # done | handoff | failed
    result: str | None = None
    handoff: Handoff | None = None
    memory_notes: list[MemoryNote] = field(default_factory=list)
    pending: list[PendingAction] = field(default_factory=list)
    peak_context: int = 0
    steps: int = 0
    error: str | None = None


def estimate_tokens(messages: list[BaseMessage]) -> int:
    chars = 0
    for m in messages:
        chars += len(m.content if isinstance(m.content, str) else json.dumps(m.content, ensure_ascii=False))
        for tc in getattr(m, "tool_calls", None) or []:
            chars += len(json.dumps(tc.get("args", {}), ensure_ascii=False))
    return chars // 4


def context_size(resp: AIMessage, messages: list[BaseMessage]) -> int:
    usage = getattr(resp, "usage_metadata", None) or {}
    measured = int(usage.get("input_tokens", 0) or 0) + int(usage.get("output_tokens", 0) or 0)
    return max(measured, estimate_tokens(messages + [resp]))


def build_task_prompt(task: Task, goal: str, memory_context: str) -> str:
    parts = [f"# Gesamtziel des Jobs\n{goal}",
             f"# Dein Task ({task.id}): {task.title}\n{task.description}",
             f"# Relevantes aus dem Memory\n{memory_context or '(nichts)'}"]
    if task.handoff:
        parts.append(f"# Fortsetzung — Handoff der vorherigen Session (Session {task.sessions})\n{task.handoff.render()}")
    if task.action_results:
        parts.append("# Ergebnisse freigegebener Aktionen\n" + "\n".join(task.action_results))
    if task.review_feedback:
        parts.append(f"# Review-Feedback (muss adressiert werden)\n{task.review_feedback}")
    return "\n\n".join(parts)


def _parse_json_obj(text: str) -> dict[str, Any] | None:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


def _is_real(h: Handoff) -> bool:
    """Verwirft leere Handoffs und solche, die nur die Vorlage wiedergeben."""
    return bool(h.summary.strip()) and "<" not in h.summary[:2]


def request_handoff(model: BaseChatModel, messages: list[BaseMessage]) -> Handoff:
    msgs = messages + [HumanMessage(HANDOFF_PROMPT.format(schema=HANDOFF_EXAMPLE))]
    try:  # 1) native strukturierte Ausgabe (Ollama/LiteLLM: response_format=json_schema)
        out = model.with_structured_output(Handoff, method="json_schema").invoke(msgs)
        if isinstance(out, Handoff) and _is_real(out):
            return out
    except Exception as exc:
        log.warning("structured handoff failed: %s", exc)
    try:  # 2) Freitext + JSON-Extraktion
        resp = model.invoke(msgs)
        data = _parse_json_obj(resp.content if isinstance(resp.content, str) else str(resp.content))
        if data:
            h = Handoff.model_validate(data)
            if _is_real(h):
                return h
    except Exception as exc:
        log.warning("handoff parse failed: %s", exc)
    # 3) Fallback: knapper heuristischer Handoff, damit nichts verloren geht.
    tail = [m.content for m in messages[-6:] if isinstance(m.content, str) and m.content]
    return Handoff(summary="Automatischer Fallback-Handoff (Modell lieferte keinen gültigen Handoff).",
                   intermediate_results=[t[:400] for t in tail],
                   next_steps=["Stand im Workspace prüfen (list_dir) und Task fortsetzen."])


def run_session(model: BaseChatModel, task: Task, goal: str, memory_context: str,
                ctx: ToolContext, budget: int, handoff_ratio: float, max_steps: int,
                min_steps: int = 4) -> SessionOutcome:
    tools = build_tools(ctx)
    by_name = {t.name: t for t in tools}
    bound = model.bind_tools(tools + [finish_tool_schema()])
    messages: list[BaseMessage] = [
        SystemMessage(SYSTEM_PROMPT.format(budget=budget)),
        HumanMessage(build_task_prompt(task, goal, memory_context)),
    ]
    threshold = int(budget * handoff_ratio)
    base = estimate_tokens(messages)
    if base > threshold * 0.6:
        log.warning("task %s: Startprompt (%d tok) belegt >60%% der Handoff-Schwelle (%d) — "
                    "session_budget erhöhen oder Kontext kürzen", task.id, base, threshold)
    peak = 0
    nudged = False
    for step in range(1, max_steps + 1):
        try:
            resp: AIMessage = bound.invoke(messages)
        except Exception as exc:
            return SessionOutcome("failed", error=f"Modellfehler: {exc}", pending=ctx.pending, steps=step)
        messages.append(resp)
        peak = max(peak, context_size(resp, messages[:-1]))
        calls = resp.tool_calls or []
        if not calls:
            if nudged:  # zweimal ohne Tool-Call: Text als Ergebnis akzeptieren
                return SessionOutcome("done", result=str(resp.content), pending=ctx.pending,
                                      peak_context=peak, steps=step)
            nudged = True
            messages.append(HumanMessage("Nutze die Werkzeuge oder rufe finish_task auf, wenn du fertig bist."))
            continue
        for call in calls:
            if call["name"] == "finish_task":
                args = call.get("args", {})
                notes = []
                for n in args.get("memory_notes", []) or []:
                    try:
                        notes.append(MemoryNote.model_validate(n))
                    except Exception:
                        pass
                return SessionOutcome("done", result=args.get("result", ""), memory_notes=notes,
                                      pending=ctx.pending, peak_context=peak, steps=step)
            tool = by_name.get(call["name"])
            try:
                out = tool.invoke(call.get("args", {})) if tool else f"Unbekanntes Werkzeug {call['name']}"
            except Exception as exc:
                out = f"Fehler: {exc}"
            messages.append(ToolMessage(content=str(out), tool_call_id=call["id"]))
        current = estimate_tokens(messages)
        peak = max(peak, current)
        if max(current, peak) >= threshold and step >= min_steps:
            log.info("task %s: Kontextgrenze %d/%d erreicht -> Handoff", task.id, peak, budget)
            break
    handoff = request_handoff(model, messages)
    handoff.files_touched = sorted(set(handoff.files_touched) | ctx.files_touched)
    return SessionOutcome("handoff", handoff=handoff, memory_notes=handoff.memory_notes,
                          pending=ctx.pending, peak_context=peak, steps=step)

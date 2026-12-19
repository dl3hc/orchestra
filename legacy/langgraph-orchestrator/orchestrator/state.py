"""Datenmodelle: Job-State (LangGraph), Tasks, Handoffs, ausstehende Aktionen."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field

TaskStatus = Literal["pending", "blocked", "done", "failed"]


class MemoryNote(BaseModel):
    """Vorschlag eines Sub-Agenten für dauerhaftes Wissen; geschrieben wird nur vom Master."""
    entity: str = Field(description="Kanonischer Entity-Name, z. B. 'Projekt X' oder 'Projekt X -- Build'")
    entity_type: str = Field(default="concept", description="project | concept | person | preference")
    observations: list[str] = Field(default_factory=list, description="atomare, eigenständige Fakten")
    relations: list[dict[str, str]] = Field(
        default_factory=list,
        description="[{type: HAS_PART|DEPENDS_ON|USES|..., target: exakter Entity-Name}]")


class Handoff(BaseModel):
    """Strukturierter Arbeitsstand, mit dem ein Task in einer neuen Session weiterläuft."""
    summary: str = Field(description="Kurzfassung: was ist der aktuelle Stand?")
    findings: list[str] = Field(default_factory=list, description="Erkenntnisse")
    intermediate_results: list[str] = Field(default_factory=list, description="Zwischenergebnisse (Dateien, Werte, Befunde)")
    open_items: list[str] = Field(default_factory=list, description="offene Punkte / Probleme")
    next_steps: list[str] = Field(default_factory=list, description="konkrete nächste Schritte")
    files_touched: list[str] = Field(default_factory=list)
    memory_notes: list[MemoryNote] = Field(default_factory=list)

    def render(self) -> str:
        def clip(text: str, n: int = 600) -> str:
            return text if len(text) <= n else text[:n] + "…"

        def block(title: str, items: list[str]) -> str:  # begrenzt, damit Handoffs nicht wachsen
            return f"### {title}\n" + ("\n".join(f"- {clip(i)}" for i in items[:15]) if items else "- (keine)")
        return "\n\n".join([
            f"### Stand\n{clip(self.summary, 2000)}",
            block("Erkenntnisse", self.findings),
            block("Zwischenergebnisse", self.intermediate_results),
            block("Offene Punkte", self.open_items),
            block("Nächste Schritte", self.next_steps),
            block("Geänderte Dateien", self.files_touched),
        ])


class Task(BaseModel):
    id: str
    title: str
    description: str
    kind: Literal["llm", "opencode"] = "llm"
    role: str = "worker"                       # Modellrolle (worker|coder|escalation)
    deps: list[str] = Field(default_factory=list)
    critical: bool = False                     # Start erfordert menschliche Freigabe
    status: TaskStatus = "pending"
    sessions: int = 0
    failures: int = 0
    review_rounds: int = 0
    handoff: Handoff | None = None
    result: str | None = None
    memory_notes: list[MemoryNote] = Field(default_factory=list)
    review_feedback: str | None = None
    action_results: list[str] = Field(default_factory=list)
    error: str | None = None


class PendingAction(BaseModel):
    id: str
    task_id: str
    kind: Literal["shell", "start_task"] = "shell"
    command: str = ""
    reason: str = ""
    status: Literal["pending", "approved", "rejected", "executed"] = "pending"
    result: str | None = None


def merge_dict(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(left or {})
    out.update(right or {})
    return out


class JobState(TypedDict, total=False):
    job_id: str
    goal: str
    workspace: str
    memory_context: str
    tasks: Annotated[dict[str, dict[str, Any]], merge_dict]      # id -> Task.model_dump()
    actions: Annotated[dict[str, dict[str, Any]], merge_dict]    # id -> PendingAction.model_dump()
    review: dict[str, Any]
    status: str
    report: str
    log: Annotated[list[str], lambda a, b: (a or []) + (b or [])]


# --- Persistenz der Handoffs (zusätzlich zum Checkpoint, menschenlesbar) -------------

def save_handoff(state_dir: str, job_id: str, task_id: str, session: int, handoff: Handoff) -> Path:
    d = Path(state_dir) / "jobs" / job_id / "tasks" / task_id
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"handoff-{session:03d}.json"
    p.write_text(json.dumps(handoff.model_dump(), indent=2, ensure_ascii=False), encoding="utf-8")
    return p

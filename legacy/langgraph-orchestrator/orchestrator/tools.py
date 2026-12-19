"""Werkzeuge der LLM-Sub-Agenten. Dateizugriffe sind auf den Job-Workspace begrenzt.

Kritische Shell-Befehle (policy.critical_patterns) werden NICHT ausgeführt, sondern als
PendingAction zur menschlichen Freigabe beim Master eingereiht.
"""
from __future__ import annotations

import re
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langchain_core.tools import StructuredTool

from .memory import MemoryClient
from .state import PendingAction

MAX_OUTPUT = 12000


def is_critical(command: str, patterns: list[str]) -> str | None:
    for pat in patterns:
        if re.search(pat, command, flags=re.IGNORECASE):
            return pat
    return None


@dataclass
class ToolContext:
    task_id: str
    workspace: Path
    memory: MemoryClient | None
    critical_patterns: list[str]
    shell_timeout: int = 600
    pending: list[PendingAction] = field(default_factory=list)
    files_touched: set[str] = field(default_factory=set)

    def resolve(self, rel: str) -> Path:
        p = (self.workspace / rel).resolve()
        if not p.is_relative_to(self.workspace.resolve()):
            raise ValueError(f"Pfad außerhalb des Workspace: {rel}")
        return p


def _clip(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    half = MAX_OUTPUT // 2
    return text[:half] + f"\n…[{len(text) - MAX_OUTPUT} Zeichen gekürzt]…\n" + text[-half:]


def build_tools(ctx: ToolContext) -> list[StructuredTool]:
    def read_file(path: str, offset: int = 0, limit: int = 400) -> str:
        """Datei im Workspace lesen (Zeilen offset..offset+limit)."""
        lines = ctx.resolve(path).read_text(encoding="utf-8", errors="replace").splitlines()
        chunk = lines[offset:offset + limit]
        return _clip("\n".join(f"{i + offset + 1}\t{l}" for i, l in enumerate(chunk))
                     + (f"\n…({len(lines)} Zeilen gesamt)" if len(lines) > offset + limit else ""))

    def write_file(path: str, content: str) -> str:
        """Datei im Workspace komplett schreiben (legt Verzeichnisse an)."""
        p = ctx.resolve(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        ctx.files_touched.add(path)
        return f"geschrieben: {path} ({len(content)} Zeichen)"

    def replace_in_file(path: str, old: str, new: str) -> str:
        """Exakten Text in einer Datei ersetzen (old muss genau einmal vorkommen)."""
        p = ctx.resolve(path)
        text = p.read_text(encoding="utf-8")
        n = text.count(old)
        if n != 1:
            return f"Fehler: old kommt {n}-mal vor (erwartet: 1)"
        p.write_text(text.replace(old, new), encoding="utf-8")
        ctx.files_touched.add(path)
        return f"ersetzt in {path}"

    def list_dir(path: str = ".", depth: int = 2) -> str:
        """Verzeichnisbaum im Workspace auflisten."""
        base = ctx.resolve(path)
        out: list[str] = []
        for p in sorted(base.rglob("*")):
            rel = p.relative_to(base)
            if len(rel.parts) > depth or any(part in {".git", "node_modules", ".venv", "__pycache__"} for part in rel.parts):
                continue
            out.append(str(rel) + ("/" if p.is_dir() else ""))
            if len(out) > 500:
                out.append("…")
                break
        return "\n".join(out) or "(leer)"

    def run_shell(command: str, reason: str = "") -> str:
        """Shell-Befehl im Workspace ausführen. Kritische Befehle (push, rm -rf, sudo, …)
        werden zur menschlichen Freigabe eingereiht statt ausgeführt."""
        pat = is_critical(command, ctx.critical_patterns)
        if pat:
            act = PendingAction(id=uuid.uuid4().hex[:8], task_id=ctx.task_id, command=command,
                                reason=reason or f"matcht kritisches Muster {pat}")
            ctx.pending.append(act)
            return (f"NICHT ausgeführt: kritische Aktion, zur menschlichen Freigabe eingereiht "
                    f"(action_id={act.id}). Arbeite ohne das Ergebnis weiter oder beende den Task; "
                    f"das Ergebnis erhältst du nach Freigabe in einer neuen Session.")
        try:
            proc = subprocess.run(command, shell=True, cwd=ctx.workspace, capture_output=True,
                                  text=True, timeout=ctx.shell_timeout, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            return f"Timeout nach {ctx.shell_timeout}s"
        return _clip(f"exit={proc.returncode}\n{proc.stdout}\n{proc.stderr}".strip())

    def memory_search(query: str) -> str:
        """Fulltext-Suche im persistenten Neo4j-Memory (Entities, Observations, Kanten)."""
        if ctx.memory is None:
            return "Memory nicht konfiguriert"
        return ctx.memory.recall_text(query)

    def memory_find(names: list[str]) -> str:
        """Entities per exaktem Namen inkl. direkter Nachbarn laden (Traversal, ein Hop)."""
        if ctx.memory is None:
            return "Memory nicht konfiguriert"
        import json
        return _clip(json.dumps(ctx.memory.find(names), ensure_ascii=False, indent=1))

    fns = [read_file, write_file, replace_in_file, list_dir, run_shell, memory_search, memory_find]
    return [StructuredTool.from_function(f) for f in fns]


def finish_tool_schema() -> dict[str, Any]:
    """Abschluss-Werkzeug: beendet den Task mit Ergebnis und Memory-Vorschlägen."""
    return {
        "type": "function",
        "function": {
            "name": "finish_task",
            "description": "Task abschließen. Nur aufrufen, wenn die Aufgabe vollständig erledigt und geprüft ist.",
            "parameters": {
                "type": "object",
                "properties": {
                    "result": {"type": "string", "description": "Ergebnis/Antwort und wie es geprüft wurde"},
                    "memory_notes": {
                        "type": "array",
                        "description": "Dauerhaftes, wiederverwendbares Wissen (Entscheidungen, Status, Muster). Keine Logs.",
                        "items": {"type": "object", "properties": {
                            "entity": {"type": "string"}, "entity_type": {"type": "string"},
                            "observations": {"type": "array", "items": {"type": "string"}},
                            "relations": {"type": "array", "items": {"type": "object", "properties": {
                                "type": {"type": "string"}, "target": {"type": "string"}}}}},
                            "required": ["entity", "observations"]},
                    },
                },
                "required": ["result"],
            },
        },
    }

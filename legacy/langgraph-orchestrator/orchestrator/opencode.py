"""OpenCode (v2, `opencode serve`/Background-Service) als Coding-Sub-Agent.

STATUS: experimentell. Endpunkte aus der OpenCode-v2-Doku (docs/build/api), noch nicht gegen
einen laufenden Server verifiziert. Der LLM-Worker (worker.py) ist der verifizierte Standardpfad.

Kontextmanagement: OpenCode-Auto-Compaction wird in deploy/opencode/opencode.json deaktiviert;
stattdessen misst dieser Adapter die Kontextgröße (GET /context) und erzwingt bei Erreichen
der Grenze einen strukturierten Handoff + neue Session — identisch zum LLM-Worker.
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

import httpx

from .state import Handoff, MemoryNote, Task
from .worker import HANDOFF_EXAMPLE, HANDOFF_PROMPT, SessionOutcome, _parse_json_obj, build_task_prompt

log = logging.getLogger("orchestrator.opencode")

DONE_MARKER = "TASK_COMPLETE"

OPENCODE_INSTRUCTIONS = f"""
Arbeitsregeln für diesen Task:
- Nutze das Memory-MCP (memory_search_memories / memory_find_memories_by_name) vor Annahmen. Schreibe NICHT ins Memory.
- Prüfe deine Änderungen (Tests/Build), bevor du abschließt. Kein git push, keine destruktiven Befehle.
- Wenn der Task vollständig erledigt ist, antworte mit einer Zeile `{DONE_MARKER}` gefolgt von einem JSON-Objekt
  {{"result": "...", "memory_notes": [{{"entity": "...", "observations": ["..."], "relations": [{{"type": "USES", "target": "..."}}]}}]}}.
"""


def available(cfg: dict[str, Any]) -> bool:
    """True, wenn ein OpenCode-Server konfiguriert und erreichbar ist."""
    url = cfg.get("workers", {}).get("opencode", {}).get("base_url")
    if not url:
        return False
    try:
        httpx.get(url.rstrip("/") + "/api/session/active", timeout=3)
        return True
    except httpx.HTTPError:
        return False


class OpenCodeClient:
    def __init__(self, base_url: str, auth: str | None = None, timeout: float = 60):
        headers = {"authorization": auth} if auth else {}
        self.http = httpx.Client(base_url=base_url.rstrip("/"), headers=headers, timeout=timeout)

    def create_session(self, directory: str) -> str:
        r = self.http.post("/api/session", json={"location": {"directory": directory}})
        r.raise_for_status()
        data = r.json()
        return data.get("id") or data.get("sessionID") or data["data"]["id"]

    def prompt(self, sid: str, text: str, model: str | None = None) -> None:
        body: dict[str, Any] = {"text": text}
        if model:
            body["model"] = model
        self.http.post(f"/api/session/{sid}/prompt", json=body).raise_for_status()

    def is_active(self, sid: str) -> bool:
        r = self.http.get("/api/session/active")
        r.raise_for_status()
        return sid in json.dumps(r.json())

    def context_tokens(self, sid: str) -> int:
        r = self.http.get(f"/api/session/{sid}/context")
        if r.status_code >= 400:
            return 0
        data = r.json()
        for key in ("tokens", "total", "input", "used"):
            if isinstance(data, dict) and isinstance(data.get(key), (int, float)):
                return int(data[key])
        return len(json.dumps(data)) // 4

    def interrupt(self, sid: str) -> None:
        self.http.post(f"/api/session/{sid}/interrupt", params={"resume": "false"})

    def last_assistant_text(self, sid: str) -> str:
        r = self.http.get(f"/api/session/{sid}/message", params={"limit": 5, "order": "desc"})
        r.raise_for_status()
        data = r.json()
        items = data if isinstance(data, list) else data.get("items") or data.get("data") or []
        for msg in items:
            if (msg.get("role") or msg.get("info", {}).get("role")) == "assistant":
                parts = msg.get("parts") or []
                texts = [p.get("text", "") for p in parts if isinstance(p, dict)] or [msg.get("text", "")]
                return "\n".join(t for t in texts if t)
        return ""

    def wait_idle(self, sid: str, poll: float, timeout: float, ctx_limit: int | None = None) -> str:
        """Wartet, bis die Session idle ist. Rückgabe: 'idle' | 'context' | 'timeout'."""
        start = time.time()
        while time.time() - start < timeout:
            if ctx_limit and self.context_tokens(sid) >= ctx_limit:
                return "context"
            if not self.is_active(sid):
                return "idle"
            time.sleep(poll)
        return "timeout"


def run_session(cfg: dict[str, Any], task: Task, goal: str, memory_context: str, workspace: str) -> SessionOutcome:
    ocfg = cfg["workers"]["opencode"]
    budget = cfg["context"]["session_budget"]
    limit = int(budget * cfg["context"]["handoff_ratio"])
    client = OpenCodeClient(ocfg["base_url"], os.environ.get(ocfg.get("auth_header_env", ""), None))
    try:
        sid = client.create_session(workspace)
        client.prompt(sid, build_task_prompt(task, goal, memory_context) + "\n" + OPENCODE_INSTRUCTIONS, ocfg.get("model"))
        state = client.wait_idle(sid, ocfg.get("poll_interval", 5), ocfg.get("session_timeout", 3600), limit)
        if state == "idle":
            text = client.last_assistant_text(sid)
            if DONE_MARKER in text:
                data = _parse_json_obj(text.split(DONE_MARKER, 1)[1]) or {"result": text}
                notes = [MemoryNote.model_validate(n) for n in data.get("memory_notes", []) if isinstance(n, dict)]
                return SessionOutcome("done", result=data.get("result", text), memory_notes=notes)
        else:
            client.interrupt(sid)
        client.prompt(sid, HANDOFF_PROMPT.format(schema=HANDOFF_EXAMPLE), ocfg.get("model"))
        client.wait_idle(sid, ocfg.get("poll_interval", 5), 600)
        data = _parse_json_obj(client.last_assistant_text(sid))
        handoff = Handoff.model_validate(data) if data else Handoff(
            summary=f"OpenCode-Session {sid} beendet ({state}) ohne gültigen Handoff.",
            next_steps=["Workspace-Stand prüfen und fortsetzen."])
        return SessionOutcome("handoff", handoff=handoff, memory_notes=handoff.memory_notes)
    except Exception as exc:
        log.exception("opencode session failed")
        return SessionOutcome("failed", error=f"OpenCode: {exc}")

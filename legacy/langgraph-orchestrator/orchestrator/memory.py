"""Anbindung an das bestehende Neo4j-Memory (mcp-neo4j-memory, MCP streamable HTTP).

Zugriffsmodell:
- Lesen (search/find): jeder Agent direkt über MemoryClient.
- Schreiben: ausschließlich der Master über MemoryGateway. Das Gateway setzt die Regeln aus
  .claude/rules/ durch (Dedup per exaktem Namen, typisierte Kanten aus dem Vokabular,
  keine Self-Loops, keine Kanten auf leere/fehlende Ziele, keine Duplikat-Observations).
"""
from __future__ import annotations

import json
import logging
import re
import threading
from typing import Any

import httpx

log = logging.getLogger("orchestrator.memory")

# Vokabular aus .claude/rules/neo4j-schema.md. RELATED_TO bewusst ausgeschlossen.
RELATION_VOCAB = {
    "HAS_PART", "PART_OF", "DEPENDS_ON", "CAUSES", "PRECEDES", "OWNS", "USES",
    "CONNECTS_TO", "WORKS_ON", "LEADS", "PREFERS", "LOCATED_IN",
}


class MemoryError(RuntimeError):
    pass


class MemoryClient:
    """Minimaler MCP-Client (JSON-RPC über streamable HTTP) für den Memory-Server."""

    def __init__(self, url: str, timeout: float = 60.0):
        self.url = url
        self._http = httpx.Client(timeout=timeout)
        self._sid: str | None = None
        self._lock = threading.Lock()
        self._id = 0

    # -- Transport -------------------------------------------------------
    def _post(self, body: dict[str, Any]) -> dict[str, Any] | None:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self._sid:
            headers["mcp-session-id"] = self._sid
        r = self._http.post(self.url, json=body, headers=headers)
        if r.status_code == 404 and self._sid:  # Session abgelaufen (Server-Neustart)
            self._sid = None
            raise MemoryError("session expired")
        r.raise_for_status()
        self._sid = r.headers.get("mcp-session-id", self._sid)
        text = r.text
        result = None
        for line in text.splitlines():
            if line.startswith("data:"):
                result = json.loads(line[5:])
        if result is None and text.strip():
            result = json.loads(text)
        return result

    def _ensure_session(self) -> None:
        if self._sid:
            return
        self._id += 1
        self._post({"jsonrpc": "2.0", "id": self._id, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "agent-orchestrator", "version": "0.1"}}})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, tool: str, args: dict[str, Any]) -> Any:
        with self._lock:
            for attempt in range(2):
                try:
                    self._ensure_session()
                    self._id += 1
                    res = self._post({"jsonrpc": "2.0", "id": self._id, "method": "tools/call",
                                      "params": {"name": tool, "arguments": args}})
                    break
                except MemoryError:
                    if attempt:
                        raise
        if res is None:
            return None
        if "error" in res:
            raise MemoryError(f"{tool}: {res['error']}")
        result = res.get("result", {})
        if result.get("isError"):
            raise MemoryError(f"{tool}: {result.get('content')}")
        if result.get("structuredContent") is not None:
            sc = result["structuredContent"]
            return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
        texts = [c.get("text", "") for c in result.get("content", [])]
        joined = "\n".join(texts)
        try:
            return json.loads(joined)
        except (json.JSONDecodeError, TypeError):
            return joined

    # -- Lesen -----------------------------------------------------------
    @staticmethod
    def sanitize(query: str) -> str:
        """Lucene-Sonderzeichen entfernen (der Server nutzt einen Neo4j-Fulltext-Index)."""
        cleaned = re.sub(r'[+\-&|!(){}\[\]^"~*?:\\/<>=`\']', " ", query)
        return " ".join(cleaned.split())[:500]

    def search(self, query: str) -> dict[str, Any]:
        return self.call("search_memories", {"query": self.sanitize(query)}) or {"entities": [], "relations": []}

    def find(self, names: list[str]) -> dict[str, Any]:
        return self.call("find_memories_by_name", {"names": names}) or {"entities": [], "relations": []}

    def recall_text(self, query: str, limit: int = 8, max_obs: int = 6, max_chars: int = 6000) -> str:
        """Kompakter Recall-Text für Prompts (Entities + typisierte Kanten)."""
        try:
            data = self.search(query)
        except Exception as exc:  # Memory darf einen Job nicht blockieren
            log.warning("memory recall failed: %s", exc)
            return f"(Memory nicht erreichbar: {exc})"
        lines: list[str] = []
        for ent in data.get("entities", [])[:limit]:
            lines.append(f"## {ent['name']} [{ent.get('type', '')}]")
            for obs in ent.get("observations", [])[:max_obs]:
                lines.append(f"- {obs}")
        names = {e["name"] for e in data.get("entities", [])[:limit]}
        for rel in data.get("relations", []):
            if rel.get("source") in names or rel.get("target") in names:
                lines.append(f"({rel['source']}) -[{rel['relationType']}]-> ({rel['target']})")
        text = "\n".join(lines) or "(keine Treffer)"
        return text[:max_chars]


class MemoryGateway:
    """Einziger Schreibpfad ins Memory (vom Master genutzt)."""

    def __init__(self, client: MemoryClient):
        self.client = client

    def _existing(self, name: str) -> dict[str, Any] | None:
        data = self.client.find([name])
        for ent in data.get("entities", []):
            if ent["name"] == name:
                return ent
        return None

    def write_note(self, note: dict[str, Any]) -> dict[str, Any]:
        """note = {entity, entity_type, observations: [...], relations: [{type, target}]}"""
        report: dict[str, Any] = {"entity": note.get("entity"), "created": False,
                                  "added": 0, "relations": [], "skipped": []}
        name = (note.get("entity") or "").strip()
        obs = [o.strip() for o in note.get("observations", []) if o and o.strip()]
        if not name or not obs and not note.get("relations"):
            report["skipped"].append("leere Notiz")
            return report
        existing = self._existing(name)
        if existing is None:
            if not obs:
                report["skipped"].append("neue Entity ohne Observations")
                return report
            self.client.call("create_entities", {"entities": [{
                "name": name, "type": note.get("entity_type") or "concept", "observations": obs}]})
            report["created"] = True
            report["added"] = len(obs)
        else:
            new = [o for o in obs if o not in set(existing.get("observations", []))]
            if new:
                self.client.call("add_observations", {"observations": [
                    {"entityName": name, "observations": new}]})
            report["added"] = len(new)
        for rel in note.get("relations", []):
            rtype = (rel.get("type") or "").upper().replace(" ", "_")
            target = (rel.get("target") or "").strip()
            if rtype not in RELATION_VOCAB:
                report["skipped"].append(f"Kantentyp {rtype!r} nicht im Vokabular")
                continue
            if not target or target == name:
                report["skipped"].append(f"Self-Loop/leeres Ziel {target!r}")
                continue
            tgt = self._existing(target)
            if tgt is None or not tgt.get("observations"):
                report["skipped"].append(f"Ziel {target!r} fehlt oder ist leer")
                continue
            self.client.call("create_relations", {"relations": [
                {"source": name, "target": target, "relationType": rtype}]})
            report["relations"].append(f"{rtype}->{target}")
        return report

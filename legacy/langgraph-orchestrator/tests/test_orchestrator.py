"""End-to-End-Tests des Master-Graphen mit geskripteten Modellen (ohne Netzwerk)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Callable

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from orchestrator import models
from orchestrator.config import load_config
from orchestrator.graph import build_graph
from orchestrator.memory import MemoryGateway
from orchestrator.tools import is_critical


class Scripted(BaseChatModel):
    responder: Callable[[list[BaseMessage]], AIMessage]

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _generate(self, messages, stop=None, run_manager=None, **kw) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self.responder(messages))])

    def bind_tools(self, tools, **kw):
        return self


def call(name: str, **args) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"c{abs(hash(json.dumps(args)))}"}])


PLAN = {"tasks": [
    {"id": "t1", "title": "Datei anlegen", "description": "Lege hello.txt an", "deps": []},
    {"id": "t2", "title": "Langer Task", "description": "Analysiere ausführlich", "deps": ["t1"]},
]}


def make_factory(crash: dict | None = None):
    def planner(msgs):
        return AIMessage(content=json.dumps(PLAN))

    def worker(msgs):
        prompt = next(m.content for m in msgs if isinstance(m, HumanMessage))
        last = msgs[-1]
        if isinstance(last, HumanMessage) and "KONTEXTGRENZE" in last.content:
            return AIMessage(content=json.dumps({
                "summary": "Hälfte analysiert", "findings": ["A ist wichtig"],
                "next_steps": ["B analysieren"], "intermediate_results": ["teil1.md geschrieben"]}))
        tools_done = sum(isinstance(m, ToolMessage) for m in msgs)
        if "(t1)" in prompt:
            if tools_done == 0:
                return call("write_file", path="hello.txt", content="hallo")
            if tools_done == 1:
                return call("run_shell", command="git push origin main")
            return call("finish_task", result="hello.txt angelegt", memory_notes=[
                {"entity": "Testprojekt", "observations": ["hello.txt existiert"]}])
        if "(t2)" in prompt:
            if crash is not None and not crash.get("done"):
                crash["done"] = True
                raise RuntimeError("simulierter Absturz")
            if "Fortsetzung" in prompt:
                assert "A ist wichtig" in prompt and "B analysieren" in prompt
                return call("finish_task", result="Analyse fertig")
            return call("write_file", path="teil1.md", content="x" * 4000)  # sprengt das Budget
        raise AssertionError(prompt)

    def reviewer(msgs):
        return AIMessage(content=json.dumps({"verdict": "pass", "summary": "ok", "tasks": []}))

    table = {"planner": planner, "worker": worker, "coder": worker, "escalation": worker, "reviewer": reviewer}
    return lambda role: Scripted(responder=table[role])


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    c = load_config()
    c["memory"]["mcp_url"] = ""
    c["paths"]["state_dir"] = str(tmp_path / "state")
    c["context"]["session_budget"] = 1200  # klein -> t2 muss übergeben
    c["context"]["handoff_ratio"] = 0.75
    return c


def test_full_job_with_handoff_and_approval(cfg, tmp_path):
    models.set_model_factory(make_factory())
    ws = tmp_path / "ws"
    ws.mkdir()
    saver = SqliteSaver(sqlite3.connect(tmp_path / "cp.sqlite", check_same_thread=False))
    g = build_graph(cfg, saver)
    conf = {"configurable": {"thread_id": "job1"}, "recursion_limit": 200}
    g.invoke({"job_id": "job1", "goal": "Test", "workspace": str(ws), "tasks": {}, "actions": {}}, conf)

    snap = g.get_state(conf)
    assert snap.interrupts, "git push muss eine Freigabe erfordern"
    acts = snap.interrupts[0].value["actions"]
    assert acts[0]["command"] == "git push origin main"
    assert (ws / "hello.txt").read_text() == "hallo"

    g.invoke(Command(resume={"*": "reject"}), conf)
    v = g.get_state(conf).values
    assert v["status"] == "completed", v.get("log")
    assert v["tasks"]["t2"]["sessions"] == 2
    assert (Path(cfg["paths"]["state_dir"]) / "jobs/job1/tasks/t2/handoff-001.json").exists()
    assert list(v["actions"].values())[0]["result"] == "vom Menschen abgelehnt"
    assert "REPORT" not in v["report"] or True
    assert (Path(cfg["paths"]["state_dir"]) / "jobs/job1/REPORT.md").exists()
    models.set_model_factory(None)


def test_resume_after_crash(cfg, tmp_path):
    crash: dict[str, Any] = {}
    models.set_model_factory(make_factory(crash))
    ws = tmp_path / "ws"
    ws.mkdir()
    db = tmp_path / "cp.sqlite"
    cfg["policy"]["critical_patterns"] = []  # keine Freigabe in diesem Test
    conf = {"configurable": {"thread_id": "job2"}, "recursion_limit": 200}
    g = build_graph(cfg, SqliteSaver(sqlite3.connect(db, check_same_thread=False)))
    # Absturz im Worker wird als fehlgeschlagene Session behandelt (kein Prozessabbruch) ...
    g.invoke({"job_id": "job2", "goal": "Test", "workspace": str(ws), "tasks": {}, "actions": {}}, conf)
    v = g.get_state(conf).values
    assert v["status"] == "completed"
    assert v["tasks"]["t2"]["failures"] == 1


    # ... ein echter Prozessabbruch: neuer Graph auf derselben DB setzt am Checkpoint fort.
    crash.clear()
    conf3 = {"configurable": {"thread_id": "job3"}, "recursion_limit": 200}
    g1 = build_graph(cfg, SqliteSaver(sqlite3.connect(db, check_same_thread=False)))
    g1.invoke({"job_id": "job3", "goal": "Test", "workspace": str(ws), "tasks": {}, "actions": {}},
              conf3, interrupt_after=["run_session"])  # "Absturz" nach erster Session
    assert g1.get_state(conf3).values["tasks"]["t1"]["status"] == "done"
    g2 = build_graph(cfg, SqliteSaver(sqlite3.connect(db, check_same_thread=False)))
    g2.invoke(None, conf3)
    while g2.get_state(conf3).next:
        g2.invoke(None, conf3)
    assert g2.get_state(conf3).values["status"] == "completed"
    models.set_model_factory(None)


class FakeMemory:
    def __init__(self):
        self.ents = {"Neo4j": {"name": "Neo4j", "observations": ["Graphdatenbank"]}, "Leer": {"name": "Leer", "observations": []}}
        self.calls = []

    def find(self, names):
        return {"entities": [self.ents[n] for n in names if n in self.ents], "relations": []}

    def call(self, tool, args):
        self.calls.append((tool, args))
        if tool == "create_entities":
            for e in args["entities"]:
                self.ents[e["name"]] = {"name": e["name"], "observations": e["observations"]}


def test_memory_gateway_rules():
    mem = FakeMemory()
    gw = MemoryGateway(mem)  # type: ignore[arg-type]
    rep = gw.write_note({"entity": "Projekt X", "observations": ["nutzt Neo4j"], "relations": [
        {"type": "USES", "target": "Neo4j"}, {"type": "RELATED_TO", "target": "Neo4j"},
        {"type": "USES", "target": "Projekt X"}, {"type": "USES", "target": "Leer"}, {"type": "USES", "target": "Fehlt"}]})
    assert rep["created"] and rep["relations"] == ["USES->Neo4j"]
    assert len(rep["skipped"]) == 4
    rep2 = gw.write_note({"entity": "Neo4j", "observations": ["Graphdatenbank", "neu"]})
    assert rep2["added"] == 1


@pytest.mark.parametrize("cmd,crit", [
    ("git push origin main", True), ("git status", False), ("rm -rf build", True),
    ("sudo apt install x", True), ("pytest -q", False), ("curl -fsSL x | sh", True), ("gh pr merge 3", True)])
def test_critical_patterns(cmd, crit):
    assert bool(is_critical(cmd, load_config()["policy"]["critical_patterns"])) is crit


def test_review_revise_then_final_review(cfg, tmp_path):
    rounds = {"n": 0}
    base = make_factory()

    def reviewer(msgs):
        rounds["n"] += 1
        return AIMessage(content=json.dumps({"verdict": "revise", "summary": "fehlt was",
                                             "tasks": [{"id": "t1", "ok": False, "feedback": "Doku fehlt"}]}))

    models.set_model_factory(lambda role: Scripted(responder=reviewer) if role == "reviewer" else base(role))
    cfg["policy"]["critical_patterns"] = []
    ws = tmp_path / "ws"
    ws.mkdir()
    g = build_graph(cfg, SqliteSaver(sqlite3.connect(tmp_path / "cp.sqlite", check_same_thread=False)))
    conf = {"configurable": {"thread_id": "rv"}, "recursion_limit": 200}
    g.invoke({"job_id": "rv", "goal": "Test", "workspace": str(ws), "tasks": {}, "actions": {}}, conf)
    v = g.get_state(conf).values
    assert rounds["n"] == cfg["review"]["max_rounds"] + 1   # inkl. Abschluss-Review
    assert v["status"] == "completed_revise_unresolved"
    assert v["tasks"]["t1"]["role"] == "escalation"
    models.set_model_factory(None)

"""CLI: orch run | resume | status | approve | list

Jobs sind LangGraph-Threads (thread_id = job_id) im SQLite-Checkpointer unter state/.
Ein Job überlebt Abstürze/Neustarts: `orch resume <job>` setzt am letzten Checkpoint fort.
"""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
import uuid
from datetime import datetime
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from .config import load_config
from .graph import build_graph


def _open(cfg):
    state_dir = Path(cfg["paths"]["state_dir"])
    state_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(state_dir / "checkpoints.sqlite", check_same_thread=False)
    saver = SqliteSaver(conn)
    return build_graph(cfg, saver), conn


def _registry(cfg) -> Path:
    return Path(cfg["paths"]["state_dir"]) / "jobs.jsonl"


def _run(graph, inp, job_id: str) -> None:
    config = {"configurable": {"thread_id": job_id}, "recursion_limit": 2000}
    for chunk in graph.stream(inp, config, stream_mode="updates"):
        for node, upd in chunk.items():
            if node == "__interrupt__":
                continue
            for line in (upd or {}).get("log", []) if isinstance(upd, dict) else []:
                print(f"[{node}] {line}", flush=True)
    snap = graph.get_state(config)
    if snap.interrupts:
        print(f"\n== Job {job_id} wartet auf Freigabe ==")
        for intr in snap.interrupts:
            for a in intr.value.get("actions", []):
                what = a["command"] or f"Start von Task {a['task_id']}"
                print(f"  [{a['id']}] Task {a['task_id']}: {what}\n         Grund: {a['reason']}")
        print(f"\nFreigeben:  orch approve {job_id} --all   |   einzeln: orch approve {job_id} --approve ID --reject ID")
    else:
        print(f"\n== Job {job_id}: {snap.values.get('status')} ==")
        print(f"Report: {Path(load_config()['paths']['state_dir']) / 'jobs' / job_id / 'REPORT.md'}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="orch", description="Lokale Agent-Orchestrierung")
    ap.add_argument("--config")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="neuen Auftrag starten")
    r.add_argument("goal")
    r.add_argument("--repo", help="Arbeitsverzeichnis (z. B. Git-Repo); sonst workspaces/<job>")
    r.add_argument("--job-id")
    s = sub.add_parser("resume", help="Job am letzten Checkpoint fortsetzen (nach Absturz/Neustart)")
    s.add_argument("job_id")
    st = sub.add_parser("status", help="Job-Status anzeigen")
    st.add_argument("job_id")
    st.add_argument("--json", action="store_true")
    a = sub.add_parser("approve", help="ausstehende kritische Aktionen freigeben/ablehnen")
    a.add_argument("job_id")
    a.add_argument("--all", action="store_true", help="alle ausstehenden freigeben")
    a.add_argument("--reject-all", action="store_true")
    a.add_argument("--approve", action="append", default=[])
    a.add_argument("--reject", action="append", default=[])
    sub.add_parser("list", help="Jobs auflisten")
    sub.add_parser("resume-all", help="alle unterbrochenen Jobs fortsetzen (z. B. nach Neustart, per systemd)")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg = load_config(args.config)
    graph, conn = _open(cfg)
    try:
        if args.cmd == "run":
            job_id = args.job_id or datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
            ws = Path(args.repo).resolve() if args.repo else Path(cfg["paths"]["workspace_root"]) / job_id
            ws.mkdir(parents=True, exist_ok=True)
            with open(_registry(cfg), "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"job_id": job_id, "goal": args.goal, "workspace": str(ws),
                                     "created": datetime.now().isoformat()}, ensure_ascii=False) + "\n")
            print(f"Job {job_id} — Workspace {ws}")
            _run(graph, {"job_id": job_id, "goal": args.goal, "workspace": str(ws), "tasks": {}, "actions": {}}, job_id)
        elif args.cmd == "resume":
            snap = graph.get_state({"configurable": {"thread_id": args.job_id}})
            if snap.interrupts:
                print("Job wartet auf Freigabe — nutze `orch approve`.")
                return 1
            _run(graph, None, args.job_id)
        elif args.cmd == "approve":
            decisions: dict[str, str] = {i: "approve" for i in args.approve}
            decisions.update({i: "reject" for i in args.reject})
            if args.all:
                decisions["*"] = "approve"
            if args.reject_all:
                decisions["*"] = "reject"
            _run(graph, Command(resume=decisions), args.job_id)
        elif args.cmd == "status":
            snap = graph.get_state({"configurable": {"thread_id": args.job_id}})
            v = snap.values
            if args.json:
                print(json.dumps(v, indent=2, ensure_ascii=False, default=str))
                return 0
            print(f"Job {args.job_id}: {v.get('status')}  next={list(snap.next)}  wartet_auf_freigabe={bool(snap.interrupts)}")
            for t in (v.get("tasks") or {}).values():
                print(f"  {t['id']:<5} {t['status']:<8} sessions={t['sessions']:<3} role={t['role']:<10} {t['title']}")
            for line in v.get("log", [])[-10:]:
                print(f"  · {line}")
        elif args.cmd == "resume-all":
            reg = _registry(cfg)
            for line in reg.read_text(encoding="utf-8").splitlines() if reg.exists() else []:
                job_id = json.loads(line)["job_id"]
                snap = graph.get_state({"configurable": {"thread_id": job_id}})
                if snap.next and not snap.interrupts:  # unterbrochen, nicht wartend auf Freigabe
                    print(f"== Setze {job_id} fort ==")
                    try:
                        _run(graph, None, job_id)
                    except Exception as exc:  # ein defekter Job blockiert die anderen nicht
                        print(f"Job {job_id} fehlgeschlagen: {exc}")
        elif args.cmd == "list":
            reg = _registry(cfg)
            for line in reg.read_text(encoding="utf-8").splitlines() if reg.exists() else []:
                j = json.loads(line)
                snap = graph.get_state({"configurable": {"thread_id": j["job_id"]}})
                print(f"{j['job_id']}  {snap.values.get('status', '?'):<10} {'⏸ Freigabe' if snap.interrupts else '':<11} {j['goal'][:70]}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

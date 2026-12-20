"""Tests für den schlanken Master (tools/run_master.py), den Memory-Hook und dessen Einbau."""
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import memory_hook as hook  # noqa: E402
import run_master  # noqa: E402


def use(name, i, text="x"):
    return [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": name, "input": {}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": text}]}}]


def run_hook(tmp_path, event, records, **extra):
    log = tmp_path / "sitzung.jsonl"
    log.write_text("\n".join(json.dumps(r) for r in records))
    inp = {"hook_event_name": event, "transcript_path": str(log), "session_id": "abcdef123456", "cwd": "/p", **extra}
    r = subprocess.run([sys.executable, str(REPO / "tools/memory_hook.py")], input=json.dumps(inp), text=True, capture_output=True,
                       env={"HOME": str(tmp_path), "ORCHESTRA_MEMORY_STATE": str(tmp_path / "offen"), "PATH": "/usr/bin:/bin"})
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else None


def work(n, text="x"):
    return [r for i in range(n) for r in use("Bash", i, text)]


ANSWER = [{"type": "assistant", "message": {"content": [{"type": "text", "text": "Ursache gefunden: Reihenfolge im set."}]}}]


def test_stop_fragt_erst_bei_viel_arbeit(tmp_path):
    assert run_hook(tmp_path, "Stop", work(2)) is None
    assert run_hook(tmp_path, "Stop", work(6))["decision"] == "block"
    assert run_hook(tmp_path, "Stop", work(6), stop_hook_active=True) is None


def test_stop_schweigt_solange_hintergrund_laeuft(tmp_path):
    bg = use("Bash", 99, "Command running in background with ID: abc123. Output")
    assert run_hook(tmp_path, "Stop", work(6) + bg) is None
    done = [{"type": "user", "message": {"content": "<task-notification>\n<task-id>abc123</task-id>"}}]
    assert run_hook(tmp_path, "Stop", work(6) + bg + done)["decision"] == "block"


def test_schreiben_oder_erinnerung_setzt_zurueck(tmp_path):
    assert run_hook(tmp_path, "Stop", work(6) + use("mcp__neo4j-memory__add_observations", 50)) is None
    asked = [{"type": "user", "message": {"content": hook.ASK}}]
    assert run_hook(tmp_path, "Stop", work(6) + asked) is None


def test_bericht_von_orchestra_run_ersetzt_die_rueckfrage(tmp_path):
    import run_report
    assert hook.NOTE in run_report.MEMORY_NOTE
    note = use("Bash", 98, "ORCHESTRA_DONE t1\n" + run_report.MEMORY_NOTE)
    assert run_hook(tmp_path, "Stop", work(6) + note + work(6)) is None
    assert run_hook(tmp_path, "UserPromptSubmit", work(6) + note)          # bleibt offen, geht nicht verloren
    neu = [{"type": "user", "message": {"content": "nächster Auftrag"}}]
    assert run_hook(tmp_path, "Stop", work(6) + note + neu + work(6))["decision"] == "block"


def test_erinnerung_haengt_an_der_naechsten_nachricht(tmp_path):
    out = run_hook(tmp_path, "UserPromptSubmit", work(3))
    assert hook.MARK in out["hookSpecificOutput"]["additionalContext"]
    assert run_hook(tmp_path, "UserPromptSubmit", work(1)) is None
    assert run_hook(tmp_path, "UserPromptSubmit", work(1, "y" * 4000)) is not None


def test_offenes_ueberlebt_das_sitzungsende(tmp_path):
    assert run_hook(tmp_path, "SessionStart", []) is None
    run_hook(tmp_path, "SessionEnd", work(1) + ANSWER)
    assert not (tmp_path / "offen").exists()
    run_hook(tmp_path, "SessionEnd", work(4) + ANSWER)
    (f,) = (tmp_path / "offen").glob("*.md")
    assert "Reihenfolge im set" in f.read_text()
    assert str(f) in run_hook(tmp_path, "SessionStart", [])["hookSpecificOutput"]["additionalContext"]


def test_master_aufruf(tmp_path, monkeypatch):
    monkeypatch.setenv("ORCHESTRA_MEMORY_URL", "http://mem:1/mcp/")
    a = run_master.build(["--resume", "x"], home=tmp_path, cwd="/mein/projekt")
    arg = lambda k: a[a.index(k) + 1]  # noqa: E731
    assert "/mein/projekt" in arg("--system-prompt") and "{{" not in arg("--system-prompt")
    assert list(json.loads(arg("--mcp-config"))["mcpServers"].values())[0]["url"] == "http://mem:1/mcp/"
    s = json.loads(arg("--settings"))
    assert set(s["hooks"]) == {"SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"}
    assert f"{tmp_path}/.claude/rules/**" in s["claudeMdExcludes"]
    assert a[-2:] == ["--resume", "x"] and "--disable-slash-commands" not in a


def test_hooks_einbau_ist_idempotent(tmp_path):
    dst = tmp_path / "settings.json"
    dst.write_text(json.dumps({"theme": "dark", "hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "alt  # orchestra-memory"}, {"type": "command", "command": "fremd"}]}]}}))
    for _ in range(2):
        subprocess.run([sys.executable, str(REPO / "tools/merge_claude_hooks.py"), str(REPO / "config/claude/memory-hooks.json"),
                        str(dst), "http://mem:1/mcp/"], check=True, capture_output=True)
    s = json.loads(dst.read_text())
    cmds = [h["command"] for g in s["hooks"]["Stop"] for h in g["hooks"]]
    assert s["theme"] == "dark" and cmds[0] == "fremd" and len(cmds) == 2
    assert str(REPO / "tools/memory_hook.py") in cmds[1] and "__" not in dst.read_text().replace("__init__", "")

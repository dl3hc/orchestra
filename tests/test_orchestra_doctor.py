"""Tests für `orchestra doctor` (Task t4-doctor).

Prüfen, dass doctor einen echten Kurzaufruf an OpenCode macht (`opencode run
--standalone --agent worker "Antworte nur mit OK"`) und Startfehler als ✗ meldet:
Erfolg nur bei Exit 0 + stdout-Zeile "OK", Paketfehler/Timeout/falsche Antwort als
✗ in EINER Zeile ohne ANSI-Codes, doctor behält Exit-Code 0 und räumt den Temp-Ordner ab.
Getestet wird das echte bin/orchestra per subprocess; `opencode` ist eine Attrappe in
$HOME/.local/bin. Alle Netzadressen zeigen auf den geschlossenen Port 9, damit die Tests
kein echtes Netz und kein echtes OpenCode brauchen.
"""
import os
import re
import signal
import subprocess
import time
from pathlib import Path

import pytest

ORCHESTRA = str(Path(__file__).resolve().parents[1] / "bin" / "orchestra")

# Attrappe für opencode: Verhalten per FAKE_MODE, Argumente werden protokolliert.
FAKE_OPENCODE = r"""#!/usr/bin/env bash
echo "$@" >> "$FAKE_ARGS_LOG"
# doctor prüft Programme mit `opencode --version`: das darf nie hängen, nur `run` tut es.
if [ "${1:-}" = --version ]; then echo "opencode v2.6.4-fake"; exit 0; fi
case "${FAKE_MODE:-ok}" in
  ok)    echo "OK"; exit 0 ;;
  dot)   echo "OK."; exit 0 ;;
  exit0) exit 0 ;;
  wrong) echo "NOT OK"; exit 0 ;;
  pkg)   printf '\033[91m\033[1mError: \033[0mUnsupported package for ollama/qwen4_64k:latest: \n' >&2; exit 1 ;;
  hang)  for i in 1 2 3; do
           printf '\033[93m\033[1m! \033[0mretrying (attempt %s): ECONNREFUSED 127.0.0.1:11434\n' "$i" >&2
         done
         echo $$ > "$FAKE_PID_FILE"
         sleep 300 & echo $! > "$FAKE_CHILD_PID_FILE"
         wait ;;
  *)     echo "unbekanntes FAKE_MODE" >&2; exit 2 ;;
esac
"""

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


@pytest.fixture
def env(tmp_path):
    """Umgebung wie im Betrieb: HOME zeigt ins Temp, Attrappe im PATH, alle Adressen tot."""
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    fake = home / ".local" / "bin" / "opencode"
    fake.write_text(FAKE_OPENCODE)
    fake.chmod(0o755)
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    e = {k: v for k, v in os.environ.items() if k != "HERDR_ENV"}
    e.update({
        "HOME": str(home),
        "ORCHESTRA_ENV": str(tmp_path / "gibt-es-nicht.env"),
        "ORCHESTRA_OLLAMA_URL": "http://127.0.0.1:9",
        "ORCHESTRA_MEMORY_URL": "http://127.0.0.1:9",
        "SEARXNG_URL": "",
        "FAKE_MODE": "ok",
        "FAKE_ARGS_LOG": str(tmp_path / "args.log"),
        "FAKE_PID_FILE": str(tmp_path / "fake.pid"),
        "FAKE_CHILD_PID_FILE": str(tmp_path / "fake_child.pid"),
        "TMPDIR": str(tmpdir),   # doctor-Kurzaufruf legt seinen Temp-Ordner hier ab (und entfernt ihn)
    })
    return e


def run_doctor(env, timeout=90):
    return subprocess.run(
        [ORCHESTRA, "doctor"], env=env, capture_output=True, text=True, timeout=timeout,
    )


def crosses(out):
    """Alle ✗-Zeilen ohne ANSI-Farbcodes zurückgeben (Ursache muss farbfrei sein)."""
    return [ANSI.sub("", line) for line in out.splitlines() if "✗" in line]


def tail_from_cross(line):
    """Eine (bereits ANSI-freie) ✗-Zeile ab dem Zeichen ✗ zurückgeben."""
    return line[line.index("✗"):]


def test_doctor_opencode_ok(env, tmp_path):
    """Erfolg: Exit 0 und stdout-Zeile 'OK' → ✓ mit Dauer; Hinweiszeile steht davor."""
    env["FAKE_MODE"] = "ok"
    r = run_doctor(env)
    assert r.returncode == 0                      # doctor behält Exit-Code 0
    assert "OpenCode-Kurzaufruf (kann bis zu 120 s dauern)" in r.stdout
    assert re.search(r"OpenCode-Kurzaufruf: OK \(\d+\.\d s\)", r.stdout)


def test_doctor_opencode_ok_with_dot(env):
    """stdout-Zeile 'OK.' (mit Punkt) zählt genauso wie 'OK'."""
    env["FAKE_MODE"] = "dot"
    r = run_doctor(env)
    assert r.returncode == 0
    assert re.search(r"OpenCode-Kurzaufruf: OK \(\d+\.\d s\)", r.stdout)


def test_doctor_package_error(env):
    """Paketfehler: ✗-Zeile beginnt exakt mit '✗ OpenCode-Kurzaufruf: <Ursache>' (kein internes
    'no '-Präfix), Ursache enthält den Hinweis, keine ANSI-Codes in der Ursache."""
    env["FAKE_MODE"] = "pkg"
    r = run_doctor(env)
    assert r.returncode == 0                       # doctor läuft nach einem ✗ weiter
    reasons = crosses(r.stdout)
    assert any("Unsupported package" in line for line in reasons)
    hint = [line for line in reasons if "Provider-Paket fehlt in opencode.jsonc" in line]
    assert hint, f"Hinweis fehlt in: {r.stdout!r}"
    for line in hint:                                # Ursache selbst ist farbfrei
        assert "\x1b" not in line.split("✗", 1)[1].split("\x1b[0m", 1)[-1]
        assert tail_from_cross(line).startswith(
            "✗ OpenCode-Kurzaufruf: Error: Unsupported package for ollama/qwen4_64k:latest:"
            " — Provider-Paket fehlt in opencode.jsonc, install.sh erneut ausführen"
        )


def test_doctor_timeout(env):
    """Timeout (ORCHESTRA_DOCTOR_TIMEOUT=1): endet schnell, meldet keine Antwort + retry-Zeile,
    die ganze Prozessgruppe der Attrappe (inkl. Kindprozess sleep) ist beendet."""
    env["FAKE_MODE"] = "hang"
    env["ORCHESTRA_DOCTOR_TIMEOUT"] = "1"
    t0 = time.monotonic()
    r = run_doctor(env)
    assert time.monotonic() - t0 < 30
    assert r.returncode == 0
    assert "keine Antwort nach 1 s" in r.stdout
    assert "retrying" in r.stdout and "ECONNREFUSED" in r.stdout
    assert any(tail_from_cross(line).startswith(   # exakt '✗ OpenCode-Kurzaufruf: <Ursache>'
        "✗ OpenCode-Kurzaufruf: keine Antwort nach 1 s; letzte stderr-Zeile:"
    ) for line in crosses(r.stdout))
    # Kindprozess (sleep 300) und Attrappe sind nach dem Timeout tot
    time.sleep(0.5)
    for pidfile in ("FAKE_PID_FILE", "FAKE_CHILD_PID_FILE"):
        pid = int(Path(env[pidfile]).read_text().strip())
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_doctor_exit0_without_ok(env):
    """Exit-Code 0, aber keine 'OK'-Zeile → ✗ mit exakter Ursache 'Exit-Code 0'."""
    env["FAKE_MODE"] = "exit0"
    r = run_doctor(env)
    assert r.returncode == 0
    assert any("Exit-Code 0" in line for line in crosses(r.stdout))
    assert any(tail_from_cross(line).startswith("✗ OpenCode-Kurzaufruf: Exit-Code 0")
               for line in crosses(r.stdout))


def test_doctor_wrong_answer(env):
    """Falsche Antwort ('NOT OK' bei Exit 0) → ✗ mit exakt der Antwort als Ursache."""
    env["FAKE_MODE"] = "wrong"
    r = run_doctor(env)
    assert r.returncode == 0
    assert any("NOT OK" in line for line in crosses(r.stdout))
    assert any(tail_from_cross(line).startswith("✗ OpenCode-Kurzaufruf: NOT OK")
               for line in crosses(r.stdout))


def test_doctor_args_contain_standalone_not_auto(env):
    """Der Kurzaufruf enthält --standalone und bewusst kein --auto."""
    env["FAKE_MODE"] = "ok"
    run_doctor(env)
    run_lines = [l for l in Path(env["FAKE_ARGS_LOG"]).read_text().splitlines()
                 if l.startswith("run ")]
    assert len(run_lines) == 1, run_lines
    assert "--standalone" in run_lines[0]
    assert "--auto" not in run_lines[0]
    assert 'Antworte nur mit OK' in run_lines[0]


def test_doctor_removes_temp_dir(env, tmp_path):
    """Der frische Temp-Ordner des Kurzaufrufs wird wieder entfernt (node-compile-cache von npx
    ist fremd und wird nicht mitgezählt)."""
    env["FAKE_MODE"] = "ok"
    run_doctor(env)
    assert list((tmp_path / "tmp").glob("orchestra-doctor-*")) == []


def test_doctor_skips_call_without_opencode(env):
    """Ohne installiertes opencode wird der Kurzaufruf übersprungen (✗ fürs Programm meldet doctor schon)."""
    env["FAKE_MODE"] = "ok"
    Path(env["HOME"], ".local", "bin", "opencode").unlink()   # Attrappe entfernen
    env["PATH"] = "/usr/bin:/bin"   # kein opencode, aber bash/python3/curl/grep vorhanden
    r = run_doctor(env)
    assert r.returncode == 0
    assert "OpenCode-Kurzaufruf" not in r.stdout


def test_doctor_reports_windows_opencode_in_wsl(env, tmp_path):
    """WSL: opencode von einem Windows-Laufwerk → klare ✗-Zeile, kein Kurzaufruf."""
    win_bin = tmp_path / "mnt" / "c" / "npm"
    win_bin.mkdir(parents=True)
    Path(env["HOME"], ".local", "bin", "opencode").rename(win_bin / "opencode")
    env.update({"WSL_DISTRO_NAME": "Ubuntu", "ORCHESTRA_WIN_ROOT": str(tmp_path / "mnt"),
                "PATH": f"/usr/bin:/bin:{win_bin}"})
    r = run_doctor(env)
    assert r.returncode == 0
    assert any(tail_from_cross(line).startswith("✗ opencode ist das Windows-Programm")
               for line in crosses(r.stdout))
    assert "OpenCode-Kurzaufruf" not in r.stdout

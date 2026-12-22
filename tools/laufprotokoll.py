#!/usr/bin/env python3
"""Laufprotokoll (`laeufe.jsonl`) und `orchestra stats`.

Jeder Worker-Versuch wird mit drei Ereignissen protokolliert, die eine gemeinsame `id`
tragen (`orchestra worker` legt sie mit Session, Versuch und Auftragslänge in
`.orchestra/<task>/lauf.json` ab, weil Umgebungsvariablen ein Herdr-Pane nicht erreichen):

- `start`  (run_worker): Zeit, Session, Projekt, Rolle, Task, Versuch, pid — vor dem Start.
- `end`    (run_worker): Dauer, Wartezeit, Komprimierungen, größter Kontext,
  Ausgabe-Token, Status, Grund, Exit-Code, Auftragslänge — nach dem Ende von opencode.
- `result` (run_report): Status der orchestrierten Gesamtwertung (DONE/BLOCKED/FAILED/
  CHECK_FAILED/TIMEOUT) und Abnahme (ok/fehler/keine) — je Versuch genau einmal.
  DONE mit Abnahme `fehler` heißt: Der Worker bessert in einem weiteren Versuch nach.

`orchestra stats [--session ID] [--task NAME] [--json]` führt die Ereignisse je Versuch
zusammen und rechnet die Kennzahlen aus self-improvement.md. `--session` und `--task`
filtern (zusammen als UND, exakter Namensvergleich nach dem Zusammenführen).

Anhängen: eine JSON-Zeile pro Ereignis, ein einziger os.write auf einen O_APPEND-Descriptor
unter exklusiver flock-Sperre (`<state>/laeufe.lock`). Jeder Schreiber hält dasselbe Lock,
der 90-Tage-Cleanup schreibt über eine temporäre Datei und os.replace — dadurch gehen bei
gleichzeitigen Läufen nie Zeilen verloren. Protokollieren darf nie den Worker abbrechen:
alle Fehler hier werden verschluckt (Rückgabe False/0/None).

Nur Python-Standardbibliothek; Linux und macOS.
"""
import fcntl
import glob
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone

MAX_ALT_TAGE = 90            # Protokolleinträge älter als 90 Tage werden beim Start eines Laufs entfernt
LOCK_NAME = "laeufe.lock"    # Sperre für Anhängen und Cleanup (gleiches Lock für alle Schreiber)
LOG_NAME = "laeufe.jsonl"
ABGEBROCHEN = ("CANCELLED", "abgebrochen")


def state_dir():
    """State-Ordner: ORCHESTRA_STATE_DIR oder ~/.local/state/orchestra."""
    return os.environ.get("ORCHESTRA_STATE_DIR") or os.path.expanduser(
        os.path.join("~", ".local", "state", "orchestra"))


def log_path(dir_=None):
    """Pfad der laufenden Protokoll-Datei."""
    return os.path.join(dir_ or state_dir(), LOG_NAME)


def _jetzt_ms():
    return int(time.time() * 1000)


def _iso(zeit_ms):
    """Epochen-ms als ISO-8601 (UTC), für lesbare Ausgaben."""
    try:
        return datetime.fromtimestamp(zeit_ms / 1000.0, tz=timezone.utc).isoformat(timespec="seconds")
    except (OSError, ValueError, OverflowError):
        return None


def _sperre(dir_):
    """Exklusive flock-Sperre öffnen (Datei <dir>/laeufe.lock). Rückgabe: Dateideskriptor.
    Fehlt der Ordner oder ist er nicht schreibbar, wirft os OSError — Aufrufer verschluckt das."""
    os.makedirs(dir_, exist_ok=True)
    fd = os.open(os.path.join(dir_, LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o666)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


# ---------------------------------------------------------------------------
# Anhängen
# ---------------------------------------------------------------------------

def ereignis(event_id, ereignis_art, task, dir_state=None):
    """Gemeinsame Felder eines Ereignisses: id, event, zeit, task. Rolle/Projekt/Session
    ergänzt der Aufrufer (run_worker kennt sie, run_report nicht)."""
    jetzt = _jetzt_ms()
    ev = {"id": event_id, "event": ereignis_art, "task": task,
          "zeit_ms": jetzt, "zeit": _iso(jetzt)}
    return ev


def append(dir_=None, ev=None):
    """Ein Ereignis als JSON-Zeile anhängen. Rückgabe True/False — Fehler (Ordner nicht
    schreibbar, Platte voll) werden verschluckt: das Protokollieren ändert nie das
    Verhalten oder den Exit-Code eines Laufs."""
    try:
        dir_ = dir_ or state_dir()
        fd = _sperre(dir_)
        try:
            zeile = (json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8")
            log_fd = os.open(os.path.join(dir_, LOG_NAME), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
            try:
                os.write(log_fd, zeile)   # ein write unter Sperre: atomar gegen andere Schreiber
            finally:
                os.close(log_fd)
        finally:
            os.close(fd)                  # Schließen löst die Sperre
        return True
    except (OSError, TypeError, ValueError):
        return False


def lies(dir_=None):
    """(Ereignisse, Anzahl beschädigter Zeilen). Datei fehlt oder ist unlesbar → ([], 0).
    Beschädigte Zeilen werden übersprungen und gezählt, sie verhindern die Auswertung nicht."""
    pfad = log_path(dir_)
    ereignisse, korrupt = [], 0
    try:
        with open(pfad, encoding="utf-8", errors="replace") as fh:
            for zeile in fh:
                zeile = zeile.strip()
                if not zeile:
                    continue
                try:
                    ev = json.loads(zeile)
                except ValueError:
                    korrupt += 1
                    continue
                if isinstance(ev, dict):
                    ereignisse.append(ev)
                else:
                    korrupt += 1
    except OSError:
        pass
    return ereignisse, korrupt


def lauf_info(dir_task):
    """Angaben zum Lauf aus `.orchestra/<task>/lauf.json`; fehlt oder kaputt → {}."""
    try:
        with open(os.path.join(dir_task, "lauf.json"), encoding="utf-8") as fh:
            info = json.load(fh)
        return info if isinstance(info, dict) else {}
    except (OSError, ValueError):
        return {}


def schreibe_lauf_info(dir_task):
    """`lauf.json` für einen neuen Lauf anlegen (Aufruf durch `orchestra worker`)."""
    try:
        versuch = max(1, int(os.environ.get("ORCHESTRA_VERSUCH", "1")))
    except ValueError:
        versuch = 1
    try:
        with open(os.path.join(dir_task, "task.md"), encoding="utf-8", errors="replace") as fh:
            zeichen = len(fh.read())
    except OSError:
        zeichen = None
    info = {"id": uuid.uuid4().hex, "session": os.environ.get("CLAUDE_CODE_SESSION_ID") or None,
            "versuch": versuch, "auftrag_zeichen": zeichen,
            "ausgabe": os.environ.get("ORCHESTRA_AUSGABE") or None}
    with open(os.path.join(dir_task, "lauf.json"), "w", encoding="utf-8") as fh:
        json.dump(info, fh)


def aufraeumen(dir_=None, max_alt_tage=MAX_ALT_TAGE, jetzt_ms=None):
    """Einträge älter als max_alt_tage Tage entfernen, ohne gleichzeitig angehängte Zeilen
    zu verlieren: unter derselben exclusiven Sperre wie alle Schreiber gelesen, gefiltert,
    in eine temporäre Datei geschrieben und per os.replace ersetzt. Beschädigte Zeilen bleiben
    liegen (sie haben kein Datum, nach dem sie ausgelert werden könnten).
    Rückgabe: Anzahl entfernter Einträge; bei jedem Fehler 0 (nie ein Abbruch)."""
    try:
        dir_ = dir_ or state_dir()
        cutoff = (jetzt_ms if jetzt_ms is not None else _jetzt_ms()) - max_alt_tage * 86400 * 1000
        fd = _sperre(dir_)
        try:
            pfad = os.path.join(dir_, LOG_NAME)
            try:
                with open(pfad, encoding="utf-8", errors="replace") as fh:
                    zeilen = fh.readlines()
            except OSError:
                return 0
            behalten = []
            for zeile in zeilen:
                stripped = zeile.strip()
                if not stripped:
                    continue
                try:
                    ev = json.loads(stripped)
                except ValueError:
                    behalten.append(zeile)          # ohne Datum nicht alterbar → behalten
                    continue
                zeit = ev.get("zeit_ms") if isinstance(ev, dict) else None
                if isinstance(zeit, (int, float)) and zeit < cutoff:
                    continue                          # zu alt → entfernen
                behalten.append(zeile)
            entfernt = len(zeilen) - len(behalten)
            if entfernt:
                tmp = pfad + f".tmp.{os.getpid()}"
                with open(tmp, "w", encoding="utf-8", errors="replace") as fh:
                    fh.writelines(behalten)
                os.replace(tmp, pfad)                  # atomar: laufende Schreiber öffnen danach den neuen Pfad
            return entfernt
        finally:
            os.close(fd)
    except OSError:
        return 0


# ---------------------------------------------------------------------------
# Zusammenführen zu Versuchen
# ---------------------------------------------------------------------------

def _lebt(pid):
    """Prozess am Leben? (kill -0; PermissionError heißt: lebt, gehört aber einem anderen Nutzer.)"""
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as fh:
            if fh.read().rpartition(")")[2].split()[:1] == ["Z"]:
                return False   # beendet, nur vom Elternprozess noch nicht abgeholt
    except OSError:
        pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def vereinige(ereignisse):
    """Ereignisse je Versuch (id) zusammenführen; Reihenfolge nach Startzeit.

    merged status: result-Status (DONE/BLOCKED/FAILED/CHECK_FAILED/TIMEOUT) wenn vorhanden,
    sonst der End-Status des Aufsichtsprozesses (DONE/BLOCKED/FAILED/abgebrochen),
    sonst Lebenszeichen der pid: `läuft` oder `abgestürzt`."""
    versuche = {}
    for ev in ereignisse:
        if not isinstance(ev, dict):
            continue
        vid = ev.get("id")
        if not isinstance(vid, str) or not vid:
            continue
        v = versuche.setdefault(vid, {"id": vid})
        art = ev.get("event")
        for feld in ("task", "rolle", "projekt", "session", "versuch", "pid",
                     "dauer_s", "wartezeit_s", "komprimierungen", "max_kontext",
                     "ausgabe_token", "auftrag_zeichen", "grund", "exit_code", "zeit_ms"):
            if feld in ev and v.get(feld) is None:
                v[feld] = ev[feld]
        if art == "start":
            v["start_ms"] = ev.get("zeit_ms")
            if "versuch" in ev:
                v["versuch"] = ev["versuch"]
        elif art == "end":
            v["worker_status"] = ev.get("status")
            v["hat_end"] = True
        elif art == "result":
            v["result_status"] = ev.get("status")
            v["abnahme"] = ev.get("abnahme")
            v["hat_result"] = True
    ausgabe = []
    for v in versuche.values():
        pid = v.get("pid")
        if v.get("result_status") is not None:
            status = v["result_status"]
        elif v.get("worker_status") is not None:
            status = v["worker_status"]
        elif isinstance(pid, int) and pid > 0:
            status = "läuft" if _lebt(pid) else "abgestürzt"
        else:
            status = None                      # nicht bestimmbar (wird als „unbekannt" gezeigt)
        v["status"] = status
        ausgabe.append(v)
    ausgabe.sort(key=lambda v: (v.get("start_ms") or 0, v["id"]))
    return ausgabe


# ---------------------------------------------------------------------------
# Kennzahlen
# ---------------------------------------------------------------------------

def _quote(zaehler, nenner):
    """Anteil als (wert, zaehler, nenner); ohne Nenner nicht messbar (nie 0)."""
    return {"wert": (zaehler / nenner) if nenner else None, "zaehler": zaehler, "nenner": nenner}


def _master_log_finden(session_id):
    """Claude-Protokoll der Master-Session. Der Projektordner im Pfad ist der Startordner des
    Masters, nicht unbedingt der des Tasks, deshalb überall nach der Session-ID suchen."""
    if not session_id:
        return None
    muster = os.path.join(os.path.expanduser("~"), ".claude", "projects", "*", glob.escape(session_id) + ".jsonl")
    treffer = glob.glob(muster)
    return treffer[0] if treffer else None


def kennzahlen(alle, master_log=None, task_filter=None):
    """Die Kennzahlen aus self-improvement.md — nur die hier messbaren.
    Nicht Messbares ist None (JSON: null), nie 0.

    task_filter: mit `--task` ist `master_token_je_auftrag` immer nicht messbar —
    die gelesenen Token gehören der ganzen Session und lassen sich keinem einzelnen
    Task zuordnen (auch nicht bei gleichzeitigen --session-Filter)."""
    # Bewusst abgebrochene Läufe sagen nichts über die Qualität aus und zählen in keiner Quote.
    versuche = [v for v in alle if v.get("status") not in ABGEBROCHEN]
    beendet = [v for v in versuche if v.get("status") != "läuft"]
    # Erste Versuche mit Ergebnis; DONE ohne Abnahme-Befehl sagt nichts über die Abnahme aus.
    erste = [v for v in versuche if v.get("versuch") == 1 and v.get("result_status")
             and not (v["result_status"] == "DONE" and v.get("abnahme") not in ("ok", "fehler"))]
    erste_versuch = _quote(sum(1 for v in erste if v["result_status"] == "DONE" and v.get("abnahme") == "ok"),
                           len(erste))
    blockiert = sum(1 for v in beendet if v.get("grund") == "komprimierungsgrenze")
    blockierungs_anteil = _quote(blockiert, len(beendet))
    # Verloren: beendet ohne verwertbares Ergebnis. Wird nachgebessert (DONE, Abnahme fehler), baut der
    # nächste Versuch darauf auf, das zählt nicht als verloren.
    ohne_done = [v for v in beendet if v.get("status") != "DONE"]
    dauern = [v["dauer_s"] for v in ohne_done if isinstance(v.get("dauer_s"), (int, float))]
    messbar = bool(beendet) and (not ohne_done or bool(dauern))
    verlorene = {"wert": sum(dauern) if messbar else None,
                 "laeufe": len(ohne_done), "ohne_dauer": len(ohne_done) - len(dauern)}
    # Gelesene Token der ganzen Session durch die abgeschlossenen Aufträge. Zeitfenster je Auftrag
    # würden sich bei gleichzeitigen Aufträgen überlappen und doppelt zählen.
    master = {"wert": None, "abgeschlossene_auftraege": 0,
              "grund": "nur mit --session und vorhandenem Claude-Protokoll"}
    if task_filter is not None:
        # Session-Token sind einer Session zugeordnet, nicht einem Task → nie messbar,
        # auch wenn ein Claude-Protokoll vorhanden ist.
        master["grund"] = ("Task-Filter: die Token der ganzen Session lassen sich "
                           "keinem einzelnen Task zuordnen")
    elif master_log:
        fertig = {(v.get("projekt"), v.get("task")) for v in versuche
                  if v.get("status") == "DONE" and v.get("abnahme") != "fehler"}
        try:
            from bench_suite import _claude_log_stats
            gelesen = _claude_log_stats(master_log, 0, float("inf"))
        except (ImportError, OSError):
            gelesen = None
        if not fertig:
            master["grund"] = "kein abgeschlossener Auftrag"
        elif gelesen and gelesen["calls"]:
            gesamt = gelesen["new"] + gelesen["cache_read"]
            master = {"wert": gesamt / len(fertig), "abgeschlossene_auftraege": len(fertig),
                      "token_gesamt": gesamt, "grund": None}
    return {"versuche": len(alle),
            "erster_versuch_abgenommen": erste_versuch,
            "blockiert_wegen_komprimierungsgrenze": blockierungs_anteil,
            "verlorene_worker_zeit": verlorene,
            "master_token_je_auftrag": master}


# ---------------------------------------------------------------------------
# `orchestra stats`
# ---------------------------------------------------------------------------

def _fmt(wert, einheit=""):
    """Anzeige eines Werts oder „nicht messbar"."""
    if wert is None:
        return "nicht messbar"
    if isinstance(wert, float):
        return f"{wert:.1f}{einheit}"
    return f"{wert}{einheit}"


def _prozent(quote):
    """„3 von 5 (60 %)“ oder „nicht messbar“."""
    if quote["nenner"] == 0:
        return "nicht messbar"
    return f"{quote['zaehler']} von {quote['nenner']} ({quote['wert'] * 100:.0f} %)"


def stats(argv):
    """`orchestra stats [--session ID] [--task NAME] [--json]` — Liste der Läufe und
    Kennzahlen. `--task` filtert exakt auf den Task-Namen (nach dem Zusammenführen zu
    Versuchen); mit `--session` gilt beides zusammen als UND."""
    session_filter = None
    task_filter = None
    als_json = False
    usage = "usage: orchestra stats [--session ID] [--task NAME] [--json]"
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--session" and i + 1 < len(argv):
            session_filter = argv[i + 1]; i += 2
        elif arg == "--task" and i + 1 < len(argv) and not argv[i + 1].startswith("-"):
            task_filter = argv[i + 1]; i += 2
        elif arg == "--json":
            als_json = True; i += 1
        else:
            if arg == "--task":
                print("stats: --task erwartet einen Wert (Name des Tasks)", file=sys.stderr)
            else:
                print(f"stats: unbekannte Option: {arg}", file=sys.stderr)
            print(usage, file=sys.stderr)
            return 2
    dir_ = state_dir()
    ereignisse, korrupt = lies(dir_)
    versuche = vereinige(ereignisse)
    if task_filter is not None:
        # exakter Namensvergleich, kein Teiltreffer; ohne Projektfilter: derselbe
        # Task-Name in mehreren Projekten zeigt alle Treffer
        versuche = [v for v in versuche if v.get("task") == task_filter]
    if session_filter is not None:
        versuche = [v for v in versuche if v.get("session") == session_filter]
    session_ids = sorted({v["session"] for v in versuche if v.get("session")})
    master_log = _master_log_finden(session_filter)
    kennz = kennzahlen(versuche, master_log, task_filter)

    if als_json:
        print(json.dumps({"protokoll": log_path(dir_), "versuche": versuche,
                          "korrupte_zeilen": korrupt, "kennzahlen": kennz}, ensure_ascii=False))
        return 0

    print(f"Laufprotokoll: {log_path(dir_)}  ({len(versuche)} Versuche, "
          f"{korrupt} beschädigte Zeilen übersprungen)")
    if not versuche:
        print("(keine Läufe aufgezeichnet)")
    for v in versuche:
        zeit = v.get("zeit") or (v.get("start_ms") and _iso(v["start_ms"]) or "–")
        session = (v.get("session") or "–")
        session = session if len(session) <= 12 else session[:12] + "…"
        abnahme = v.get("abnahme") or "keine"
        dauer = _fmt(v.get("dauer_s"), " s")
        print(f"{zeit}  {v.get('task') or '–'}  Versuch {v.get('versuch') or '–'}  "
              f"{v.get('status') or 'unbekannt'}{' (' + v['grund'] + ')' if v.get('grund') else ''}  Dauer {dauer}  Abnahme {abnahme}  "
              f"Session {session}")
    print("Kennzahlen:")
    print(f"  Anteil beim ersten Versuch abgenommen: {_prozent(kennz['erster_versuch_abgenommen'])}")
    print(f"  Anteil BLOCKED wegen Komprimierungsgrenze: "
          f"{_prozent(kennz['blockiert_wegen_komprimierungsgrenze'])}")
    vwz = kennz["verlorene_worker_zeit"]
    if vwz["wert"] is None:
        print("  Verlorene Worker-Zeit: nicht messbar")
    else:
        zusatz = f" ({vwz['ohne_dauer']} ohne Dauerangabe)" if vwz["ohne_dauer"] else ""
        print(f"  Verlorene Worker-Zeit: {_fmt(vwz['wert'], ' s')} "
              f"({vwz['laeufe']} Läufe ohne DONE){zusatz}")
    mt = kennz["master_token_je_auftrag"]
    if mt["wert"] is None:
        print(f"  Vom Master gelesene Token je abgeschlossenem Auftrag: nicht messbar ({mt['grund']})")
    else:
        print(f"  Vom Master gelesene Token je abgeschlossenem Auftrag: {mt['wert']:.0f} "
              f"({mt['abgeschlossene_auftraege']} abgeschlossene Aufträge, "
              f"insgesamt {mt['token_gesamt']})")
    if task_filter is not None and not versuche:
        in_session = f" in der Session {session_filter}" if session_filter else ""
        print(f"(kein Lauf des Tasks {task_filter}{in_session})", file=sys.stderr)
    elif session_filter and not session_ids:
        print(f"(keine Läufe der Session {session_filter})", file=sys.stderr)
    return 0


def main(argv):
    if len(argv) >= 2 and argv[1] == "stats":
        return stats(argv[2:])
    if len(argv) == 3 and argv[1] == "lauf-info":   # intern, von `orchestra worker`
        schreibe_lauf_info(argv[2])
        return 0
    print("usage: laufprotokoll.py stats [--session ID] [--task NAME] [--json]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
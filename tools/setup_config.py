#!/usr/bin/env python3
"""Einrichtung der Orchestra-Nutzerkonfiguration (`orchestra init`).

`orchestra init [--yes] [--profil klein|mittel|groß]` stellt höchstens fünf Fragen (je eine mit
Vorschlag; Enter übernimmt den Vorschlag) und schreibt ~/.config/orchestra/config.toml:
Ollama-Adresse, Worker-Modell, Memory-Adresse oder none, Such-Adresse oder none, Betriebsart.

Die Vorschläge kommen aus der Erkennung: vorhandene Einstellungen (konfig.lade()), erreichbare
Dienste, Modelle auf dem Ollama-Server (/api/tags), num_ctx der Modellvariante (/api/show),
Grafikspeicher über nvidia-smi (nur wenn der Ollama-Server auf diesem Rechner läuft) und Herdr
im PATH. Ohne Terminal (stdin kein TTY) oder mit --yes werden keine Fragen gestellt.

Profile setzen nur den Kontext und wählen ein passendes vorhandenes Modell:
    klein 32768 — nicht gemessen;  mittel 65536 — gemessen (Grafikkarte mit 24 GB);
    groß 131072 — nicht gemessen.
Gibt es für das Profil keine Variante mit passendem num_ctx, bricht das Werkzeug ab, schreibt
nichts und nennt den Befehl, mit dem sich die Variante anlegen lässt.

Nur Python-Standardbibliothek; aus tools/orch_config.py werden importiert:
SCHEMA, lade, nutzer_config_pfad, _ollama_request, _num_ctx_der_variante.
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

from orch_config import ENV_FILE, USER_CONFIG, SCHEMA, load_config, user_config_path, _ollama_request, _num_ctx_of_variant

TIME_LIMIT = 3.0  # Sekunden je Dienste-Abfrage
STANDARD_OLLAMA = "http://127.0.0.1:11434"

# Profil → Kontextgröße. Nur "mittel" ist gemessen (Grafikkarte mit 24 GB); klein und groß
# werden in Ausgabe und Hilfe als "nicht gemessen" bezeichnet.
PROFILE_CONTEXT = {"klein": 32768, "mittel": 65536, "groß": 131072}
PROFILE_ALIAS = {"klein": "klein", "mittel": "mittel", "gross": "groß", "groß": "groß"}
MODES = ("sparsam", "ausgewogen", "schnell")
MODE_EXPLANATIONS = {
    "sparsam": "schont das Kontingent, der Master wartet auf die Worker",
    "ausgewogen": "der Master nutzt Wartezeiten, mit Budget",
    "schnell": "der Master übernimmt, was andere Schritte aufhält, und verbraucht mehr",
}

# Kurze deutsche Beschreibung je Schlüssel (für Kommentare in der erzeugten Datei).
DESCRIPTION = {
    "master.backend": "Backend, das den Master steuert",
    "master.model": "Modell des Masters",
    "master.budget_tokens": "Neue Token, die der Master je Auftrag liest (Startwert, noch nicht gemessen)",
    "master.max_output": "Zeichen je Befehlsausgabe des Masters (Startwert, noch nicht gemessen)",
    "master.mode": "Betriebsart des Masters: sparsam, ausgewogen oder schnell",
    "workers.max_parallel": "Anzahl parallel laufender Worker",
    "workers.model": "Modell der Worker",
    "workers.context": "Kontextfenster der Worker; muss zu num_ctx der gewählten Variante passen",
    "workers.max_compactions": "Maximale Zahl Komprimierungen je Worker",
    "workers.timeout_minutes": "Zeitlimit je Worker in Minuten",
    "workers.roles.coder.model": "Modell der Rolle coder; ohne Eintrag erbt sie workers.model",
    "workers.roles.worker.model": "Modell der Rolle worker; ohne Eintrag erbt sie workers.model",
    "workers.roles.researcher.model": "Modell der Rolle researcher; ohne Eintrag erbt sie workers.model",
    "services.ollama": "Adresse des Ollama-Servers",
    "services.memory": "Adresse des Memory-Dienstes oder \"none\"",
    "services.search": "Adresse der Websuche oder \"none\"",
    "ui.herdr": "Herdr-Nutzung: auto (zur Laufzeit prüfen) oder none",
}


# ---------------------------------------------------------------------------
# austauschbare Bausteine (Tests ersetzen sie)
# ---------------------------------------------------------------------------

def is_tty():
    """True, wenn stdin ein Terminal ist (dann dürfen Fragen gestellt werden)."""
    isatty = getattr(sys.stdin, "isatty", None)
    try:
        return bool(isatty()) if callable(isatty) else False
    except (OSError, ValueError):
        return False


def read_input(text):
    """Fragt `text` am Terminal ab; gibt den gestrippten Text oder None (Enter/EOF) zurück."""
    try:
        answer = input(text)
    except EOFError:
        return None
    answer = answer.strip()
    return answer or None


def graphics_memory_mib():
    """Gesamter Grafikspeicher in MiB über nvidia-smi; None, wenn der Befehl fehlt oder Unsinn liefert."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=TIME_LIMIT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    values = []
    for line in result.stdout.splitlines():
        field_name = line.strip()
        if field_name.isdigit():
            values.append(int(field_name))
    return sum(values) if values else None


def herdr_on_path():
    return shutil.which("herdr") is not None


# ---------------------------------------------------------------------------
# Erkennung
# ---------------------------------------------------------------------------

class Detection:
    """Ergebnis der Erkennung: was erreichbar ist und welche Vorschläge daraus folgen."""

    def __init__(self):
        self.ollama_base = STANDARD_OLLAMA   # besserer Vorschlag für die Ollama-Adresse
        self.ollama_reachable = False
        self.model_names = []                     # Namen von /api/tags
        self.variants = []                   # [(modellname, num_ctx oder None)]
        self.memory_suggestion = "none"
        self.search_suggestion = "none"
        self.herdr = False
        self.graphics_mib = None                # nur gesetzt, wenn der Ollama-Server lokal läuft
        self.server_is_local = False
        self.messages = []                   # deutschsprachige Hinweise zur Erkennung


def _address_is_local(base):
    """True, wenn die Adresse auf diesen Rechner zeigt (nicht auf einen anderen Rechner)."""
    try:
        host = urllib.parse.urlparse(base).hostname or ""
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1", "")


def _reachable(address, time_limit=TIME_LIMIT):
    """Ob unter der Adresse ein Dienst antwortet. Ein HTTP-Fehler (405 etc.) zählt als erreichbar."""
    try:
        with urllib.request.urlopen(urllib.request.Request(address), timeout=time_limit):
            return True
    except urllib.error.HTTPError:
        return True  # Der Server lebt, wenn auch die Anfrage falsch war.
    except (urllib.error.URLError, OSError, ValueError):
        return False


def detect(old_values, time_limit=TIME_LIMIT):
    """Vorschläge und Hinweise aus vorhandenen Einstellungen und erreichbaren Diensten sammeln."""
    detected = Detection()
    base = old_values.get("services.ollama")
    if isinstance(base, str) and base.startswith(("http://", "https://")):
        detected.ollama_base = base
    detected.server_is_local = _address_is_local(detected.ollama_base)

    # Ollama-Server: Modelleliste (/api/tags) und num_ctx je Variante (/api/show).
    # Der lokale Grafikspeicher zählt nur, wenn der Ollama-Server auf diesem Rechner läuft.
    if detected.server_is_local:
        detected.graphics_mib = graphics_memory_mib()
    if detected.graphics_mib is None and detected.server_is_local:
        detected.messages.append("Grafikspeicher: unbekannt (nvidia-smi fehlt oder nicht ausgewertet).")
    try:
        tags = _ollama_request(detected.ollama_base, "/api/tags", None, time_limit)
        detected.model_names = [m.get("name") for m in tags.get("models", []) if isinstance(m, dict) and m.get("name")]
        detected.ollama_reachable = True
    except (urllib.error.URLError, OSError, ValueError) as exc:
        detected.messages.append(
            f"Ollama unter {detected.ollama_base} nicht erreichbar ({exc}); "
            f"bisherige Adresse und bisheriges Modell ({old_values.get('workers.model')}) werden behalten.")

    if detected.ollama_reachable:
        for name in detected.model_names:
            try:
                show = _ollama_request(detected.ollama_base, "/api/show", {"name": name}, time_limit)
                detected.variants.append((name, _num_ctx_of_variant(show)))
            except (urllib.error.URLError, OSError, ValueError) as exc:
                detected.messages.append(f"Ollama {detected.ollama_base}: num_ctx für {name!r} nicht abfragbar ({exc}).")
                detected.variants.append((name, None))

    # Memory und Suche: bisherige Adresse nur als Vorschlag, wenn erreichbar; sonst "none"
    for key_names, field_name in (("services.memory", "memory_suggestion"), ("services.search", "search_suggestion")):
        value = old_values.get(key_names)
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            if _reachable(value, time_limit):
                setattr(detected, field_name, value)
            else:
                setattr(detected, field_name, "none")
                detected.messages.append(f"{key_names}: Dienst unter {value} nicht erreichbar; Vorschlag: \"none\".")
        else:
            setattr(detected, field_name, "none")

    detected.herdr = herdr_on_path()
    if not detected.server_is_local:
        detected.messages.append(
            "Der Ollama-Server zeigt nicht auf diesen Rechner; der lokale Grafikspeicher "
            "sagt darüber nichts aus und wird nicht als Grundlage genannt.")
    return detected


# ---------------------------------------------------------------------------
# TOML erzeugen
# ---------------------------------------------------------------------------

def _toml_value(value):
    """TOML-Darstellung eines Werts. Strings als JSON-escaped basic string (gleiches Muster wie orch_config.py)."""
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def render_toml(values, profile, target):
    """Text der Nutzer-config.toml: alle Schlüssel, deutscher Kommentar, Standardwerte auskommentiert."""
    measured = "gemessen (Grafikkarte mit 24 GB)" if profile == "mittel" else "nicht gemessen"
    header = [
        "# Orchestra — Nutzer-Konfiguration.",
        f"# Erzeugt von `orchestra init` am {datetime.date.today().isoformat()} "
        f"(Profil: {profile}, Kontext {target} — {measured}).",
        "# Aktiv gesetzte Werte weichen vom Standard ab; Standardwerte stehen auskommentiert da.",
    ]
    lines = list(header)
    section = None
    for name in SCHEMA:
        group, _, short = name.rpartition(".")
        standard, value = SCHEMA[name].standard, values.get(name)
        if group != section:
            section = group
            lines += ["", f"[{group}]"]
        lines.append(f"# {DESCRIPTION.get(name, name)}")
        if standard is None and value is None:
            lines.append(f"# {short} = {_toml_value(SCHEMA['workers.model'].standard)}")
        elif value == standard:
            lines.append(f"# {short} = {_toml_value(standard)}")
        else:
            lines.append(f"{short} = {_toml_value(value)}")
    lines.append("")
    return "\n".join(lines)


def write_config(path, text):
    """Text nach pfad schreiben; die bisherige Datei bleibt als .bak-<n> liegen, ohne ältere zu überschreiben.

    Rückgabe: Pfad der Sicherung oder None (Datei neu angelegt oder Inhalt unverändert).
    """
    backup = None
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            if fh.read() == text:
                return None  # nichts zu tun
        n = 1
        while os.path.exists(f"{path}.bak-{n}"):
            n += 1
        backup = f"{path}.bak-{n}"
        os.replace(path, backup)
    else:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(path + ".new", path)
    return backup


# ---------------------------------------------------------------------------
# Kommandozeile
# ---------------------------------------------------------------------------

def _use():
    usage = [
        "usage: orchestra init [--yes] [--profil klein|mittel|groß]",
        "",
        "Schreibt die Nutzer-Konfiguration (Pfad: nutzer_config_pfad(), meist",
        "~/.config/orchestra/config.toml) und fragt höchstens fünf Dinge mit Vorschlag:",
        "Ollama-Adresse, Worker-Modell, Memory-Adresse oder none, Such-Adresse oder none,",
        "Betriebsart. Enter übernimmt immer den vorgeschlagenen Wert.",
        "",
        "  --yes                 keine Fragen, alle Vorschläge übernehmen (auch ohne Terminal)",
        "  --profil klein        Kontext 32768 — nicht gemessen",
        "            mittel      Kontext 65536 — gemessen (Grafikkarte mit 24 GB) [Standard]",
        "            groß        Kontext 131072 — nicht gemessen",
        "",
        "Ohne Terminal werden keine Fragen gestellt; eine vorhandene config.toml wird",
        "nur mit --yes ersetzt (Sicherung als .bak-<n>).",
    ]
    print("\n".join(usage), file=sys.stderr)


def _parse(argv):
    """Kommandozeile auswerten. Rückgabe (yes, profil); ValueError bei unbekannten Argumenten."""
    yes = False
    profile = "mittel"
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--yes":
            yes = True
        elif arg == "--profil":
            i += 1
            if i >= len(argv):
                raise ValueError("--profil erwartet einen Wert (klein|mittel|groß)")
            profile = PROFILE_ALIAS.get(argv[i])
            if profile is None:
                raise ValueError(f"unbekanntes Profil {argv[i]!r}; erlaubt: klein, mittel, groß")
        elif arg.startswith("--profil="):
            profile = PROFILE_ALIAS.get(arg[len("--profil="):])
            if profile is None:
                raise ValueError(f"unbekanntes Profil {arg[len('--profil='):]!r}; erlaubt: klein, mittel, groß")
        elif arg in ("--hilfe", "--help", "-h"):
            raise SystemExit(0)
        else:
            raise ValueError(f"unbekanntes Argument {arg!r}")
        i += 1
    return yes, profile


def _ask_suggestion(text, suggestion):
    """Eine Frage mit Vorschlag stellen; Enter/leere Antwort übernimmt den Vorschlag."""
    answer = read_input(f"{text} [Vorschlag: {suggestion}]: ")
    return suggestion if answer is None else answer


def _check_address_input(answer, suggestion, allow_none=False):
    """Eingabe prüfen: gültig übernehmen, sonst mit Hinweis den Vorschlag nehmen."""
    if answer is None:
        return suggestion
    ok = answer.startswith(("http://", "https://")) or (allow_none and answer == "none")
    if ok:
        return answer
    print(f"Hinweis: {answer!r} ist keine gültige Adresse; Vorschlag {suggestion!r} übernommen.", file=sys.stderr)
    return suggestion


def main(argv=None, env=None):
    """Kommandozeile: orchestra init [--yes] [--profil klein|mittel|groß]. Rückgabe: Exit-Code."""
    argv = sys.argv[1:] if argv is None else list(argv)
    env = os.environ if env is None else env
    try:
        yes, profile = _parse(argv)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        _use()
        return 1
    except SystemExit:
        _use()
        return 0

    try:
        return _setup(yes, profile, env)
    except KeyboardInterrupt:
        print("Abgebrochen — nichts geändert.", file=sys.stderr)
        return 130


def _setup(yes, profile, env):
    target = PROFILE_CONTEXT[profile]
    old = load_config(project=None, env=env)
    question_list = is_tty() and not yes

    # Vorhandene Datei ersetzen? Vorher fragen, damit bei „Nein" keine Frage gestellt wird.
    # Im Terminal nachfragen (Vorgabe nein), ohne Terminal nur mit --yes.
    path = user_config_path(env)
    if os.path.exists(path):
        if not yes:
            if not is_tty():
                print(f"ERROR: {path} existiert bereits; ersetzen nur mit --yes.", file=sys.stderr)
                return 1
            answer = read_input(f"{path} existiert bereits. Ersetzen? [Nein/ja]: ")
            if answer is None or answer.lower() not in ("j", "ja", "yes", "y"):
                print("Unverändert gelassen — nichts geschrieben.")
                return 0

    # Ollama-Adresse zuerst: Modelle und Kontext müssen vom gewählten Server kommen.
    if question_list:
        so_far = old.values["services.ollama"]
        old.values["services.ollama"] = _check_address_input(_ask_suggestion("Ollama-Adresse", so_far), so_far)

    detected = detect(old.values)

    # Erkennung zusammenfassen
    if detected.ollama_reachable:
        print(f"Ollama erreichbar unter {detected.ollama_base}; Modelle: {', '.join(detected.model_names) or '(keine)'}.")
    for message in detected.messages:
        print(f"Hinweis: {message}")
    if detected.server_is_local:
        graphics = f"{detected.graphics_mib} MiB" if detected.graphics_mib is not None else "unknown"
        print(f"Grafikspeicher (dieser Rechner): {graphics}.")
    print(f"Herdr im PATH: {'ja' if detected.herdr else 'nein'}.")
    measured = "gemessen (Grafikkarte mit 24 GB)" if profile == "mittel" else "nicht gemessen"
    print(f"Profil {profile}: Kontext {target} — {measured}.")

    # Worker-Modell und Kontext bestimmen
    model = old.values["workers.model"]  # bisheriges Modell als Vorschlag/Fallback
    context = target
    if detected.ollama_reachable:
        matching = [name for name, ctx in detected.variants if ctx == target]
        if not matching:
            _report_no_variant(detected, profile, target, old.values)
            return 1
        if model.removeprefix("ollama/") not in matching:   # ein passendes bisheriges Modell behalten
            model = f"ollama/{matching[0]}"
        suggestion_model = model
    else:
        suggestion_model = model
        print("Ollama nicht erreichbar: bisheriges Modell wird behalten; num_ctx der Variante "
              "konnte nicht geprüft werden.")

    # Worker-Modell: wenn der Nutzer ein Modell tippt, dessen num_ctx != Profil-Kontext,
    # wird der Kontext an die Variante angepasst (Invarianten der erzeugten Datei wahren).
    if question_list:
        user_input = _ask_suggestion("Modell der Worker (ollama/<name>)", suggestion_model)
        if user_input:
            model = user_input if "/" in user_input else f"ollama/{user_input}"
            if detected.ollama_reachable and model.startswith("ollama/"):
                short = model[len("ollama/"):]
                ctx = _num_ctx_from_variant(detected, short)
                if ctx is not None and ctx != target:
                    context = ctx
                    print(f"Hinweis: Kontext auf num_ctx={ctx} der Variante {short!r} angepasst.")
    workers_model_final = model

    # Memory und Suche
    memory = detected.memory_suggestion
    search_url = detected.search_suggestion
    if question_list:
        memory = _check_address_input(_ask_suggestion('Memory-Adresse oder "none"', memory), memory, allow_none=True)
        search_url = _check_address_input(_ask_suggestion('Such-Adresse oder "none"', search_url), search_url, allow_none=True)

    # Betriebsart
    mode = old.values["master.mode"]
    if not (isinstance(mode, str) and mode in MODES):
        mode = "ausgewogen"
    if question_list:
        options = ", ".join(f"{m} ({MODE_EXPLANATIONS[m]})" for m in MODES)
        user_input = _ask_suggestion(f"Betriebsart — {options}", mode)
        if user_input in MODES:
            mode = user_input
        elif user_input is not None:
            print(f"Hinweis: {user_input!r} ist keine Betriebsart ({', '.join(MODES)}); Vorschlag {mode!r} übernommen.",
                  file=sys.stderr)

    # ui.herdr: "none" nur als aktive Abweichung, wenn Herdr nicht im PATH ist.
    herdr = "none" if not detected.herdr else "auto"

    # Eigene Einstellungen aus config.toml und orchestra.env bleiben, soweit die Einrichtung sie nicht neu bestimmt.
    values = {name: old.values[name] if old.origin[name] in (USER_CONFIG, ENV_FILE) else sch.standard
             for name, sch in SCHEMA.items()}
    values.update({
        "services.ollama": detected.ollama_base,
        "workers.model": workers_model_final,
        "workers.context": context,
        "services.memory": memory,
        "services.search": search_url,
        "master.mode": mode,
        "ui.herdr": herdr,
    })

    text = render_toml(values, profile, target)
    backup = write_config(path, text)

    # Erzeugte Datei muss von konfig.lade() ohne Fehler lesbar sein.
    after_mtime = load_config(project=None, env=env)
    errors = [m["text"] for m in after_mtime.errors]
    if errors:
        for error_text in errors:
            print(f"ERROR: {error_text}", file=sys.stderr)
        print(f"{path} wurde geschrieben, ist aber fehlerhaft — siehe oben.", file=sys.stderr)
        return 1

    print(f"Konfiguration geschrieben: {path}")
    if backup:
        print(f"Vorherige Fassung gesichert als: {backup}")
    print("Nächste Schritte:")
    print("  orchestra config check")
    print("  orchestra config apply")
    return 0


def _num_ctx_from_variant(detected, short):
    """num_ctx einer Modellvariante aus der Erkennung; None, wenn unbekannt/nicht auf dem Server."""
    for name, ctx in detected.variants:
        if name == short or (":" not in short and name == f"{short}:latest"):
            return ctx
    return None


def _report_no_variant(detected, profile, target, old_values):
    """Abbrechen, wenn es für das Profil keine Variante mit passendem num_ctx gibt; Befehl nennen."""
    base_dir = str(old_values.get("workers.model") or "qwen4:latest")
    if base_dir.startswith("ollama/"):
        base_dir = base_dir[len("ollama/"):]
    base_without_tag = base_dir.split(":")[0]
    new = f"{base_without_tag}-ctx{target}"
    print(f"ERROR: Auf {detected.ollama_base} gibt es keine Variante mit num_ctx={target} "
          f"(Profil {profile}); nichts geschrieben.", file=sys.stderr)
    print("So legst du eine an:", file=sys.stderr)
    print(f"  printf 'FROM {base_dir}\\nPARAMETER num_ctx {target}\\n' > Modelfile "
          f"&& ollama create {new} -f Modelfile", file=sys.stderr)
    print(f"Danach orchestra init erneut aufrufen; die neue Variante {new!r} steht dann als Vorschlag bereit.",
          file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
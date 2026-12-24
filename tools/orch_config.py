#!/usr/bin/env python3
"""Zentrale Konfiguration für die Agent-Orchestrierung (ohne Anbindung — Auftrag t4a-konfig).

Ein einziger Ort für alle Bedien-Parameter: Anzahl der Worker, Modelle für Master und Worker,
Kontextgröße, Komprimierungsgrenzen, Dienste-Adressen und UI-Schalter. Andere Werkzeuge
importieren dieses Modul und rufen `lade(projekt=None, env=None)` auf.

Schlüssel (geflacht mit Punkten) und Standardwerte:
    master.backend            = "claude-code"
    master.model              = "default"
    master.mode               = "ausgewogen"   (sparsam | ausgewogen | schnell)
    master.budget_tokens      = 30000    (neue Token, die der Master in der Betriebsart ausgewogen je Auftrag liest)
    master.max_output         = 12000    (Zeichen je Befehlsausgabe des Masters)
    workers.max_parallel      = 1
    workers.model             = "ollama/qwen4_64k:latest"
    workers.context           = 65536
    workers.max_compactions   = 3
    workers.timeout_minutes   = 60
    workers.roles.<coder|worker|researcher>.model   (nur Abweichungen; sonst wie workers.model)
    services.ollama           = "http://127.0.0.1:11434"
    services.memory           = "http://127.0.0.1:8000/mcp/"   (auch "none")
    services.search           = "http://127.0.0.1:8888"          (auch "none")
    ui.herdr                 = "auto"          (auto | none)

Reihenfolge der Quellen, das Spätere gewinnt:
    1. Standardwerte
    2. ~/.config/orchestra/orchestra.env   (Pfad auch über ORCHESTRA_ENV; wird nur als Text
       gelesen — KEY=WERT, Kommentare, optionale Anführungszeichen — nie ausgeführt, nie geändert)
    3. ~/.config/orchestra/config.toml     (Pfad auch über ORCHESTRA_CONFIG; braucht Python 3.11/tomllib)
    4. <projekt>/.orchestra/config.toml    (darf NUR master.mode, workers.max_compactions und
       workers.timeout_minutes setzen; alles andere wird ignoriert und gemeldet, damit ein
       fremdes Repository weder Adressen noch Modelle umleiten kann)
    5. Umgebungsvariablen: ORCHESTRA_MAX_WORKERS, ORCHESTRA_MAX_COMPACTIONS, ORCHESTRA_OLLAMA_URL,
       ORCHESTRA_MEMORY_URL, SEARXNG_URL (gesetzt, aber leer = "none").

Kommandozeile:
    orch_config.py show                 jeder Schlüssel mit Wert und Herkunft
    orch_config.py check                Meldungen; Exit 1 bei Fehlern, sonst 0 (inkl. Ollama-Prüfung)
    orch_config.py apply                erzeugt ~/.config/opencode/opencode.jsonc aus Vorlage und Konfiguration
    orch_config.py get <schlüssel>      nur der Wert (für bin/orchestra); Exit 1 bei Fehler/unbekannt

Nur Python-Standardbibliothek.
"""
import dataclasses
import difflib
import json
import os
import sys
import urllib.error
import urllib.request

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11: ohne config.toml funktioniert alles trotzdem
    tomllib = None

STANDARD = "standard"
ENV_FILE = "orchestra.env"
USER_CONFIG = "nutzer-config"
PROJECT_CONFIG = "projekt-config"
ENVIRONMENT = "environment"
INHERITED = "geerbt"

# Schlüssel, die eine Projektdatei <projekt>/.orchestra/config.toml überhaupt setzen darf.
PROJECT_ALLOWED = ("master.mode", "workers.max_compactions", "workers.timeout_minutes")

# Umgebungsvariablen (bzw. Namen in orchestra.env) auf Config-Schlüssel.
ENVIRONMENT_TO_KEYS = {
    "ORCHESTRA_MAX_WORKERS": "workers.max_parallel",
    "ORCHESTRA_MAX_COMPACTIONS": "workers.max_compactions",
    "ORCHESTRA_OLLAMA_URL": "services.ollama",
    "ORCHESTRA_MEMORY_URL": "services.memory",
    "SEARXNG_URL": "services.search",
}

ROLES = ("coder", "worker", "researcher")


@dataclasses.dataclass(frozen=True)
class Key:
    """Beschreibung eines Konfigurationsschlüssels."""

    kind: str                      # "text" | "zahl" | "aufzaehlung" | "dienst"
    standard: object               # Standardwert (None = nur Abweichung, erbt von workers.model)
    allowed_names: tuple = ()          # für typ "aufzaehlung"
    min: object = None             # für typ "zahl": kleinster erlaubter Wert
    allow_none: bool = False    # für typ "dienst": auch "none" zulässig


SCHEMA = {
    "master.backend": Key("text", "claude-code"),
    "master.model": Key("text", "default"),
    "master.mode": Key("aufzaehlung", "ausgewogen", allowed_names=("sparsam", "ausgewogen", "schnell")),
    # Startwerte, noch nicht gemessen: neue Token des Masters je Auftrag, Zeichen je Befehlsausgabe
    "master.budget_tokens": Key("zahl", 30000, min=1),
    "master.max_output": Key("zahl", 12000, min=1000),
    "workers.max_parallel": Key("zahl", 1, min=1),
    "workers.model": Key("text", "ollama/qwen4_64k:latest"),
    "workers.context": Key("zahl", 65536, min=1),
    "workers.max_compactions": Key("zahl", 3, min=0),
    "workers.timeout_minutes": Key("zahl", 60, min=1),
    "workers.roles.coder.model": Key("text", None),
    "workers.roles.worker.model": Key("text", None),
    "workers.roles.researcher.model": Key("text", None),
    "services.ollama": Key("service", "http://127.0.0.1:11434"),
    "services.memory": Key("service", "http://127.0.0.1:8000/mcp/", allow_none=True),
    "services.search": Key("service", "http://127.0.0.1:8888", allow_none=True),
    "ui.herdr": Key("aufzaehlung", "auto", allowed_names=("auto", "none")),
}


@dataclasses.dataclass
class Config:
    """Ergebnis von lade(): Werte, Herkunft je Schlüssel und Meldungen."""

    values: dict = dataclasses.field(default_factory=dict)
    origin: dict = dataclasses.field(default_factory=dict)
    messages: list = dataclasses.field(default_factory=list)  # {"art": "fehler"|"hinweis", "schluessel", "text"}

    def message(self, art, text, key=None):
        self.messages.append({"art": art, "key": key, "text": text})

    @property
    def errors(self):
        return [m for m in self.messages if m["art"] == "error"]

    @property
    def hints(self):
        return [m for m in self.messages if m["art"] == "hint"]

    def __getitem__(self, key_names):
        return self.values[key_names]


def _extend(path):
    return os.path.expanduser(path) if path else path


def env_file_path(env=None):
    """Pfad der maschinenspezifischen env-Datei: ORCHESTRA_ENV, sonst ~/.config/orchestra/orchestra.env."""
    env = os.environ if env is None else env
    return _extend(env.get("ORCHESTRA_ENV") or os.path.join("~", ".config", "orchestra", "orchestra.env"))


def user_config_path(env=None):
    """Pfad der Nutzer-Konfiguration: ORCHESTRA_CONFIG, sonst ~/.config/orchestra/config.toml."""
    env = os.environ if env is None else env
    return _extend(env.get("ORCHESTRA_CONFIG") or os.path.join("~", ".config", "orchestra", "config.toml"))


def read_env_file(path):
    """orchestra.env NUR als Text lesen: KEY=WERT, #Kommentare, optionale (Passender-)Anführungszeichen.

    Returned: (werte, fehlerhafte_zeilen) — werte: Dict der Namen (ungeprüft, Zuordnung macht lade()),
    fehlerhafte_zeilen: Liste von (Zeilennummer, Text) für Zeilen ohne KEY=WERT-Form.
    """
    values, broken = {}, []
    try:
        with open(path, encoding="utf-8") as file:
            lines = file.read().splitlines()
    except OSError:
        return values, broken  # nicht vorhandene/lesbare Datei ist kein Fehler (kann fehlen)
    for nr, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):  # bash-kompatibel, wenn jemand die Datei per . Quelle
            line = line[len("export "):].lstrip()
        name, _, value = line.partition("=")
        name = name.strip()
        if not name or not _ or not all(c.isalnum() or c == "_" for c in name):
            broken.append((nr, line))
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name] = value
    return values, broken


def _flat_toml(file_content, path):
    """TOML-Text in geflachte Schlüssel zerlegen; gibt (werte, None) oder (None, Fehlermeldung) zurück."""
    if tomllib is None:
        return None, f"{path}: TOML-Datei gelesen, aber Python hat kein tomllib (Python >= 3.11 nötig)"
    try:
        data = tomllib.loads(file_content)
    except tomllib.TOMLDecodeError as exc:
        return None, f"{path}: kaputte TOML-Datei (Zeile {getattr(exc, 'lineno', '?')}, Spalte {getattr(exc, 'colno', '?')}): {exc}"
    flattened = {}

    def flatten(data, prefix=""):
        for name, value in data.items():
            key_names = f"{prefix}{name}"
            if isinstance(value, dict):
                flatten(value, f"{key_names}.")
            else:
                flattened[key_names] = value

    flatten(data)
    return flattened, None


def _read_config_toml(path, allowed, orch_config):
    """Eine config.toml laden und prüfen. erlaubt: Funktion(schlüssel) -> bool, welche Schlüssel Vorkommen dürfen.

    Wertet unbekannte/verbotene Schlüssel aus (Meldung an konfig), unbekannte Schlüssel mit
    ähnlichstem gültigem Namen, und meldet Schlüssel, die nach Zugangsdaten aussehen (ohne Wert).
    Returned: Dict der gültigen, erlaubten Werte (geflacht).
    """
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as file:
            content = file.read()
    except OSError as exc:
        orch_config.message("error", f"{path}: nicht lesbar: {exc}")
        return {}
    values, errors = _flat_toml(content, path)
    if errors is not None:
        orch_config.message("error", errors)
        return {}
    result = {}
    all_names = tuple(SCHEMA)
    for name, value in values.items():
        lower = name.lower()
        if name not in SCHEMA and any(part in lower for part in ("token", "password", "api_key")):
            orch_config.message("error", f"{path}: Schlüssel {name!r} sieht nach Zugangsdaten aus — "
                                     "bitte nicht in Konfigurationsdateien schreiben (Wert wurde nicht angezeigt)", name)
            continue
        if not allowed(name):
            if name in SCHEMA:
                # nur Hinweis: ein fremdes Projekt soll Orchestra auch nicht lahmlegen können
                orch_config.message("hint", f"{path}: Schlüssel {name!r} darf in dieser Datei nicht gesetzt werden; ignoriert", name)
            else:
                similar_names = difflib.get_close_matches(name, all_names, n=1, cutoff=0.6)
                reason = f"unbekannter Schlüssel {name!r}" + (f" — meinten Sie {similar_names[0]!r}?" if similar_names else "")
                orch_config.message("error", f"{path}: {reason}; ignoriert", name)
            continue
        result[name] = value
    return result


def _from_environment(name_values, orch_config):
    """Bekannte Umgebungsvariablen auf Config-Schlüssel bilden; Zahlen-Strings wandeln (später prüfen)."""
    values = {}
    for name, value in name_values.items():
        key_names = ENVIRONMENT_TO_KEYS.get(name)
        if key_names is None:
            continue  # weitere ORCHESTRA_*-Namen gehören anderen Werkzeugen (z.B. ORCHESTRA_POLL)
        if name == "SEARXNG_URL" and value.strip() == "":
            value = "none"  # gesetzt, aber leer = Websuche bewusst aus
        if SCHEMA[key_names].kind == "zahl":
            try:
                value = int(value.strip())  # Umgebungsvariablen sind immer Strings
            except (AttributeError, ValueError):
                pass  # Unsinn steht als String in den Werten; pruefe_werte meldet es
        values[key_names] = value
    return values


def load_config(project=None, env=None):
    """Konfiguration laden: Werte und Herkunft zu jedem Schlüssel, dazu Meldungen.

    Reihenfolge (das Spätere gewinnt): Standard, orchestra.env, Nutzer-config.toml,
    <projekt>/.orchestra/config.toml, Umgebungsvariablen.
    """
    env = os.environ if env is None else env
    orch_config = Config()
    for name, sch in SCHEMA.items():
        orch_config.values[name] = sch.standard
        orch_config.origin[name] = STANDARD

    # 1) orchestra.env (nur Text lesen, nie ausführen/ändern)
    env_path = env_file_path(env)
    env_values, broken_lines = read_env_file(env_path)
    for nr, line in broken_lines:
        orch_config.message("hint", f"{env_path}: Zeile {nr}: {line!r} ist nicht im Format SCHLÜSSEL=WERT — ignoriert")
    for name, value in _from_environment(env_values, orch_config).items():
        orch_config.values[name] = value
        orch_config.origin[name] = ENV_FILE

    # 2) Nutzer-Konfiguration ~/.config/orchestra/config.toml (alle Schlüssel erlaubt)
    user_path = user_config_path(env)
    for name, value in _read_config_toml(user_path, lambda n: n in SCHEMA, orch_config).items():
        orch_config.values[name] = value
        orch_config.origin[name] = USER_CONFIG

    # 3) Projekt-Konfiguration <projekt>/.orchestra/config.toml (nur PROJEKT_ERLAUBT)
    if project:
        path = os.path.join(project, ".orchestra", "config.toml")
        allowed = lambda name: name in PROJECT_ALLOWED
        for name, value in _read_config_toml(path, allowed, orch_config).items():
            orch_config.values[name] = value
            orch_config.origin[name] = PROJECT_CONFIG

    # 4) Umgebungsvariablen (gewinnen immer)
    for name, value in _from_environment(dict(env), orch_config).items():
        orch_config.values[name] = value
        orch_config.origin[name] = ENVIRONMENT

    _inherit_from_workers_model(orch_config)
    check_values(orch_config)
    return orch_config


def validate(orch_config, name):
    """Wert eines Schlüssels; ist er ungültig (in check und get gemeldet), der Standardwert."""
    if any(m["key"] == name for m in orch_config.errors):
        return SCHEMA[name].standard if SCHEMA[name].standard is not None else SCHEMA["workers.model"].standard
    return orch_config.values[name]


def _inherit_from_workers_model(orch_config):
    """Rollenmodelle ohne eigenen Eintrag übernehmen workers.model (Herkunft: geerbt)."""
    for role in ROLES:
        name = f"workers.roles.{role}.model"
        if orch_config.values[name] is None:
            orch_config.values[name] = orch_config.values["workers.model"]
            orch_config.origin[name] = INHERITED


def check_values(orch_config):
    """Typen, Bereiche und erlaubte Werte der ENDGÜLTIGEN Werte prüfen; Meldungen an konfig."""
    for name, sch in SCHEMA.items():
        value = orch_config.values[name]
        origin = orch_config.origin[name]
        if origin == INHERITED:
            continue  # erbt einen bereits geprüften Wert
        if sch.kind == "zahl":
            if isinstance(value, bool):
                orch_config.message("error", f"{name}: wahr/falsch ist keine Zahl (Herkunft: {origin})", name)
            elif not isinstance(value, int):
                orch_config.message("error", f"{name}: {value!r} ist keine ganze Zahl (Herkunft: {origin})", name)
            elif sch.min is not None and value < sch.min:
                orch_config.message("error", f"{name}: {value} ist kleiner als {sch.min} (Herkunft: {origin})", name)
        elif sch.kind == "text":
            if not isinstance(value, str) or not value.strip():
                orch_config.message("error", f"{name}: {value!r} ist kein nicht-leerer Text (Herkunft: {origin})", name)
        elif sch.kind == "aufzaehlung":
            if value not in sch.allowed_names:
                orch_config.message("error", f"{name}: {value!r} ist nicht einer von {', '.join(map(repr, sch.allowed_names))} (Herkunft: {origin})", name)
        elif sch.kind == "service":
            ok = isinstance(value, str) and (value == "none" and sch.allow_none or value.startswith(("http://", "https://")))
            if not ok:
                expected = "eine http(s)-Adresse oder \"none\"" if sch.allow_none else "eine http(s)-Adresse"
                orch_config.message("error", f"{name}: {value!r} ist nicht {expected} (Herkunft: {origin})", name)


def _ollama_request(base, endpoint, data=None, time_limit=5.0):
    """An Ollama anfragen (GET ohne daten, POST mit JSON-daten) und Antwort als JSON zurückgeben."""
    if data is None:
        query = urllib.request.Request(base.rstrip("/") + endpoint)
    else:
        query = urllib.request.Request(
            base.rstrip("/") + endpoint,
            data=json.dumps(data).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
    with urllib.request.urlopen(query, timeout=time_limit) as answer:
        return json.loads(answer.read().decode("utf-8", "replace"))


def _num_ctx_of_variant(show):
    """Eingestelltes num_ctx der Modellvariante, sonst None. Es steht als Zeile im Textfeld `parameters`.
    `<architektur>.context_length` ist nur die Obergrenze des Modells und sagt darüber nichts."""
    parameter = show.get("parameters") if isinstance(show, dict) else None
    for line in parameter.splitlines() if isinstance(parameter, str) else ():
        part_list = line.split()
        if len(part_list) == 2 and part_list[0] == "num_ctx" and part_list[1].isdigit():
            return int(part_list[1])
    return None


def check_ollama(orch_config, time_limit=5.0):
    """Modelle mit Präfix ollama/ gegen den Ollama-Server prüfen; Meldungen an konfig.

    - Modell fehlt auf dem Server (/api/tags)            → Fehler
    - workers.context != num_ctx der Modellvariante (/api/show) → Fehler
    - Server nicht erreichbar oder num_ctx nicht angegeben → nur Hinweis, kein Fehler
    """
    base = orch_config.values.get("services.ollama")
    if not isinstance(base, str) or not base.startswith(("http://", "https://")):
        return orch_config  # ungültige Adresse ist schon von pruefe_werte gemeldet worden
    model_names = []
    for name in ("workers.model", "master.model") + tuple(f"workers.roles.{r}.model" for r in ROLES):
        value = orch_config.values.get(name)
        if isinstance(value, str) and value.startswith("ollama/"):
            short = value[len("ollama/"):]
            if short and short not in model_names:
                model_names.append(short)
    if not model_names:
        return orch_config
    try:
        tags = _ollama_request(base, "/api/tags", None, time_limit)
        present = {m.get("name") for m in tags.get("models", []) if isinstance(m, dict)}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        orch_config.message("hint", f"Ollama unter {base} nicht erreichbar ({exc}); Modellprüfung übersprungen")
        return orch_config

    context = orch_config.values.get("workers.context")
    for short in model_names:
        # "qwen4" ohne Tag findet auch "qwen4:latest"; sonst exakter Vergleich.
        found = short in present or (":" not in short and f"{short}:latest" in present)
        if not found:
            orch_config.message("error", f"Modell {short!r} (workers.model o.ä.) fehlt auf dem Ollama-Server {base}")
            continue
        try:
            show = _ollama_request(base, "/api/show", {"name": short}, time_limit)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            orch_config.message("hint", f"Ollama {base}: /api/show für {short!r} nicht abfragbar ({exc})")
            continue
        ctx = _num_ctx_of_variant(show)
        if ctx is None:
            orch_config.message("hint", f"Ollama {base}: num_ctx für {short!r} nicht angegeben; Kontextabgleich übersprungen")
        elif isinstance(context, int) and ctx != context:
            orch_config.message("error", f"workers.context={context} ungleich num_ctx={ctx} der Modellvariante {short!r} ({base})")
    return orch_config


# ---------------------------------------------------------------------------
# opencode.jsonc erzeugen
# ---------------------------------------------------------------------------

TEMPLATE = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "config", "opencode", "opencode.jsonc")
OUTPUT_LIMIT = 16384   # höchstens so viele Token je Antwort, bei kleinem Kontext ein Viertel davon


def opencode_path():
    return os.path.expanduser(os.path.join("~", ".config", "opencode", "opencode.jsonc"))


def render_opencode(orch_config):
    """Text der opencode.jsonc aus Vorlage und Konfiguration. ValueError bei nicht unterstütztem Modell."""
    models = []
    for name in ("workers.model",) + tuple(f"workers.roles.{r}.model" for r in ROLES):
        provider, _, short = orch_config.values[name].partition("/")
        if provider != "ollama" or not short:
            raise ValueError(f"{name}: {orch_config.values[name]!r} wird nicht unterstützt, nur ollama/<modell>")
        if short not in models:
            models.append(short)
    context = orch_config.values["workers.context"]
    limit = {"limit": {"context": context, "output": min(OUTPUT_LIMIT, context // 4)}}
    with open(TEMPLATE, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    for service, line in (("services.memory", '"memory":'), ("services.search", '"searxng":')):
        if orch_config.values[service] == "none":
            lines = [z for z in lines if not z.lstrip().startswith(line)]
    if orch_config.values["services.search"] == "none":   # memory ist dann der letzte Eintrag: kein Komma dahinter
        lines = [z.rstrip(",") if z.lstrip().startswith('"memory":') else z for z in lines]
    text = "\n".join(lines) + "\n"
    for placeholder, value in (
            ("__OLLAMA_URL__", orch_config.values["services.ollama"].rstrip("/")),
            ("__MEMORY_URL__", orch_config.values["services.memory"]),
            ("__SEARXNG_URL__", orch_config.values["services.search"]),
            ("__MODEL__", orch_config.values["workers.model"])):
        text = text.replace(placeholder, json.dumps(value, ensure_ascii=False)[1:-1])
    return text.replace('"__MODELS__": {}', ", ".join(f"{json.dumps(m)}: {json.dumps(limit)}" for m in models))


def check_opencode(orch_config):
    """Hinweis, wenn die installierte opencode.jsonc nicht dem entspricht, was `apply` erzeugen würde."""
    try:
        with open(opencode_path(), encoding="utf-8") as fh:
            actual_text = fh.read()
        if actual_text != render_opencode(orch_config):
            orch_config.message("hint", f"{opencode_path()} weicht von der Konfiguration ab: orchestra config apply")
    except OSError:
        orch_config.message("hint", f"{opencode_path()} fehlt: orchestra config apply")
    except ValueError as exc:
        orch_config.message("error", str(exc))


def write_opencode(text, target):
    """Schreiben, wenn sich etwas ändert; die bisherige Datei bleibt als .bak-<n> liegen. Rückgabe: deren Pfad oder None."""
    old = None
    if os.path.exists(target):
        with open(target, encoding="utf-8") as fh:
            old = fh.read()
        if old == text:
            return None
    os.makedirs(os.path.dirname(target), exist_ok=True)
    backup = None
    if old is not None:
        n = 1
        while os.path.exists(f"{target}.bak-{n}"):
            n += 1
        backup = f"{target}.bak-{n}"
        os.replace(target, backup)
    with open(target + ".new", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(target + ".new", target)
    return backup


def _show_values(orch_config):
    for name in SCHEMA:
        print(f"{name} = {orch_config.values[name]!r}  [{orch_config.origin[name]}]")


def _show_messages(orch_config):
    for m in orch_config.messages:
        prefix = "ERROR" if m["art"] == "error" else "Hinweis"
        print(f"{prefix}: {m['text']}")


def main(argv=None, env=None):
    """Kommandozeile: show | check | get <schlüssel>. Returned den Exit-Code."""
    argv = sys.argv[1:] if argv is None else list(argv)
    env = os.environ if env is None else env
    command = argv[0] if argv else "show"

    if command == "get":
        if len(argv) != 2:
            print("usage: orch_config.py get <schlüssel>", file=sys.stderr)
            return 1
        orch_config = load_config(project=os.getcwd(), env=env)
        for m in orch_config.errors:
            print(f"ERROR: {m['text']}", file=sys.stderr)
        # Abbrechen bei unlesbarer Datei (ohne Schlüssel) oder ungültigem Wert des gefragten Schlüssels;
        # ein Tippfehler an anderer Stelle hält den Lauf nicht auf.
        if any(m["key"] in (None, argv[1]) for m in orch_config.errors):
            return 1
        if argv[1] not in orch_config.values:
            print(f"ERROR: unbekannter Schlüssel {argv[1]!r}", file=sys.stderr)
            return 1
        print(orch_config.values[argv[1]])
        return 0

    if command in ("show", "check"):
        orch_config = load_config(project=os.getcwd(), env=env)
        if command == "check":
            check_ollama(orch_config)
            check_opencode(orch_config)
        if command == "show":
            _show_values(orch_config)
        _show_messages(orch_config)
        return 1 if (command == "check" and orch_config.errors) else 0

    if command == "apply":
        orch_config = load_config(env=env)   # ohne Projektdatei: opencode.jsonc gilt für alle Projekte
        _show_messages(orch_config)
        if orch_config.errors:
            print("Nichts geändert.", file=sys.stderr)
            return 1
        try:
            backup = write_opencode(render_opencode(orch_config), opencode_path())
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(f"{opencode_path()} ist aktuell." + (f" Vorige Fassung: {backup}" if backup else ""))
        return 0

    print("usage: orch_config.py [show|check|apply|get <schlüssel>]", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
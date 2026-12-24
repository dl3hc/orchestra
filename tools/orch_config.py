#!/usr/bin/env python3
"""Central configuration for the agent orchestration.

One single place for all control parameters: number of workers, models for master and workers,
context size, compaction limits, service addresses and UI switches. Other tools
import this module and call `load_config(project=None, env=None)`.

Keys (flattened with dots) and defaults:
    master.backend            = "claude-code"
    master.model              = "default"
    master.mode               = "ausgewogen"   (sparsam | ausgewogen | schnell)
    master.budget_tokens      = 30000    (new tokens the master reads per brief in the ausgewogen mode)
    master.max_output         = 12000    (characters per command output of the master)
    workers.max_parallel      = 1
    workers.model             = "ollama/qwen4_64k:latest"
    workers.context           = 65536
    workers.max_compactions   = 3
    workers.timeout_minutes   = 60
    workers.roles.<coder|worker|researcher>.model   (only deviations; otherwise like workers.model)
    services.ollama           = "http://127.0.0.1:11434"
    services.memory           = "http://127.0.0.1:8000/mcp/"   (also "none")
    services.search           = "http://127.0.0.1:8888"          (also "none")
    ui.herdr                 = "auto"          (auto | none)

Order of the sources, the later one wins:
    1. Defaults
    2. ~/.config/orchestra/orchestra.env   (path also via ORCHESTRA_ENV; read only as text
       — KEY=VALUE, comments, optional quotes — never executed, never changed)
    3. ~/.config/orchestra/config.toml     (path also via ORCHESTRA_CONFIG; needs Python 3.11/tomllib)
    4. <project>/.orchestra/config.toml    (may set ONLY master.mode, workers.max_compactions and
       workers.timeout_minutes; everything else is ignored and reported, so that a
       foreign repository cannot redirect addresses or models)
    5. Environment variables: ORCHESTRA_MAX_WORKERS, ORCHESTRA_MAX_COMPACTIONS, ORCHESTRA_OLLAMA_URL,
       ORCHESTRA_MEMORY_URL, SEARXNG_URL (set but empty = "none").

Command line:
    orch_config.py show                 every key with value and origin
    orch_config.py check                messages; exit 1 on errors, else 0 (incl. Ollama check)
    orch_config.py apply                generates ~/.config/opencode/opencode.jsonc from template and configuration
    orch_config.py get <key>      just the value (for bin/orchestra); exit 1 on error/unknown

Python standard library only.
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
except ModuleNotFoundError:  # Python < 3.11: everything still works without config.toml
    tomllib = None

DEFAULT = "default"
ENV_FILE = "orchestra.env"
USER_CONFIG = "nutzer-config"
PROJECT_CONFIG = "project-config"
ENVIRONMENT = "environment"
INHERITED = "inherited"

# Keys that a project file <project>/.orchestra/config.toml may set at all.
PROJECT_ALLOWED = ("master.mode", "workers.max_compactions", "workers.timeout_minutes")

# Environment variables (or names in orchestra.env) mapped to config keys.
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
    """Description of a configuration key."""

    kind: str                      # "text" | "number" | "choice" | "service"
    default: object               # default value (None = only a deviation, inherits from workers.model)
    allowed_names: tuple = ()          # for type "choice"
    min: object = None             # for type "number": smallest allowed value
    allow_none: bool = False    # for type "service": "none" also allowed


SCHEMA = {
    "master.backend": Key("text", "claude-code"),
    "master.model": Key("text", "default"),
    "master.mode": Key("choice", "ausgewogen", allowed_names=("sparsam", "ausgewogen", "schnell")),
    # Start values, not measured yet: new tokens of the master per brief, characters per command output
    "master.budget_tokens": Key("number", 30000, min=1),
    "master.max_output": Key("number", 12000, min=1000),
    "workers.max_parallel": Key("number", 1, min=1),
    "workers.model": Key("text", "ollama/qwen4_64k:latest"),
    "workers.context": Key("number", 65536, min=1),
    "workers.max_compactions": Key("number", 3, min=0),
    "workers.timeout_minutes": Key("number", 60, min=1),
    "workers.roles.coder.model": Key("text", None),
    "workers.roles.worker.model": Key("text", None),
    "workers.roles.researcher.model": Key("text", None),
    "services.ollama": Key("service", "http://127.0.0.1:11434"),
    "services.memory": Key("service", "http://127.0.0.1:8000/mcp/", allow_none=True),
    "services.search": Key("service", "http://127.0.0.1:8888", allow_none=True),
    "ui.herdr": Key("choice", "auto", allowed_names=("auto", "none")),
}


@dataclasses.dataclass
class Config:
    """Result of lade(): values, origin per key and messages."""

    values: dict = dataclasses.field(default_factory=dict)
    origin: dict = dataclasses.field(default_factory=dict)
    messages: list = dataclasses.field(default_factory=list)  # {"level": "error"|"hint", "key", "text"}

    def message(self, level, text, key=None):
        self.messages.append({"level": level, "key": key, "text": text})

    @property
    def errors(self):
        return [m for m in self.messages if m["level"] == "error"]

    @property
    def hints(self):
        return [m for m in self.messages if m["level"] == "hint"]

    def __getitem__(self, key_names):
        return self.values[key_names]


def _extend(path):
    return os.path.expanduser(path) if path else path


def env_file_path(env=None):
    """Path of the machine-specific env file: ORCHESTRA_ENV, else ~/.config/orchestra/orchestra.env."""
    env = os.environ if env is None else env
    return _extend(env.get("ORCHESTRA_ENV") or os.path.join("~", ".config", "orchestra", "orchestra.env"))


def user_config_path(env=None):
    """Path of the user configuration: ORCHESTRA_CONFIG, else ~/.config/orchestra/config.toml."""
    env = os.environ if env is None else env
    return _extend(env.get("ORCHESTRA_CONFIG") or os.path.join("~", ".config", "orchestra", "config.toml"))


def read_env_file(path):
    """Read orchestra.env ONLY as text: KEY=VALUE, #comments, optional (matching) quotes.

    Returned: (values, broken_lines) — values: dict of names (unchecked, mapping is done by load_config()),
    broken_lines: list of (line number, text) for lines without KEY=VALUE form.
    """
    values, broken = {}, []
    try:
        with open(path, encoding="utf-8") as file:
            lines = file.read().splitlines()
    except OSError:
        return values, broken  # missing/unreadable file is not an error (it may be absent)
    for nr, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):  # bash-compatible in case someone sources the file with .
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
    """Split TOML text into flattened keys; returns (values, None) or (None, error message)."""
    if tomllib is None:
        return None, f"{path}: cannot read the TOML file, Python has no tomllib (Python >= 3.11 required)"
    try:
        data = tomllib.loads(file_content)
    except tomllib.TOMLDecodeError as exc:
        return None, f"{path}: broken TOML file (line {getattr(exc, 'lineno', '?')}, column {getattr(exc, 'colno', '?')}): {exc}"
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
    """Load and check one config.toml. allowed: function(key) -> bool, which keys may occur.

    Evaluates unknown/forbidden keys (message to orch_config), unknown keys with the
    closest valid name, and reports keys that look like credentials (without value).
    Returned: dict of the valid, allowed values (flattened).
    """
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as file:
            content = file.read()
    except OSError as exc:
        orch_config.message("error", f"{path}: not readable: {exc}")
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
            orch_config.message("error", f"{path}: key {name!r} looks like credentials — "
                                     "please do not write them into configuration files (value was not shown)", name)
            continue
        if not allowed(name):
            if name in SCHEMA:
                # hint only: a foreign project must not be able to slow Orchestra down either
                orch_config.message("hint", f"{path}: key {name!r} must not be set in this file; ignored", name)
            else:
                similar_names = difflib.get_close_matches(name, all_names, n=1, cutoff=0.6)
                reason = f"unknown key {name!r}" + (f" — did you mean {similar_names[0]!r}?" if similar_names else "")
                orch_config.message("error", f"{path}: {reason}; ignored", name)
            continue
        result[name] = value
    return result


def _from_environment(name_values, orch_config):
    """Map known environment variables to config keys; convert number strings (check later)."""
    values = {}
    for name, value in name_values.items():
        key_names = ENVIRONMENT_TO_KEYS.get(name)
        if key_names is None:
            continue  # other ORCHESTRA_* names belong to other tools (e.g. ORCHESTRA_POLL)
        if name == "SEARXNG_URL" and value.strip() == "":
            value = "none"  # set but empty = web search deliberately off
        if SCHEMA[key_names].kind == "number":
            try:
                value = int(value.strip())  # environment variables are always strings
            except (AttributeError, ValueError):
                pass  # nonsense stays as a string in the values; check_values reports it
        values[key_names] = value
    return values


def load_config(project=None, env=None):
    """Load configuration: values and origin for every key, plus messages.

    Order (the later one wins): defaults, orchestra.env, user config.toml,
    <project>/.orchestra/config.toml, environment variables.
    """
    env = os.environ if env is None else env
    orch_config = Config()
    for name, sch in SCHEMA.items():
        orch_config.values[name] = sch.default
        orch_config.origin[name] = DEFAULT

    # 1) orchestra.env (read as text only, never execute/change)
    env_path = env_file_path(env)
    env_values, broken_lines = read_env_file(env_path)
    for nr, line in broken_lines:
        orch_config.message("hint", f"{env_path}: line {nr}: {line!r} is not in the format KEY=VALUE — ignored")
    for name, value in _from_environment(env_values, orch_config).items():
        orch_config.values[name] = value
        orch_config.origin[name] = ENV_FILE

    # 2) user configuration ~/.config/orchestra/config.toml (all keys allowed)
    user_path = user_config_path(env)
    for name, value in _read_config_toml(user_path, lambda n: n in SCHEMA, orch_config).items():
        orch_config.values[name] = value
        orch_config.origin[name] = USER_CONFIG

    # 3) project configuration <project>/.orchestra/config.toml (only PROJECT_ALLOWED)
    if project:
        path = os.path.join(project, ".orchestra", "config.toml")
        allowed = lambda name: name in PROJECT_ALLOWED
        for name, value in _read_config_toml(path, allowed, orch_config).items():
            orch_config.values[name] = value
            orch_config.origin[name] = PROJECT_CONFIG

    # 4) environment variables (always win)
    for name, value in _from_environment(dict(env), orch_config).items():
        orch_config.values[name] = value
        orch_config.origin[name] = ENVIRONMENT

    _inherit_from_workers_model(orch_config)
    check_values(orch_config)
    return orch_config


def validate(orch_config, name):
    """Value of a key; if it is invalid (reported in check and get), the default value."""
    if any(m["key"] == name for m in orch_config.errors):
        return SCHEMA[name].default if SCHEMA[name].default is not None else SCHEMA["workers.model"].default
    return orch_config.values[name]


def _inherit_from_workers_model(orch_config):
    """Role models without their own entry take over workers.model (origin: inherited)."""
    for role in ROLES:
        name = f"workers.roles.{role}.model"
        if orch_config.values[name] is None:
            orch_config.values[name] = orch_config.values["workers.model"]
            orch_config.origin[name] = INHERITED


def check_values(orch_config):
    """Check types, ranges and allowed values of the FINAL values; messages to orch_config."""
    for name, sch in SCHEMA.items():
        value = orch_config.values[name]
        origin = orch_config.origin[name]
        if origin == INHERITED:
            continue  # inherits an already checked value
        if sch.kind == "number":
            if isinstance(value, bool):
                orch_config.message("error", f"{name}: true/false is not a number (origin: {origin})", name)
            elif not isinstance(value, int):
                orch_config.message("error", f"{name}: {value!r} is not an integer (origin: {origin})", name)
            elif sch.min is not None and value < sch.min:
                orch_config.message("error", f"{name}: {value} is smaller than {sch.min} (origin: {origin})", name)
        elif sch.kind == "text":
            if not isinstance(value, str) or not value.strip():
                orch_config.message("error", f"{name}: {value!r} is not a non-empty text (origin: {origin})", name)
        elif sch.kind == "choice":
            if value not in sch.allowed_names:
                orch_config.message("error", f"{name}: {value!r} is not one of {', '.join(map(repr, sch.allowed_names))} (origin: {origin})", name)
        elif sch.kind == "service":
            ok = isinstance(value, str) and (value == "none" and sch.allow_none or value.startswith(("http://", "https://")))
            if not ok:
                expected = "an http(s) address or \"none\"" if sch.allow_none else "an http(s) address"
                orch_config.message("error", f"{name}: {value!r} is not {expected} (origin: {origin})", name)


def _ollama_request(base, endpoint, data=None, time_limit=5.0):
    """Query Ollama (GET without data, POST with JSON data) and return the answer as JSON."""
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
    """Configured num_ctx of the model variant, else None. It appears as a line in the `parameters` text field.
    `<architecture>.context_length` is only the model's upper limit and says nothing more."""
    parameter = show.get("parameters") if isinstance(show, dict) else None
    for line in parameter.splitlines() if isinstance(parameter, str) else ():
        part_list = line.split()
        if len(part_list) == 2 and part_list[0] == "num_ctx" and part_list[1].isdigit():
            return int(part_list[1])
    return None


def check_ollama(orch_config, time_limit=5.0):
    """Check models with the ollama/ prefix against the Ollama server; messages to orch_config.

    - model missing on the server (/api/tags)            → error
    - workers.context != num_ctx of the model variant (/api/show) → error
    - server unreachable or num_ctx not given → hint only, no error
    """
    base = orch_config.values.get("services.ollama")
    if not isinstance(base, str) or not base.startswith(("http://", "https://")):
        return orch_config  # invalid address was already reported by check_values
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
        orch_config.message("hint", f"Ollama at {base} unreachable ({exc}); model check skipped")
        return orch_config

    context = orch_config.values.get("workers.context")
    for short in model_names:
        # "qwen4" without tag also finds "qwen4:latest"; otherwise exact comparison.
        found = short in present or (":" not in short and f"{short}:latest" in present)
        if not found:
            orch_config.message("error", f"model {short!r} (workers.model or similar) is missing on the Ollama server {base}")
            continue
        try:
            show = _ollama_request(base, "/api/show", {"name": short}, time_limit)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            orch_config.message("hint", f"Ollama {base}: /api/show not queryable for {short!r} ({exc})")
            continue
        ctx = _num_ctx_of_variant(show)
        if ctx is None:
            orch_config.message("hint", f"Ollama {base}: num_ctx not given for {short!r}; context comparison skipped")
        elif isinstance(context, int) and ctx != context:
            orch_config.message("error", f"workers.context={context} not equal to num_ctx={ctx} of the model variant {short!r} ({base})")
    return orch_config


# ---------------------------------------------------------------------------
# generate opencode.jsonc
# ---------------------------------------------------------------------------

TEMPLATE = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "config", "opencode", "opencode.jsonc")
OUTPUT_LIMIT = 16384   # at most this many tokens per answer, with a small context a quarter of it


def opencode_path():
    return os.path.expanduser(os.path.join("~", ".config", "opencode", "opencode.jsonc"))


def render_opencode(orch_config):
    """Text of the opencode.jsonc from template and configuration. ValueError on unsupported model."""
    models = []
    for name in ("workers.model",) + tuple(f"workers.roles.{r}.model" for r in ROLES):
        provider, _, short = orch_config.values[name].partition("/")
        if provider != "ollama" or not short:
            raise ValueError(f"{name}: {orch_config.values[name]!r} is not supported, only ollama/<model>")
        if short not in models:
            models.append(short)
    context = orch_config.values["workers.context"]
    limit = {"limit": {"context": context, "output": min(OUTPUT_LIMIT, context // 4)}}
    with open(TEMPLATE, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    for service, line in (("services.memory", '"memory":'), ("services.search", '"searxng":')):
        if orch_config.values[service] == "none":
            lines = [z for z in lines if not z.lstrip().startswith(line)]
    if orch_config.values["services.search"] == "none":   # memory is then the last entry: no comma after it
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
    """Hint when the installed opencode.jsonc does not match what `apply` would generate."""
    try:
        with open(opencode_path(), encoding="utf-8") as fh:
            actual_text = fh.read()
        if actual_text != render_opencode(orch_config):
            orch_config.message("hint", f"{opencode_path()} differs from the configuration: orchestra config apply")
    except OSError:
        orch_config.message("hint", f"{opencode_path()} missing: orchestra config apply")
    except ValueError as exc:
        orch_config.message("error", str(exc))


def write_opencode(text, target):
    """Write when something changes; the previous file remains as .bak-<n>. Returns: its path or None."""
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
        prefix = "ERROR" if m["level"] == "error" else "Hint"
        print(f"{prefix}: {m['text']}")


def main(argv=None, env=None):
    """Command line: show | check | get <key>. Returns the exit code."""
    argv = sys.argv[1:] if argv is None else list(argv)
    env = os.environ if env is None else env
    command = argv[0] if argv else "show"

    if command == "get":
        if len(argv) != 2:
            print("usage: orch_config.py get <key>", file=sys.stderr)
            return 1
        orch_config = load_config(project=os.getcwd(), env=env)
        for m in orch_config.errors:
            print(f"ERROR: {m['text']}", file=sys.stderr)
        # Abort on an unreadable file (without keys) or an invalid value of the requested key;
        # a typo elsewhere does not hold up the run.
        if any(m["key"] in (None, argv[1]) for m in orch_config.errors):
            return 1
        if argv[1] not in orch_config.values:
            print(f"ERROR: unknown key {argv[1]!r}", file=sys.stderr)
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
        orch_config = load_config(env=env)   # without project file: opencode.jsonc applies to all projects
        _show_messages(orch_config)
        if orch_config.errors:
            print("Nothing changed.", file=sys.stderr)
            return 1
        try:
            backup = write_opencode(render_opencode(orch_config), opencode_path())
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(f"{opencode_path()} is up to date." + (f" Previous version: {backup}" if backup else ""))
        return 0

    print("usage: orch_config.py [show|check|apply|get <key>]", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
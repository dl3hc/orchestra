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
    workers.max_tokens_per_run = 0       (0 = no limit; ends a run that has used more, meant for paid models)
    workers.max_per_team      = 30      (workers of one team after expanding for_each)
    workers.harness           = "opencode"     (program that runs the workers)
    workers.roles.<coder|worker|researcher>.model   (only deviations; otherwise like workers.model)
    services.ollama           = "http://127.0.0.1:11434"
    services.memory           = "http://127.0.0.1:8000/mcp/"   (also "none")
    services.memory_key_file  = ""       (file with a bearer token, mode 0600)
    services.search           = "http://127.0.0.1:8888"          (also "none")
    ui.herdr                 = "auto"          (auto | none)
    [providers.*], [models.*], [profiles]      see tools/models.py; only in the user configuration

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

import memory_service
import models

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11: everything still works without config.toml
    tomllib = None

DEFAULT = "default"
ENV_FILE = "orchestra.env"
USER_CONFIG = "user-config"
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

    kind: str                      # "text" | "optional" | "number" | "choice" | "service"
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
    "workers.max_tokens_per_run": Key("number", 0, min=0),
    "workers.max_per_team": Key("number", 30, min=1),
    "workers.harness": Key("choice", "opencode", allowed_names=("opencode",)),
    "workers.roles.coder.model": Key("text", None),
    "workers.roles.worker.model": Key("text", None),
    "workers.roles.researcher.model": Key("text", None),
    "services.ollama": Key("service", "http://127.0.0.1:11434"),
    "services.memory": Key("service", "http://127.0.0.1:8000/mcp/", allow_none=True),
    "services.memory_key_file": Key("optional", ""),
    "services.search": Key("service", "http://127.0.0.1:8888", allow_none=True),
    "ui.herdr": Key("choice", "auto", allowed_names=("auto", "none")),
    # Board (self-hosted Vikunja): the API token is never written here, only board.key_file names its file.
    "board.url": Key("service", "none", allow_none=True),
    "board.key_file": Key("optional", ""),
    "board.project": Key("number", 0, min=0),          # Vikunja project id (a number, from the board URL)
    "board.owner_id": Key("number", 0, min=0),         # user id of the human whose word counts
    "board.notify_url": Key("service", "none", allow_none=True),   # ntfy topic for "waiting for you"
    # The bridge (orchestra board run)
    "board.interval": Key("number", 30, min=5),            # seconds between two looks at the board
    "board.max_masters": Key("number", 1, min=1),          # masters working at the same time
    "board.turn_minutes": Key("number", 180, min=1),       # longest time for one turn of a master
    "board.max_turns": Key("number", 20, min=1),           # master starts per card within 24 hours
    "board.quota_percent": Key("number", 80, min=1),       # Claude quota used: from here on a start needs a separate OK
    "board.permission_mode": Key("choice", "auto", allowed_names=("auto", "default", "acceptEdits", "plan")),
    # Column titles of the board, in reading order.
    "board.column.ideas": Key("text", "Ideas"),
    "board.column.approved": Key("text", "Approved"),
    "board.column.in_progress": Key("text", "In progress"),
    "board.column.waiting": Key("text", "Waiting for you"),
    "board.column.done": Key("text", "Done"),
}


@dataclasses.dataclass
class Config:
    """Result of lade(): values, origin per key and messages."""

    values: dict = dataclasses.field(default_factory=dict)
    origin: dict = dataclasses.field(default_factory=dict)
    sections: dict = dataclasses.field(default_factory=lambda: {name: {} for name in models.SECTIONS})
    messages: list = dataclasses.field(default_factory=list)  # {"level": "error"|"hint", "key", "text"}

    unreachable: set = dataclasses.field(default_factory=set)   # servers already reported as unreachable

    board_projects: dict = dataclasses.field(default_factory=dict)  # [board.projects] short name -> absolute folder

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


def _read_config_toml(path, allowed, orch_config, sections=None):
    """Load and check one config.toml. allowed: function(key) -> bool, which keys may occur.

    Evaluates unknown/forbidden keys (message to orch_config), unknown keys with the
    closest valid name, and reports keys that look like credentials (without value).
    sections: dict that takes the keys of [providers.*], [models.*] and [profiles]; None = not allowed in this file.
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
        in_section = name.split(".", 1)[0] in models.SECTIONS
        if in_section and sections is not None:
            sections[name] = value
            continue
        if not allowed(name):
            if name in SCHEMA or in_section:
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

    # 2) user configuration ~/.config/orchestra/config.toml (all keys allowed, plus [board.projects])
    user_path = user_config_path(env)
    flat_sections = {}
    user_allowed = lambda n: n in SCHEMA or n.startswith("board.projects.")
    for name, value in _read_config_toml(user_path, user_allowed, orch_config, flat_sections).items():
        if name.startswith("board.projects."):
            short_name = name[len("board.projects."):]
            if short_name and isinstance(value, str) and os.path.isabs(value) and value.strip():
                orch_config.board_projects[short_name] = value
            else:
                orch_config.message("error", f"{user_path}: {name}: the value must be an absolute folder path "
                                            f"(got {value!r}); ignored", name)
            continue
        orch_config.values[name] = value
        orch_config.origin[name] = USER_CONFIG
    orch_config.sections = models.collect(flat_sections, orch_config.message)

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
    models.check(orch_config)
    if orch_config.values["services.memory_key_file"]:
        models._check_key_file(orch_config, "services.memory_key_file", orch_config.values["services.memory_key_file"])
    if orch_config.values["board.key_file"]:
        models._check_key_file(orch_config, "board.key_file", orch_config.values["board.key_file"])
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
        elif sch.kind == "optional":
            if not isinstance(value, str):
                orch_config.message("error", f"{name}: {value!r} is not a text (origin: {origin})", name)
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
    for m in _models_of(orch_config, models.Ollama):
        _check_ollama_model(orch_config, m, time_limit)
    return orch_config


def _models_of(orch_config, kind):
    try:
        found = models.all_models(orch_config)
    except models.ModelError:
        return []           # already reported by models.check
    return [m for m in found if isinstance(m.provider, kind)]


def _check_ollama_model(orch_config, model, time_limit):
    base, short = model.provider.url, model.name
    if not base.startswith(("http://", "https://")) or base in orch_config.unreachable:
        return
    try:
        tags = _ollama_request(base, "/api/tags", None, time_limit)
        present = {m.get("name") for m in tags.get("models", []) if isinstance(m, dict)}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        orch_config.unreachable.add(base)
        orch_config.message("hint", f"Ollama at {base} unreachable ({exc}); model check skipped")
        return
    # "qwen4" without tag also finds "qwen4:latest"; otherwise exact comparison.
    if short not in present and not (":" not in short and f"{short}:latest" in present):
        orch_config.message("error", f"model {short!r} (workers.model or similar) is missing on the Ollama server {base}")
        return
    try:
        show = _ollama_request(base, "/api/show", {"name": short}, time_limit)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        orch_config.message("hint", f"Ollama {base}: /api/show not queryable for {short!r} ({exc})")
        return
    ctx = _num_ctx_of_variant(show)
    key = f"models.{model.key}.context" if model.key else "workers.context"
    if ctx is None:
        orch_config.message("hint", f"Ollama {base}: num_ctx not given for {short!r}; context comparison skipped")
    elif ctx != model.context:
        orch_config.message("error", f"{key}={model.context} not equal to num_ctx={ctx} of the model variant {short!r} ({base})")


# ---------------------------------------------------------------------------
# generate opencode.jsonc
# ---------------------------------------------------------------------------

CONFIG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "config", "opencode")
TEMPLATE = os.path.join(CONFIG_DIR, "opencode.jsonc")
RULES = os.path.join(CONFIG_DIR, "AGENTS.md")
RULES_OUTPUT = "16,000 tokens"      # limit as written in AGENTS.md, valid for the default output limit


def opencode_path(name="opencode.jsonc"):
    """File in the OpenCode configuration folder; OpenCode itself follows XDG_CONFIG_HOME as well."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join("~", ".config")
    return os.path.expanduser(os.path.join(base, "opencode", name))


def render_opencode(orch_config):
    """Text of the opencode.jsonc from template and configuration. ValueError on a broken reference."""
    providers = {}
    for m in models.all_models(orch_config):
        entry = providers.setdefault(m.provider.name, {"package": m.provider.package, "settings": m.provider.settings(), "models": {}})
        entry["models"][m.name] = {"limit": {"context": m.context, "output": m.output}}
    default = models.resolve(orch_config, orch_config.values["workers.model"])
    with open(TEMPLATE, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    for service, line in (("services.memory", '"memory":'), ("services.search", '"searxng":')):
        if orch_config.values[service] == "none":
            lines = [z for z in lines if not z.lstrip().startswith(line)]
    if orch_config.values["services.search"] == "none":   # memory is then the last entry: no comma after it
        lines = [z.rstrip(",") if z.lstrip().startswith('"memory":') else z for z in lines]
    text = "\n".join(lines) + "\n"
    compaction = {"auto": True, **default.compaction, "background": False}
    for placeholder, value in (("__PROVIDERS__", providers), ("__COMPACTION__", compaction),
                               ("__MEMORY__", memory_service.opencode_entry(orch_config)), ("__MODEL__", default.id)):
        text = text.replace(f'"{placeholder}"', json.dumps(value, ensure_ascii=False))
    return text.replace("__SEARXNG_URL__", json.dumps(orch_config.values["services.search"], ensure_ascii=False)[1:-1])


def render_rules(orch_config):
    """Worker rules: answer limit of the model, no memory section when the memory is off."""
    with open(RULES, encoding="utf-8") as fh:
        text = fh.read()
    output = min(m.output for m in models.all_models(orch_config))
    if output != models.OUTPUT:
        text = text.replace(RULES_OUTPUT, f"{output // 1000 * 1000 or output:,} tokens")
    if not memory_service.enabled(orch_config):
        start = text.index("## Memory\n")
        text = text[:start] + text[text.index("## ", start + 3):]
        text = text.replace("  ## Suggestions for memory (lasting knowledge, atomic facts)\n", "")
    return text


def write_rules(orch_config):
    """AGENTS.md for OpenCode: a link to the repository as long as nothing differs, otherwise a generated file."""
    target, text = opencode_path("AGENTS.md"), render_rules(orch_config)
    with open(RULES, encoding="utf-8") as fh:
        same = fh.read() == text
    if os.path.islink(target):
        if same and os.path.realpath(target) == os.path.realpath(RULES):
            return
        os.unlink(target)
    if same:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        _back_up(target)
        os.symlink(RULES, target)
    else:
        write_opencode(text, target)


def check_opencode(orch_config):
    """Hint when the installed opencode.jsonc does not match what `apply` would generate."""
    try:
        with open(opencode_path(), encoding="utf-8") as fh:
            actual_text = fh.read()
        if actual_text != render_opencode(orch_config):
            orch_config.message("hint", f"{opencode_path()} differs from the configuration: orchestra config apply")
        with open(opencode_path("AGENTS.md"), encoding="utf-8") as fh:
            actual_text = fh.read()
        if actual_text != render_rules(orch_config):
            orch_config.message("hint", f"{opencode_path('AGENTS.md')} differs from the configuration: orchestra config apply")
    except OSError as exc:
        orch_config.message("hint", f"{exc.filename} missing: orchestra config apply")
    except ValueError as exc:
        orch_config.message("error", str(exc))


def _back_up(path):
    """Move an existing file to .bak-<n>. Returns the new path or None."""
    if not os.path.exists(path):
        return None
    n = 1
    while os.path.exists(f"{path}.bak-{n}"):
        n += 1
    os.replace(path, f"{path}.bak-{n}")
    return f"{path}.bak-{n}"


def write_opencode(text, target):
    """Write when something changes; the previous file remains as .bak-<n>. Returns: its path or None."""
    old = None
    if os.path.exists(target):
        with open(target, encoding="utf-8") as fh:
            old = fh.read()
        if old == text:
            return None
    os.makedirs(os.path.dirname(target), exist_ok=True)
    backup = _back_up(target)
    with open(target + ".new", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(target + ".new", target)
    return backup


def _show_values(orch_config):
    for name in SCHEMA:
        print(f"{name} = {orch_config.values[name]!r}  [{orch_config.origin[name]}]")
    for section, entries in orch_config.sections.items():
        for name, value in entries.items():
            for field, content in value.items() if isinstance(value, dict) else ((None, value),):
                print(f"{section}.{name}{'.' + field if field else ''} = {content!r}  [{USER_CONFIG}]")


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

    if command == "migrate":
        try:
            print(models.migrate(env))
        except (models.ModelError, OSError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        return 0
    if command == "apply":
        orch_config = load_config(env=env)   # without project file: opencode.jsonc applies to all projects
        _show_messages(orch_config)
        if orch_config.errors:
            print("Nothing changed.", file=sys.stderr)
            return 1
        try:
            backup = write_opencode(render_opencode(orch_config), opencode_path())
            write_rules(orch_config)
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(f"{opencode_path()} is up to date." + (f" Previous version: {backup}" if backup else ""))
        return 0

    print("usage: orch_config.py [show|check|apply|get <key>]", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
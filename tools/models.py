#!/usr/bin/env python3
"""Providers, models and permission profiles: resolves profile → model → provider.

User configuration (~/.config/orchestra/config.toml only, never a project file):

    [providers.local]                 # type: ollama | openai-compatible | anthropic
    type = "ollama"
    url = "http://127.0.0.1:11434"    # openai-compatible and anthropic: including /v1
    # key_file = "~/.config/orchestra/keys/local"   (file with mode 0600, never the key itself)
    # max_parallel = 1

    [models.qwen]
    provider = "local"
    name = "qwen4_64k:latest"
    context = 65536
    output = 16384                    # tokens per answer at most
    compaction_buffer = "15%"         # reserve at which OpenCode summarizes (tokens or share)
    compaction_keep = 12000           # tokens kept verbatim afterwards

    [profiles]                        # profile (or short name) → model
    read = "qwen"

Without these sections everything works as before: `ollama/<name>` means the server from services.ollama with
workers.context. The configuration never switches from a local to a cloud model on its own.

Command line (orchestra model …): list | test <model> | use <profile> <model>
"""
import dataclasses
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.request

SECTIONS = ("providers", "models", "profiles")
# profile → OpenCode agent. The former roles stay valid as short names.
PROFILES = {"read": "read", "research": "researcher", "write": "worker",
            "coder": "coder", "worker": "worker", "researcher": "researcher"}
SAME_AS = {"worker": "write", "coder": "write", "researcher": "research", "write": "worker", "research": "researcher"}
READ_ONLY = ("read", "research")     # must not change anything outside .orchestra/
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
OUTPUT = 16384          # default per answer, with a small context a quarter of it
BUFFER = "15%"
KEEP = 12000

PROVIDER_FIELDS = {"type": str, "url": str, "key_file": str, "max_parallel": int}
MODEL_FIELDS = {"provider": str, "name": str, "context": int, "output": int, "compaction_buffer": (str, int),
                "compaction_keep": int}


class ModelError(ValueError):
    """A reference that cannot be resolved; the message names the key and the reason."""


def read_key(path):
    """Key from its file. ValueError without the content: http.client would print a malformed header with the key."""
    with open(os.path.expanduser(path), encoding="utf-8", errors="replace") as fh:
        key = fh.read().strip()
    if not re.fullmatch(r"[\x21-\x7e]+", key):
        raise ModelError(f"{path} must contain only the key: one line, no spaces, no comments")
    return key


@dataclasses.dataclass(frozen=True)
class Provider:
    """One server with models. Subclasses hold everything specific to a type."""

    name: str
    url: str
    key_file: str = ""
    max_parallel: int = 1
    package = "@opencode/ai/providers/openai-compatible"
    cloud = True

    @property
    def base_url(self):
        return self.url.rstrip("/")

    @property
    def slots(self):
        """Folder of the worker slots: every provider has its own, a cloud worker does not wait for the GPU."""
        return f"slots-{self.name}"

    def settings(self):
        """OpenCode settings. OpenCode reads the key from the file itself, it is never copied."""
        result = {"baseURL": self.base_url}
        if self.key_file:
            result["apiKey"] = "{file:%s}" % os.path.expanduser(self.key_file)
        return result

    def key(self):
        return read_key(self.key_file) if self.key_file else None

    def headers(self):
        return {"Authorization": f"Bearer {self.key()}"} if self.key_file else {}

    def models(self, time_limit=5.0):
        """Names of the models on the server."""
        request = urllib.request.Request(f"{self.base_url}/models", headers=self.headers())
        with urllib.request.urlopen(request, timeout=time_limit) as answer:
            data = json.loads(answer.read().decode("utf-8", "replace"))
        return [m["id"] for m in data.get("data", []) if isinstance(m, dict) and "id" in m]


class OpenAICompatible(Provider):
    @property
    def cloud(self):
        host = re.sub(r"^https?://", "", self.url).split("/")[0].rsplit(":", 1)[0]
        return not re.match(r"localhost$|127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|\[::1\]|[^.]+$|.*\.(local|lan)$", host)


class Ollama(Provider):
    cloud = False

    @property
    def base_url(self):
        return self.url.rstrip("/") + "/v1"

    @property
    def slots(self):
        return "slots"       # all Ollama servers share the graphics card of this setup


class Anthropic(Provider):
    package = "@opencode/ai/providers/anthropic"

    def headers(self):
        return {"x-api-key": self.key() or "", "anthropic-version": "2023-06-01"}


TYPES = {"ollama": Ollama, "openai-compatible": OpenAICompatible, "anthropic": Anthropic}


@dataclasses.dataclass(frozen=True)
class Model:
    provider: Provider
    name: str
    context: int
    output: int
    buffer: object = BUFFER
    keep: int = KEEP
    key: str = ""            # name in [models], empty for a direct reference

    @property
    def id(self):
        """Name for OpenCode: <provider>/<model>."""
        return f"{self.provider.name}/{self.name}"

    @property
    def compaction(self):
        return {"buffer": self.buffer, "keep": {"tokens": self.keep}}

    @property
    def buffer_tokens(self):
        if isinstance(self.buffer, str):
            return int(self.context * float(self.buffer.rstrip("%")) / 100)
        return self.buffer


def provider(config, name):
    """Provider from [providers.<name>]; `ollama` always exists through services.ollama."""
    entry = config.sections["providers"].get(name)
    if entry is None:
        if name != "ollama":
            raise ModelError(f"provider {name!r} is missing: section [providers.{name}]")
        entry = {"type": "ollama", "url": config.values["services.ollama"]}
    parallel = entry.get("max_parallel")
    if parallel is None:
        parallel = config.values["workers.max_parallel"] if entry.get("type") == "ollama" else 1
    cls = TYPES.get(entry.get("type"))
    if cls is None:
        raise ModelError(f"providers.{name}.type: {entry.get('type')!r} is not one of {', '.join(TYPES)}")
    if not entry.get("url"):
        raise ModelError(f"providers.{name}.url is missing")
    return cls(name, entry["url"], entry.get("key_file", ""), parallel)


def resolve(config, reference):
    """Model for a name from [models] or for <provider>/<model>. ModelError when the chain is broken."""
    entries = config.sections["models"]
    key, entry = reference, entries.get(reference)
    if entry is None:
        source, _, name = str(reference).partition("/")
        if not name:
            raise ModelError(f"model {reference!r} is missing: section [models.{reference}] or <provider>/<model>")
        key, entry = next(((k, e) for k, e in entries.items() if (e.get("provider"), e.get("name")) == (source, name)),
                          ("", {"provider": source, "name": name}))
    for field in ("provider", "name"):
        if not entry.get(field):
            raise ModelError(f"models.{key}.{field} is missing")
    context = entry.get("context", config.values["workers.context"])
    return Model(provider(config, entry["provider"]), entry["name"], context,
                 entry.get("output", min(OUTPUT, context // 4)), entry.get("compaction_buffer", BUFFER),
                 entry.get("compaction_keep", KEEP), key)


def reference_for(config, profile):
    """Model reference of a profile: its entry in [profiles], its own workers.roles.<name>.model, the entry of the
    profile it is a short name for, then workers.model."""
    profiles, default = config.sections["profiles"], config.values["workers.model"]
    if profile in profiles:
        return profiles[profile]
    role = f"workers.roles.{PROFILES.get(profile, profile)}.model"
    own = config.values.get(role)
    if own and (own != default or not config.origin.get(role, "").startswith("inherited")):
        return own
    return profiles.get(SAME_AS.get(profile), default)


def for_profile(config, profile, override=None):
    if profile not in PROFILES:
        raise ModelError(f"unknown profile {profile!r}; known: {', '.join(PROFILES)}")
    return resolve(config, override or reference_for(config, profile))


def all_models(config):
    """Every model that can be used, each once; the one of workers.model first."""
    references = [config.values["workers.model"]] + [reference_for(config, p) for p in PROFILES] + list(config.sections["models"])
    found = {}
    for reference in references:
        model = resolve(config, reference)
        found.setdefault(model.id, model)
    return list(found.values())


# ---------------------------------------------------------------------------
# Checks (called by orch_config.load_config)
# ---------------------------------------------------------------------------

def collect(flat, message):
    """Sort flattened keys (`models.qwen.name`) into sections; report wrong names, fields and types."""
    sections = {name: {} for name in SECTIONS}
    for key, value in flat.items():
        section, _, rest = key.partition(".")
        if section == "profiles":
            if rest not in PROFILES:
                message("error", f"{key}: unknown profile; known: {', '.join(PROFILES)}", key)
            elif not isinstance(value, str) or not value:
                message("error", f"{key}: {value!r} is not the name of a model", key)
            else:
                sections[section][rest] = value
            continue
        name, _, field = rest.partition(".")
        fields = PROVIDER_FIELDS if section == "providers" else MODEL_FIELDS
        if not NAME.match(name):
            message("error", f"{key}: name {name!r} may only contain a-z 0-9 _ -", key)
        elif field not in fields:
            message("error", f"{key}: unknown field; known: {', '.join(fields)}", key)
        elif isinstance(value, bool) or not isinstance(value, fields[field]) or value == "" \
                or (isinstance(value, int) and value < 1):
            message("error", f"{key}: invalid value {value!r}", key)
        else:
            sections[section].setdefault(name, {})[field] = value
    return sections


def check(config):
    """Resolve every reference and check values that cannot work together. Messages go to the config."""
    for name in config.sections["providers"]:
        try:
            p = provider(config, name)
        except ModelError as exc:
            config.message("error", str(exc), f"providers.{name}")
            continue
        if not p.url.startswith(("http://", "https://")):
            config.message("error", f"providers.{name}.url: not an http(s) address", f"providers.{name}")
        if p.key_file:
            _check_key_file(config, f"providers.{name}.key_file", p.key_file)
    references = {f"profiles.{p}": r for p, r in config.sections["profiles"].items()}
    references.update({f"models.{m}": m for m in config.sections["models"]})
    for key, value in config.values.items():
        if re.fullmatch(r"workers\.(roles\.\w+\.)?model", key) and isinstance(value, str) and value.strip():
            references.setdefault(key, value)
    if any(m["key"] in ("services.ollama", "workers.context", "workers.max_parallel") for m in config.errors):
        return          # already reported, everything below would only repeat it
    seen = set()
    for key, reference in references.items():
        try:
            model = resolve(config, reference)
        except ModelError as exc:
            if str(exc) not in seen:
                config.message("error", f"{key}: {exc}", key)
            seen.add(str(exc))
            continue
        if model.key and f"models.{model.key}" == key:
            _check_sizes(config, key, model)
    local = {m.id for m in _resolvable(config, references.values()) if isinstance(m.provider, Ollama)}
    if len(local) > 1:
        config.message("hint", f"several local models ({', '.join(sorted(local))}) push each other out of the "
                               "graphics memory; every change costs loading time")


def _resolvable(config, references):
    for reference in references:
        try:
            yield resolve(config, reference)
        except ModelError:
            pass


def _check_sizes(config, key, model):
    if isinstance(model.buffer, str) and not re.fullmatch(r"\d{1,2}(\.\d+)?%", model.buffer):
        config.message("error", f"{key}.compaction_buffer: {model.buffer!r} is neither a number of tokens nor a share such as \"15%\"", key)
        return
    if model.output >= model.context:
        config.message("error", f"{key}: output={model.output} must be smaller than context={model.context}", key)
    elif model.keep + model.buffer_tokens >= model.context:
        config.message("error", f"{key}: compaction_keep={model.keep} plus reserve {model.buffer_tokens} fill the whole "
                                f"context of {model.context}: OpenCode would summarize endlessly", key)
    elif model.keep > (model.context - model.buffer_tokens) // 2:
        config.message("hint", f"{key}: compaction_keep={model.keep} leaves less than half of the usable context after a "
                               "compaction", key)
    if model.buffer_tokens < model.output and "compaction_buffer" in config.sections["models"][model.key]:
        config.message("hint", f"{key}: the reserve ({model.buffer_tokens} tokens) is smaller than the longest answer "
                               f"({model.output}); a long answer can hit the end of the context", key)


def _check_key_file(config, key, path):
    try:
        mode = stat.S_IMODE(os.stat(os.path.expanduser(path)).st_mode)
    except OSError as exc:
        config.message("error", f"{key}: {path} is not readable ({exc.strerror})", key)
        return
    if mode & 0o077:
        config.message("error", f"{key}: {path} has mode {mode:04o}, others can read it: chmod 600 {path}", key)
    try:
        read_key(path)
    except ModelError as exc:
        config.message("error", f"{key}: {exc}", key)
    except OSError as exc:
        config.message("error", f"{key}: {path} is not readable ({exc.strerror})", key)


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def set_value(text, section, key, value):
    """Set `key = value` in [section] of a TOML text; everything else stays as it is."""
    line = f"{key} = {json.dumps(value, ensure_ascii=False)}"
    m = re.search(rf"(?ms)^[ \t]*\[{re.escape(section)}\][^\n]*\n?(.*?)(?=^[ \t]*\[|\Z)", text)
    if m is None:
        return text.rstrip("\n") + ("\n\n" if text.strip() else "") + f"[{section}]\n{line}\n"
    block, n = re.subn(rf"(?m)^[ \t]*{re.escape(key)}[ \t]*=.*$", lambda _: line, m.group(1), count=1)
    head = text[:m.start(1)]
    return (head if head.endswith("\n") else head + "\n") + (block if n else f"{line}\n{block}") + text[m.end(1):]


def update_user_config(section, key, value, env=None):
    """Change one value in the user configuration, but only if the result loads without new errors.

    Returns the path of the backup (or None). ModelError with the reasons otherwise, the file is then unchanged."""
    import orch_config
    import setup_config
    env = dict(os.environ if env is None else env)
    path = orch_config.user_config_path(env)
    text = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    before = {m["text"] for m in orch_config.load_config(env=env).errors}
    new = set_value(text, section, key, value)
    trial = path + ".trial"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(trial, "w", encoding="utf-8") as fh:
            fh.write(new)
        errors = [m["text"].replace(trial, path) for m in orch_config.load_config(env=dict(env, ORCHESTRA_CONFIG=trial)).errors]
    finally:
        os.unlink(trial)
    errors = [e for e in errors if e not in before]
    if errors:
        raise ModelError("; ".join(errors))
    return setup_config.write_config(path, new)


def migrate(env=None):
    """Write the models of the old form (workers.model, workers.context, workers.roles.*) as [models] and [profiles].

    The resolved models stay the same, that is checked before anything is written. Returns text for the user."""
    import orch_config
    import setup_config
    env = dict(os.environ if env is None else env)
    path, config = orch_config.user_config_path(env), orch_config.load_config(env=env)
    if config.errors:
        raise ModelError("; ".join(m["text"] for m in config.errors))
    if config.sections["models"] or config.sections["profiles"]:
        return "Nothing to do: [models] or [profiles] already exist."
    old = {p: for_profile(config, p) for p in PROFILES}
    names, text = {}, ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    for m in all_models(config):
        name = base = re.sub(r"[^a-z0-9_-]+", "-", m.name.lower()).strip("-_")[:36] or "model"
        while name in names.values():
            name = f"{base}-{len(names) + 1}"
        names[m.id] = name
        for key, value in (("compaction_keep", m.keep), ("compaction_buffer", m.buffer), ("output", m.output),
                           ("context", m.context), ("name", m.name), ("provider", m.provider.name)):
            text = set_value(text, f"models.{name}", key, value)
    for profile in ("coder", "research", "write", "read"):
        text = set_value(text, "profiles", profile, names[old[profile].id])
    trial = path + ".trial"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(trial, "w", encoding="utf-8") as fh:
            fh.write(text)
        new = orch_config.load_config(env=dict(env, ORCHESTRA_CONFIG=trial))
        same = not new.errors and all(dataclasses.replace(for_profile(new, p), key="") == m for p, m in old.items())
    finally:
        os.unlink(trial)
    if not same:
        raise ModelError("the new form would not mean the same; nothing changed")
    backup = setup_config.write_config(path, text)
    return f"{path}: [models] and [profiles] added." + (f" Previous version: {backup}" if backup else "")


def _list(config):
    used = {}
    for profile in PROFILES:
        used.setdefault(for_profile(config, profile).id, []).append(profile)
    for m in all_models(config):
        where = "cloud" if m.provider.cloud else "local"
        print(f"{m.key or m.id}  →  {m.id} ({where}), context {m.context}, output {m.output}, "
              f"reserve {m.buffer}, keep {m.keep}" + (f"  — {', '.join(used[m.id])}" if m.id in used else ""))
    return 0


def _test(config, reference):
    import harness
    model = resolve(config, reference)
    try:
        names = model.provider.models()
        if model.name not in names and f"{model.name}:latest" not in names:
            print(f"✗ {model.id}: the server does not list this model", file=sys.stderr)
            return 1
        print(f"✓ {model.provider.name} reachable, model listed")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"✗ {model.provider.name}: {exc}", file=sys.stderr)
        return 1
    ok, text = harness.current(config).tool_test(config, model)
    print(("✓ " if ok else "✗ ") + text, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


def main(argv):
    import orch_config
    config = orch_config.load_config()
    try:
        if argv[1:] in ([], ["list"]):
            return _list(config)
        if len(argv) == 3 and argv[1] == "test":
            return _test(config, argv[2])
        if len(argv) == 4 and argv[1] == "use":
            if argv[2] not in PROFILES:
                raise ModelError(f"unknown profile {argv[2]!r}; known: {', '.join(PROFILES)}")
            resolve(config, argv[3])
            update_user_config("profiles", argv[2], argv[3])
            print(f"{argv[2]} → {argv[3]}")
            return orch_config.main(["apply"])
    except (ModelError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print("usage: orchestra model [list | test <model> | use <profile> <model>]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))

#!/usr/bin/env python3
"""Setup of the Orchestra user configuration (`orchestra init`).

`orchestra init [--yes] [--profil klein|mittel|groß]` asks at most five questions (each with a
suggestion; Enter accepts the suggestion) and writes ~/.config/orchestra/config.toml:
Ollama address, worker model, memory address or none, search address or none, mode.

The suggestions come from detection: existing settings (load_config()), reachable services, models on the
Ollama server (/api/tags), num_ctx of the model variant (/api/show), graphics memory via
nvidia-smi (only when the Ollama server runs on this machine) and Herdr in the PATH.
Without a terminal (stdin not a TTY) or with --yes no questions are asked.

Profiles only set the context and pick a fitting existing model:
    klein 32768 — not measured;  mittel 65536 — measured (graphics card with 24 GB);
    groß 131072 — not measured.
If no variant with a fitting num_ctx exists for the profile, the tool aborts, writes nothing, and
gives the command that creates the variant.

Standard library only; imported from tools/orch_config.py:
SCHEMA, load_config, user_config_path, _ollama_request, _num_ctx_of_variant.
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

TIME_LIMIT = 3.0  # seconds per service query
STANDARD_OLLAMA = "http://127.0.0.1:11434"

# Profile → context size. Only "mittel" is measured (graphics card with 24 GB); klein and groß
# are labelled "not measured" in output and help.
PROFILE_CONTEXT = {"klein": 32768, "mittel": 65536, "groß": 131072}
PROFILE_ALIAS = {"klein": "klein", "mittel": "mittel", "gross": "groß", "groß": "groß"}
MODES = ("sparsam", "ausgewogen", "schnell")
MODE_EXPLANATIONS = {
    "sparsam": "saves quota, the master waits for the workers",
    "ausgewogen": "the master uses waiting time, with budget",
    "schnell": "the master takes over what would hold up other steps, and uses more",
}

# Short description per key (for comments in the generated file).
DESCRIPTION = {
    "master.backend": "backend that drives the master",
    "master.model": "model of the master",
    "master.budget_tokens": "new tokens the master reads per brief (start value, not yet measured)",
    "master.max_output": "characters per command output of the master (start value, not yet measured)",
    "master.mode": "mode of the master: sparsam, ausgewogen or schnell",
    "workers.max_parallel": "number of workers running in parallel",
    "workers.model": "model of the workers",
    "workers.context": "context window of the workers; must match num_ctx of the chosen variant",
    "workers.max_compactions": "maximum number of compactions per worker",
    "workers.timeout_minutes": "time limit per worker in minutes",
    "workers.max_tokens_per_run": "tokens a worker run may use before it is ended (0 = no limit); meant for paid models",
    "workers.max_per_team": "maximum number of workers of one team (orchestra team run)",
    "workers.harness": "program that runs the workers",
    "workers.roles.coder.model": "model of the coder role; without an entry it inherits workers.model",
    "workers.roles.worker.model": "model of the worker role; without an entry it inherits workers.model",
    "workers.roles.researcher.model": "model of the researcher role; without an entry it inherits workers.model",
    "services.ollama": "address of the Ollama server",
    "services.memory": "address of the memory service or \"none\"",
    "services.memory_key_file": "file with a bearer token for the memory service (mode 0600), empty = no sign-in",
    "services.search": "address of the web search or \"none\"",
    "ui.herdr": "Herdr usage: auto (check at runtime) or none",
}


# ---------------------------------------------------------------------------
# swappable building blocks (tests replace them)
# ---------------------------------------------------------------------------

def is_tty():
    """True when stdin is a terminal (then questions may be asked)."""
    isatty = getattr(sys.stdin, "isatty", None)
    try:
        return bool(isatty()) if callable(isatty) else False
    except (OSError, ValueError):
        return False


def read_input(text):
    """Ask `text` at the terminal; return the stripped text or None (Enter/EOF)."""
    try:
        answer = input(text)
    except EOFError:
        return None
    answer = answer.strip()
    return answer or None


def graphics_memory_mib():
    """Total graphics memory in MiB via nvidia-smi; None if the command is missing or returns nonsense."""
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
# detection
# ---------------------------------------------------------------------------

class Detection:
    """Result of detection: what is reachable and what suggestions follow from it."""

    def __init__(self):
        self.ollama_base = STANDARD_OLLAMA   # better suggestion for the Ollama address
        self.ollama_reachable = False
        self.model_names = []                     # names from /api/tags
        self.variants = []                   # [(model name, num_ctx or None)]
        self.memory_suggestion = "none"
        self.search_suggestion = "none"
        self.herdr = False
        self.graphics_mib = None                # only set when the Ollama server runs locally
        self.server_is_local = False
        self.messages = []                   # notes about detection


def _address_is_local(base):
    """True when the address points to this machine (not to another machine)."""
    try:
        host = urllib.parse.urlparse(base).hostname or ""
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1", "")


def _reachable(address, time_limit=TIME_LIMIT):
    """Whether a service answers at the address. An HTTP error (405 etc.) counts as reachable."""
    try:
        with urllib.request.urlopen(urllib.request.Request(address), timeout=time_limit):
            return True
    except urllib.error.HTTPError:
        return True  # The server is alive even when the request was wrong.
    except (urllib.error.URLError, OSError, ValueError):
        return False


def detect(old_values, time_limit=TIME_LIMIT):
    """Collect suggestions and notes from existing settings and reachable services."""
    detected = Detection()
    base = old_values.get("services.ollama")
    if isinstance(base, str) and base.startswith(("http://", "https://")):
        detected.ollama_base = base
    detected.server_is_local = _address_is_local(detected.ollama_base)

    # Ollama server: model list (/api/tags) and num_ctx per variant (/api/show).
    # The local graphics memory only counts when the Ollama server runs on this machine.
    if detected.server_is_local:
        detected.graphics_mib = graphics_memory_mib()
    if detected.graphics_mib is None and detected.server_is_local:
        detected.messages.append("Graphics memory: unknown (nvidia-smi missing or not evaluated).")
    try:
        tags = _ollama_request(detected.ollama_base, "/api/tags", None, time_limit)
        detected.model_names = [m.get("name") for m in tags.get("models", []) if isinstance(m, dict) and m.get("name")]
        detected.ollama_reachable = True
    except (urllib.error.URLError, OSError, ValueError) as exc:
        detected.messages.append(
            f"Ollama at {detected.ollama_base} not reachable ({exc}); "
            f"keeping the previous address and previous model ({old_values.get('workers.model')}).")

    if detected.ollama_reachable:
        for name in detected.model_names:
            try:
                show = _ollama_request(detected.ollama_base, "/api/show", {"name": name}, time_limit)
                detected.variants.append((name, _num_ctx_of_variant(show)))
            except (urllib.error.URLError, OSError, ValueError) as exc:
                detected.messages.append(f"Ollama {detected.ollama_base}: num_ctx not queryable for {name!r} ({exc}).")
                detected.variants.append((name, None))

    # Memory and search: previous address only as suggestion when reachable; otherwise "none"
    for key_names, field_name in (("services.memory", "memory_suggestion"), ("services.search", "search_suggestion")):
        value = old_values.get(key_names)
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            if _reachable(value, time_limit):
                setattr(detected, field_name, value)
            else:
                setattr(detected, field_name, "none")
                detected.messages.append(f"{key_names}: service at {value} not reachable; suggestion: \"none\".")
        else:
            setattr(detected, field_name, "none")

    detected.herdr = herdr_on_path()
    if not detected.server_is_local:
        detected.messages.append(
            "The Ollama server does not point to this machine; the local graphics memory "
            "says nothing about it and is not used as a basis.")
    return detected


# ---------------------------------------------------------------------------
# generate TOML
# ---------------------------------------------------------------------------

def _toml_value(value):
    """TOML representation of a value. Strings as JSON-escaped basic string (same pattern as orch_config.py)."""
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def render_toml(values, profile, target):
    """Text of the user config.toml: all keys, English comment, default values commented out."""
    measured = "measured (graphics card with 24 GB)" if profile == "mittel" else "not measured"
    header = [
        "# Orchestra — user configuration.",
        f"# Generated by `orchestra init` on {datetime.date.today().isoformat()} "
        f"(profile: {profile}, context {target} — {measured}).",
        "# Values set actively differ from the default; defaults are listed commented out.",
    ]
    lines = list(header)
    section = None
    for name in SCHEMA:
        group, _, short = name.rpartition(".")
        standard, value = SCHEMA[name].default, values.get(name)
        if group != section:
            section = group
            lines += ["", f"[{group}]"]
        lines.append(f"# {DESCRIPTION.get(name, name)}")
        if standard is None and value is None:
            lines.append(f"# {short} = {_toml_value(SCHEMA['workers.model'].default)}")
        elif value == standard:
            lines.append(f"# {short} = {_toml_value(standard)}")
        else:
            lines.append(f"{short} = {_toml_value(value)}")
    lines.append("")
    return "\n".join(lines)


def write_config(path, text):
    """Write text to path; the previous file is kept as .bak-<n>, without overwriting older ones.

    Returns: path of the backup or None (file newly created or content unchanged).
    """
    backup = None
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            if fh.read() == text:
                return None  # nothing to do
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
# command line
# ---------------------------------------------------------------------------

def _use():
    usage = [
        "usage: orchestra init [--yes] [--profil klein|mittel|groß]",
        "",
        "Writes the user configuration (path: user_config_path(), usually",
        "~/.config/orchestra/config.toml) and asks at most five things with a suggestion:",
        "Ollama address, worker model, memory address or none, search address or none,",
        "mode. Enter always accepts the suggested value.",
        "",
        "  --yes                 no questions, accept all suggestions (also without a terminal)",
        "  --profil klein        context 32768 — not measured",
        "            mittel      context 65536 — measured (graphics card with 24 GB) [default]",
        "            groß        context 131072 — not measured",
        "",
        "Without a terminal no questions are asked; an existing config.toml is only",
        "replaced with --yes (backup as .bak-<n>).",
    ]
    print("\n".join(usage), file=sys.stderr)


def _parse(argv):
    """Parse the command line. Returns (yes, profile); ValueError for unknown arguments."""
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
                raise ValueError("--profil expects a value (klein|mittel|groß)")
            profile = PROFILE_ALIAS.get(argv[i])
            if profile is None:
                raise ValueError(f"unknown profile {argv[i]!r}; allowed: klein, mittel, groß")
        elif arg.startswith("--profil="):
            profile = PROFILE_ALIAS.get(arg[len("--profil="):])
            if profile is None:
                raise ValueError(f"unknown profile {arg[len('--profil='):]!r}; allowed: klein, mittel, groß")
        elif arg in ("--hilfe", "--help", "-h"):
            raise SystemExit(0)
        else:
            raise ValueError(f"unknown argument {arg!r}")
        i += 1
    return yes, profile


def _ask_suggestion(text, suggestion):
    """Ask one question with a suggestion; Enter/empty answer accepts the suggestion."""
    answer = read_input(f"{text} [suggestion: {suggestion}]: ")
    return suggestion if answer is None else answer


def _check_address_input(answer, suggestion, allow_none=False):
    """Check input: accept it if valid, otherwise take the suggestion with a note."""
    if answer is None:
        return suggestion
    ok = answer.startswith(("http://", "https://")) or (allow_none and answer == "none")
    if ok:
        return answer
    print(f"Note: {answer!r} is not a valid address; suggestion {suggestion!r} accepted.", file=sys.stderr)
    return suggestion


def main(argv=None, env=None):
    """Command line: orchestra init [--yes] [--profil klein|mittel|groß]. Returns: exit code."""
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
        print("Aborted — nothing changed.", file=sys.stderr)
        return 130


def _setup(yes, profile, env):
    target = PROFILE_CONTEXT[profile]
    old = load_config(project=None, env=env)
    question_list = is_tty() and not yes

    # Replace an existing file? Ask first, so that a "no" avoids asking further questions.
    # Ask at the terminal (default no), without a terminal only with --yes.
    path = user_config_path(env)
    if os.path.exists(path):
        if not yes:
            if not is_tty():
                print(f"ERROR: {path} already exists; replace only with --yes.", file=sys.stderr)
                return 1
            answer = read_input(f"{path} already exists. Replace? [no/yes]: ")
            if answer is None or answer.lower() not in ("y", "yes"):
                print("Left unchanged — nothing written.")
                return 0

    # Ollama address first: models and context must come from the chosen server.
    if question_list:
        so_far = old.values["services.ollama"]
        old.values["services.ollama"] = _check_address_input(_ask_suggestion("Ollama address", so_far), so_far)

    detected = detect(old.values)

    # Summarize detection
    if detected.ollama_reachable:
        print(f"Ollama reachable at {detected.ollama_base}; models: {', '.join(detected.model_names) or '(none)'}.")
    for message in detected.messages:
        print(f"Note: {message}")
    if detected.server_is_local:
        graphics = f"{detected.graphics_mib} MiB" if detected.graphics_mib is not None else "unknown"
        print(f"Graphics memory (this machine): {graphics}.")
    print(f"Herdr in PATH: {'yes' if detected.herdr else 'no'}.")
    measured = "measured (graphics card with 24 GB)" if profile == "mittel" else "not measured"
    print(f"Profile {profile}: context {target} — {measured}.")

    # Determine worker model and context
    model = old.values["workers.model"]  # previous model as suggestion/fallback
    context = target
    if detected.ollama_reachable:
        matching = [name for name, ctx in detected.variants if ctx == target]
        if not matching:
            _report_no_variant(detected, profile, target, old.values)
            return 1
        if model.removeprefix("ollama/") not in matching:   # keep a fitting previous model
            model = f"ollama/{matching[0]}"
        suggestion_model = model
    else:
        suggestion_model = model
        print("Ollama not reachable: keeping the previous model; num_ctx of the variant "
              "could not be checked.")

    # Worker model: if the user types a model whose num_ctx != profile context,
    # the context is adjusted to the variant (to keep the invariants of the generated file).
    if question_list:
        user_input = _ask_suggestion("Model of the workers (ollama/<name>)", suggestion_model)
        if user_input:
            model = user_input if "/" in user_input else f"ollama/{user_input}"
            if detected.ollama_reachable and model.startswith("ollama/"):
                short = model[len("ollama/"):]
                ctx = _num_ctx_from_variant(detected, short)
                if ctx is not None and ctx != target:
                    context = ctx
                    print(f"Note: context adjusted to num_ctx={ctx} of variant {short!r}.")
    workers_model_final = model

    # Memory and search
    memory = detected.memory_suggestion
    search_url = detected.search_suggestion
    if question_list:
        memory = _check_address_input(_ask_suggestion('Memory address or "none"', memory), memory, allow_none=True)
        search_url = _check_address_input(_ask_suggestion('Search address or "none"', search_url), search_url, allow_none=True)

    # Mode
    mode = old.values["master.mode"]
    if not (isinstance(mode, str) and mode in MODES):
        mode = "ausgewogen"
    if question_list:
        options = ", ".join(f"{m} ({MODE_EXPLANATIONS[m]})" for m in MODES)
        user_input = _ask_suggestion(f"Mode — {options}", mode)
        if user_input in MODES:
            mode = user_input
        elif user_input is not None:
            print(f"Note: {user_input!r} is not a mode ({', '.join(MODES)}); suggestion {mode!r} accepted.",
                  file=sys.stderr)

    # ui.herdr: "none" only as an active deviation when Herdr is not in the PATH.
    herdr = "none" if not detected.herdr else "auto"

    # Own settings from config.toml and orchestra.env stay, as far as the setup does not redetermine them.
    values = {name: old.values[name] if old.origin[name] in (USER_CONFIG, ENV_FILE) else sch.default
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

    # The generated file must be readable by load_config() without errors.
    after_mtime = load_config(project=None, env=env)
    errors = [m["text"] for m in after_mtime.errors]
    if errors:
        for error_text in errors:
            print(f"ERROR: {error_text}", file=sys.stderr)
        print(f"{path} was written, but is faulty — see above.", file=sys.stderr)
        return 1

    print(f"Configuration written: {path}")
    if backup:
        print(f"Previous version saved as: {backup}")
    print("Next steps:")
    print("  orchestra config check")
    print("  orchestra config apply")
    return 0


def _num_ctx_from_variant(detected, short):
    """num_ctx of a model variant from detection; None if unknown/not on the server."""
    for name, ctx in detected.variants:
        if name == short or (":" not in short and name == f"{short}:latest"):
            return ctx
    return None


def _report_no_variant(detected, profile, target, old_values):
    """Abort when there is no variant with a fitting num_ctx for the profile; name the command."""
    base_dir = str(old_values.get("workers.model") or "qwen4:latest")
    if base_dir.startswith("ollama/"):
        base_dir = base_dir[len("ollama/"):]
    base_without_tag = base_dir.split(":")[0]
    new = f"{base_without_tag}-ctx{target}"
    print(f"ERROR: {detected.ollama_base} has no variant with num_ctx={target} "
          f"(profile {profile}); nothing written.", file=sys.stderr)
    print("Create one like this:", file=sys.stderr)
    print(f"  printf 'FROM {base_dir}\\nPARAMETER num_ctx {target}\\n' > Modelfile "
          f"&& ollama create {new} -f Modelfile", file=sys.stderr)
    print(f"Then run orchestra init again; the new variant {new!r} will be available as a suggestion.",
          file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
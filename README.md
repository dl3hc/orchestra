# Orchestra: Claude as master, local workers with Ollama

**One interface:** `orchestra` opens a Herdr session (terminal UI). Claude Code runs inside it as the master.
Claude plans, decides, reviews, and starts local workers (OpenCode with qwen4) in their own panes to do the work.
Everything is visible, you can take over at any time, and it survives SSH disconnects.

```
┌──────────── Herdr (session "orchestra") ───────────────────────────────────────┐
│ Pane: Claude Code = MASTER (Frontier)  │ Pane: coder  t1-…  (OpenCode, qwen4)  │
│  plans · decides · reviews             │ Pane: researcher t2-…  (web research) │
│  writes memory · approvals             │ Pane: worker t3-…                     │
└────────────────────────────────────────────────────────────────────────────────┘
        │ reads/writes                           │ reads
        ▼                                        ▼
   Neo4j-Memory (:8000)  ◄───────────────────────┘        Ollama (:11434) qwen4_64k
```

| Role | Who | Tasks |
|---|---|---|
| **Master** | Claude (Frontier) | planning, architecture and design, heavy reasoning, **review and approval of every worker result**, writing memory |
| `read` | OpenCode + local model | analysis of code, logs and documents, changes nothing |
| `research` (`researcher`) | OpenCode + local model | online research with sources |
| `write` (`worker`) | OpenCode + local model | simpler tasks (docs, scripts, changes) |
| `coder` | OpenCode + local model | clearly specified code tasks, including tests |

## Quick start
```bash
curl -fsSL https://raw.githubusercontent.com/dl3hc/orchestra/main/install.sh | bash   # install; checks at the end with orchestra doctor
orchestra init            # create the settings with a few questions (~/.config/orchestra/config.toml)
orchestra config check    # check the configuration
orchestra config apply    # apply it to the OpenCode configuration
orchestra                 # in the project: open the Herdr session
```

## Install (Linux; Windows: in WSL2)
Linux and Windows with WSL2 are supported. **macOS is not tested:** `orchestra cancel` needs /proc,
which does not exist there. That is why we do not promise macOS.
```bash
curl -fsSL https://raw.githubusercontent.com/dl3hc/orchestra/main/install.sh | bash   # clones to ~/.local/share/orchestra
# Ollama/Memory on another machine? Just give the addresses:
curl -fsSL https://raw.githubusercontent.com/dl3hc/orchestra/main/install.sh | bash -s -- \
  --ollama http://localhost:11434 --memory http://localhost:8000/mcp/ --searxng http://localhost:8888
# or the classic way: git clone https://github.com/dl3hc/orchestra ~/orchestra && ~/orchestra/install.sh
```
The installer is idempotent, so you can run it again at any time. It
- installs Claude Code, OpenCode, and Herdr if needed,
- creates `qwen4_64k` in Ollama,
- sets up SearXNG locally: via Docker, or without usable Docker as a systemd user service (without root),
- links the configuration; it backs up existing files first as `*.bak-<date>`,
- and checks everything at the end with `orchestra doctor`.

**Only the three addresses** (Ollama, memory, SearXNG) are machine-specific; you give them to `install.sh`.
The installer writes them into `~/.config/opencode/opencode.jsonc` (a copy of the template
`config/opencode/opencode.jsonc`) and saves them in `~/.config/orchestra/orchestra.env`.
Everything else is identical on all machines and lives in the repo. After changes to the template: run `install.sh` again.

**Windows:** the next section explains how to set up WSL2.

### Windows with WSL2
Orchestra does not run natively under Windows (PowerShell): it needs Bash and Unix file locks.
Under WSL2 it runs like under Linux (tested).

**Set up WSL:** open PowerShell as administrator, then:
```powershell
wsl --install -d Ubuntu       # restart Windows afterwards
# Do not want Ubuntu on C:? Instead (needs a current WSL, run `wsl --update` first):
wsl --install -d Ubuntu --location D:\WSL\Ubuntu
# already installed? Move it:
wsl --shutdown
wsl --manage Ubuntu --move D:\WSL\Ubuntu
```
Start Ubuntu: Start menu "Ubuntu" or `wsl -d Ubuntu` in PowerShell / Windows Terminal. On the first
start you create the Linux user and the password. `wsl -d Ubuntu --cd ~` starts in the Linux home.

**Requirements in Ubuntu:** `git`, `curl`, `python3`, and Node.js >= 22 (the version from the
Ubuntu packages is often too old). Docker is not required: without Docker,
the web search runs as a systemd user service (systemd is on in current Ubuntu under WSL2).

**Install:** as under Linux. Ollama and memory on another machine? Just give the addresses:
```bash
curl -fsSL https://raw.githubusercontent.com/dl3hc/orchestra/main/install.sh | bash -s -- \
  --ollama http://<server>:11434 --memory http://<server>:8000/mcp/ --searxng local
# without web search: --searxng none
```
Then `orchestra doctor`. Claude Code needs its own login under WSL.

Programs installed under Windows (`/mnt/c/…`, e.g. OpenCode via npm) do not count in WSL: they read the
Windows configuration and do not know the worker roles (`Agent not found: "worker"`). The installer
ignores them and installs the Linux versions.

**Services on another machine:** If memory there listens only on 127.0.0.1, bring it in via an SSH tunnel
from WSL and keep the tunnel open (own window): `ssh -N -L 8000:127.0.0.1:8000 <user>@<server>`.
And give install.sh `--memory http://127.0.0.1:8000/mcp/` for it. WSL has its own `~/.ssh`: the
key must be there. A tunnel that runs under Windows is not reachable from WSL via 127.0.0.1 by default.

**Files:** Windows drives live in WSL under `/mnt/c` and `/mnt/d`; you see WSL files in Explorer
at `\\wsl$\Ubuntu\home\<name>`. Better keep projects in the Linux home: `/mnt/c` is much slower, and
CRLF line endings and file permissions cause more trouble there.

## Using
```bash
cd ~/projects/my-project       # in the project to work on
orchestra                      # open Herdr (or reconnect)
orchestra master               # in the first pane: Claude as master (or ctrl+b alt+c for a new pane)
```
Then just write the brief to Claude; you do not have to type `/orchestra` (in a normal `claude`,
`/orchestra <brief>` still works). Claude breaks the brief into tasks, starts workers in their own panes, and
checks their results. For critical steps (push, merge, deploy, delete) it asks you.

| Start | What is loaded | Start context |
|---|---|---|
| `orchestra master` | own prompt `config/claude/master.md`, Bash/Read/Edit/Write, memory, settings, and the project's `CLAUDE.md` | about 18,000 tokens |
| `orchestra master --full` | plus everything from your Claude Code: user settings, memory rules in full text, skills, subagents, web search, all connectors | about 46,000 tokens or more |

The start context counts again on **every** call, that is why lean is the default. You save the most with one
session per brief (then `/clear`).

Problems? `orchestra doctor` shows what is missing or not reachable. At the end it makes a real short call to
OpenCode with a fresh start (`--standalone`), so it also reports start errors like "Unsupported package". This
usually takes a few seconds, at most 120 (change with `ORCHESTRA_DOCTOR_TIMEOUT`).

Useful in Herdr: `ctrl+b alt+s` shows the status of all tasks, `ctrl+b alt+o` opens OpenCode directly,
`ctrl+b x` closes a pane.

**Exit or just detach:**
| What | How |
|---|---|
| Detach, everything keeps running (also running workers) | `ctrl+b q`, closing the terminal works too |
| Reconnect | `orchestra` |
| Exit completely (all panes, Claude, workers) | `orchestra stop` |
| Stop the web search (SearXNG) | Docker: `docker compose -f ~/.config/orchestra/searxng/compose.yml down`; user service: `systemctl --user disable --now orchestra-searxng` |

Started worker tasks are not lost when you exit: their state is in `.orchestra/<task>/handoff.md`,
and restarting the same task continues there.

Every brief runs as its own background command with its own folder `.orchestra/<task>/` (log, pid, run state).
To start one by hand (Claude normally does this for you):
```bash
orchestra run coder t1-login "Implement …" --check "pytest -q"   # start, wait, check, short report
orchestra worker coder t1-login "Implement …"                    # just start
orchestra wait t1-login
orchestra watch t1-login     # follow the output live
orchestra status             # one sentence per task: waiting, running, or result
orchestra cancel t1-login    # end worker and supervisor, waiting ones too; no restart
orchestra stats              # runs and metrics from the run log; --task <name> filters one task
```

`orchestra run` runs the command from `--check` after the worker. If it fails, the worker gets the output and
tries again (at most `--retries`, default 2), without Claude having to read anything. `--output <file>` sets
where the worker writes its result; if it is missing at the end, the worker tries again as with `--check`.
`--after <task>[,<task>]` starts only if all named predecessor tasks of the same project are DONE, otherwise
not (exit 6). The short report (at most 6,000 characters) names the result, warnings (deleted files, removed
or skipped tests), changed files, and the handoff. Exit codes of `run`: 0 done (DONE), 1 crashed (FAILED),
2 blocked (BLOCKED), 3 acceptance failed, 4 time up (timeout), 5 cancelled (cancel), 6 skipped
(--after: predecessor not DONE).

View settings: `orchestra config show` shows every value with its origin, `orchestra config check` reports
errors. Where the values come from: the section "Configuration".

## Memory (Neo4j via MCP)
The memory is **global for all projects**; no project folder needs its own rules or docs for it:

| Who | Access | Where the rules come from |
|---|---|---|
| Master (Claude) | read and write | `config/claude/master.md` (short version); with `--full` and in normal Claude Code: `~/.claude/rules/memory/*.md` |
| Worker (OpenCode) | read only (write tools are blocked) | `~/.config/opencode/AGENTS.md`; they suggest knowledge in the handoff |

`install.sh` sets this up: it registers the `neo4j-memory` MCP server for Claude, copies the rules to
`~/.claude/rules/memory/`, and adds hooks to `~/.claude/settings.json`: search memory before glob/grep, and
`tools/memory_hook.py` reminds you to write back. If unsaved work is pending after an answer, the reminder is
attached to your next message and costs no extra call; only after a lot of work the hook asks right away. If the
session ends first, it stores the last answers in `~/.local/state/orchestra/memory/` and reports them at the next
start. Other settings and hooks
stay untouched; a backup is kept next to it as `settings.json.bak-<date>`.
Changing rules: edit `config/claude/rules/memory/` **and** the short version in `config/claude/master.md`, then run `install.sh` again.
Turning memory off (`install.sh --memory none`) removes the `neo4j-memory` MCP entry and the rules this repo shipped (a rule you changed yourself is kept as `*.bak-<date>`; your own files in that folder stay).

A project only needs its own `CLAUDE.md` if it has **project-specific** conventions
(build, code style); the memory rules do not belong there.

## Board (self-hosted Vikunja), optional
Put tasks on a board and work with their master from your phone. An extension: nothing else in Orchestra changes, and it is **off**
until `board.url` is set. Create a bot account, share the project with it (read and write) and give its token these rights only:
tasks and comments read/create/update; projects, views and columns read, columns create/update; `other: user`. No delete rights.

```toml
[board]                                       # ~/.config/orchestra/config.toml
url = "http://vikunja.lan:3456"               # "none" = off (default)
key_file = "~/.config/orchestra/keys/vikunja" # the token, mode 0600
project = 1                                   # Vikunja project id
owner_id = 1                                  # your user id: only your comments count
notify_url = "none"                           # your own ntfy topic; gets a neutral text and the link, no content
[board.projects]
my-service = "/home/me/my-service"            # the only folders a card may name
```

`orchestra board setup` creates missing columns, `board check` tests everything, `board run` is the bridge (one per machine), `board status`
lists its cards. More settings: `interval`, `max_masters`, `turn_minutes`, `max_turns` (per card in 24 hours), `quota_percent`, `permission_mode`, `[board.column]`.

- **Start:** comment `ok`, `go`, `los` or `freigegeben`. If the text changes afterwards, approve again. With several projects the card needs a line
  `Projekt: <name>`.
- **Work:** questions and results appear as comments and the card moves to "Waiting for you". Any comment of yours continues the same session,
  `stop` ends the current turn. After a finished result `ok` closes the card; a later comment opens it again.
- **Fields:** priority and due date decide what starts first, before the start date nothing begins. The bridge fills in assignee (the bot while it works, you
  when the card waits for you), progress (from the steps), an empty start date and the end date. A label with the name of a project works like the `Projekt:`
  line. A repeating card opens again after your `ok` with new dates; every round needs its own approval. The token also needs the right to create and
  delete assignees.
- **Subtasks:** if a card needs several workers, the master shows each as a subtask with its priority; the bridge moves it along with the worker.
  An `ok` there starts nothing, comments belong on the main card. The token needs the right to create task relations for this.
- **Progress:** one comment per turn, updated in place: at most five steps in plain words and the number of workers. It shrinks to one line at the end.
- **Claude quota:** every result shows it, the comment `usage` asks for it (uses up nothing). From `quota_percent` (80) of the 5 hours or the week on,
  or if it cannot be read, nothing starts without another `ok`. It is checked before a turn, not during it.
- **Computer and board:** a session is worked on by one side at a time, and only you hand it over. Tell the master at the computer to run
  `orchestra board handover`, then close it with `/exit`; your comments continue it. Back at the computer: `orchestra board take <card id>`.
  `orchestra board attach` only shows the progress of an open session on a card.
- **Privacy:** what a master reads goes to Anthropic, the card text included. Cards labelled `lokal` or `local` are never given to it.

## Configuration: which file for what
| What to change? | File |
|---|---|
| Which model a profile uses, providers, cloud models | `~/.config/orchestra/config.toml`, see "Models and providers" |
| Role description and permissions | `config/opencode/agents/<role>.md` |
| Worker prompts: rules for all (handoff, limits) | `config/opencode/AGENTS.md` |
| Addresses of this machine, mode, worker limits | `~/.config/orchestra/orchestra.env` (created by install.sh) and `~/.config/orchestra/config.toml` (created by `orchestra init`) |
| Forbidden commands, model context limit, MCP tools | `config/opencode/opencode.jsonc` (template, then `orchestra config apply`) |
| Master prompt: workflow, review duty, approvals | `config/claude/master.md` (default), `config/claude/skills/orchestra/SKILL.md` (`--full` and `/orchestra`) |
| Memory rules / memory hooks | `config/claude/rules/memory/` / `config/claude/memory-hooks.json` |
| Key bindings, notifications | `config/herdr/config.toml` |
| GitHub PR review (PR-Agent with Claude) | `config/github/` → copy into the target repo |

### Models and providers
Every worker runs with a **profile** that sets its permissions. The profile leads to a model, the model to a provider:

| Profile | May | Short name |
|---|---|---|
| `read` | read and analyze; edits only in `.orchestra/` | |
| `research` | the same, plus web search | `researcher` |
| `write` | change files | `worker`, `coder` (with coding rules) |

The edit tool is blocked for `read` and `research`; shell commands are not. If files of a git project still changed,
the run counts as failed (exit 3); nothing is discarded. If another worker ran at the same time, it is only a warning.

Without the following sections everything uses `workers.model` on the Ollama server. They are only valid in your
own `~/.config/orchestra/config.toml`; a project file cannot set providers, models, keys or the memory.

```toml
# Ollama: exists already as provider "ollama" (address: services.ollama)
[models.qwen]
provider = "ollama"
name = "qwen4_64k:latest"
context = 65536                # must match num_ctx of the variant

# A local server with the OpenAI interface (llama.cpp, vLLM, LM Studio)
[providers.gpu-box]
type = "openai-compatible"
url = "http://192.168.1.20:8000/v1"

[models.local-coder]
provider = "gpu-box"
name = "my-model"
context = 131072

# A cloud provider: costs money, and briefs and the files read are sent there
[providers.cloud]
type = "anthropic"             # or openai-compatible
url = "https://api.anthropic.com/v1"
key_file = "~/.config/orchestra/keys/cloud"   # only the key, chmod 600
max_parallel = 3               # own slots, does not wait for the graphics card

[models.big]
provider = "cloud"
name = "<model name of the provider>"
context = 200000
output = 32000                 # tokens per answer
compaction_buffer = "15%"      # reserve at which OpenCode summarizes
compaction_keep = 12000        # tokens kept verbatim afterwards

[profiles]
write = "qwen"
read = "big"

[workers]
max_tokens_per_run = 500000    # ends a run that used more (0 = no limit)
```

```bash
orchestra model list                 # models, provider (local or cloud), profiles
orchestra model test big             # server reachable, model listed, tool use works (real call)
orchestra model use read big         # change a profile and apply it
orchestra run write t1 "…" --model big   # only this run
orchestra memory test                # connection, tools, search; writes nothing
orchestra memory set <url|none>      # change the memory everywhere
```

`worker` and `coder` follow `write`, `researcher` follows `research`, unless they have their own entry. The older form
(`workers.model`, `workers.context`, `workers.roles.*.model`) keeps working; `orchestra config migrate` writes it as
`[models]` and `[profiles]` and keeps a backup.

Orchestra never switches from a local to a cloud model on its own. `orchestra config check` reports broken
references, readable key files, and compaction values that cannot work.

### Teams
For one goal the master can describe several workers in a file. The program checks it without a model and then runs it:

```json
{"name": "config", "goal": "All modules load settings through the new module.",
 "workers": [
   {"name": "explore", "profile": "read", "brief": "Find all modules that load settings, with their test file.",
    "result": "places.json", "fields": {"file": "text", "test": "text"}, "check": "python3 -m json.tool {result}"},
   {"name": "convert", "profile": "write", "for_each": "explore", "brief": "Convert {item.file} to the new module.",
    "check": "python3 -m pytest -q {item.test}"},
   {"name": "review", "profile": "read", "after": ["convert"], "brief": "Look for changed behavior.",
    "result": "findings.md", "check": "test -s {result}"}]}
```

```bash
orchestra team check team.json            # names every mistake by field: profiles, circles, missing checks, …
orchestra team run team.json              # one report at the end; --continue keeps finished, unchanged workers
orchestra scout t1 "Where is … decided?"  # explore read-only; every file:line in the answer is checked
orchestra scout --project                 # .orchestra/overview.md, read by every later worker of the project
orchestra split t1                        # propose two to four parts for a task that was too large; --start runs them
```

`for_each` starts one worker per element of a checked result list. Values only reach a check command if they are plain
names; anything with a shell meaning stops the team. Workers that write run one after the other. At most 30 workers
(`workers.max_per_team`). Whether teams beat single tasks has not been measured yet, so they are an option, not the default.

### config.toml: example
`orchestra init` creates `~/.config/orchestra/config.toml` (at most five questions, each with a suggestion;
Enter accepts the suggestion). Without a terminal no questions are asked; `--yes` accepts all suggestions.
Profiles only set the context: `--profil klein` (32768, not measured), `mittel` (65536, measured, 24 GB
graphics card), `groß` (131072, not measured). The file needs Python 3.11 (tomllib); without it everything else works.

```toml
[master]
mode = "ausgewogen"            # sparsam | ausgewogen | schnell

[workers]
max_parallel = 1               # this many workers run at once
model = "ollama/qwen4_64k:latest"
context = 65536
max_compactions = 3            # compaction limit, see below
timeout_minutes = 60

[services]
ollama = "http://127.0.0.1:11434"
memory = "http://127.0.0.1:8000/mcp/"   # also "none"
search = "http://127.0.0.1:8888"         # also "none"
```

### Order of the sources
The later one wins:
1. defaults (in `tools/orch_config.py`)
2. `~/.config/orchestra/orchestra.env` — machine-specific addresses, created by install.sh. Still applies;
   read only as text (KEY=VALUE), never executed and never changed.
3. `~/.config/orchestra/config.toml` — user configuration, created by `orchestra init`.
4. `<project>/.orchestra/config.toml` — project file. May only set `master.mode`, `workers.max_compactions` and
   `workers.timeout_minutes`; everything else is ignored and reported. Reason: a foreign repository
   should not be able to redirect addresses or models.
5. environment variables: `ORCHESTRA_MAX_WORKERS`, `ORCHESTRA_MAX_COMPACTIONS`, `ORCHESTRA_OLLAMA_URL`,
   `ORCHESTRA_MEMORY_URL`, `SEARXNG_URL`.

After a model change (or a change that affects OpenCode) run `orchestra config apply`:
it generates `~/.config/opencode/opencode.jsonc` from the template and the current configuration.

### Modes and compaction limit
`orchestra mode [sparsam|ausgewogen|schnell]` shows or changes the mode for the current project.
The default is **ausgewogen** (balanced):
| Mode | What the master does |
|---|---|
| sparsam (economical) | saves quota: does only small things itself, otherwise waits for the workers |
| ausgewogen (balanced) | uses waiting times for independent work (acceptance, queuing the next briefs), with a token budget per brief |
| schnell (fast) | takes over what holds up other steps, and uses more quota |

The budget (`master.budget_tokens`, default 30,000 new tokens per brief in the ausgewogen mode) is a
starting value; the extra consumption is not measured yet. The short report of `orchestra run` names the consumption.

Compaction limit: `workers.max_compactions`, default 3. If a worker compacts more often than that, the
brief counts as too large and the worker stops with BLOCKED — unless its result grows from one compaction to the
next. Even then it stops after 5.

## Context length (measured)
Measured on the Ollama server (GPU ~24 GB): qwen4 with 64k context fits entirely in VRAM and writes faster than with
128k (about 108 tok/s); smaller contexts become slower and less accurate through compactions. All tables:
[docs/measurements.md](docs/measurements.md).

## Parallel workers (measured)
Measured: Ollama processes concurrent requests here one after another; two workers together were about
10% slower per token than one alone. That is why one worker is the default for now. All tables:
[docs/measurements.md](docs/measurements.md).

## Web search (SearXNG)
SearXNG is a **meta search engine**. It does not search the web itself; it queries Google, Bing,
DuckDuckGo, Brave, Wikipedia, GitHub, StackOverflow and others at the same time and combines the hits.
The result quality therefore essentially matches these search engines, often with broader coverage. No tracking,
no API key, no cost.
Limitation: the sources (above all Google) occasionally throttle or block automated queries. Then
individual sources drop out for a while, and SearXNG delivers the hits of the remaining ones. For a single user
with moderate volume this is rarely a problem. For a very large number of queries a paid search API service would be more stable.

## Self-improvement
`orchestra improve [--session ID] [--measure-only]` reconciles a session with the goals in `self-improvement.md`:
first measure without a model call, then ask a worker to evaluate. It writes the reconciliation to
`<state>/improvement/<session>/reconciliation.md` and, only on failed runs or missed goals, starts a
worker (`orchestra run worker self_evaluation`) that collects evidence. It never changes code or prompts itself.
`/self-improvement` in Claude Code does the same: the master starts `orchestra improve` in the background, checks
every suggestion against its evidence, and proposes at most three changes to you. **Every change needs your approval.**

If at least two tasks failed in a session, the short report asks the master to run the evaluation once
after the last task.

What happens automatically: every worker attempt is recorded in the run log (start, end, result; file
`~/.local/state/orchestra/runs.jsonl`, lives only on this machine). `orchestra stats` computes the metrics
from it. Entries older than 90 days are removed when a run starts. `orchestra stats --task <name>`
shows only the runs of one task: name exactly (no partial match), combinable with `--session` and `--json`;
same-named tasks from several projects appear together. With `--task` the master tokens per brief are not
measurable — the session's tokens cannot be attributed to a single task.

### Benchmark: measuring changes
Whether a change to Orchestra, the model, or the settings helps is shown by a fixed set of cases:

```bash
python3 tools/bench_suite.py run ~/bench --round before       # each case 3 times, via orchestra run
python3 tools/bench_suite.py run ~/bench --round after         # after the change
python3 tools/bench_suite.py compare ~/bench/before ~/bench/after   # or with --json
```

- **Selection:** `--repetitions N`, `--only name,name`, `--group open|held-out|all`, `--timeout S`. Held-out
  cases are there to confirm: do not tune to them. `--opencode-config FILE` tests other OpenCode settings for one round.
- **Interrupting:** Ctrl-C also ends the running worker. The same call continues the round. With a different
  Orchestra state or other settings you need a new `--round`.
- **Concurrent work:** during a repetition the benchmark holds all worker slots. Normal workers wait that long and
  get their turn between two repetitions. The benchmark writes to its own run log, so `orchestra stats` stays untainted.
- **Result folder:** must lie outside every git repo, otherwise the worker would see foreign files.
- **What is not measurable** stands as `null`, never as 0.

Cases live in `benchmark/cases/<name>/`; private ones in an extra folder that `--cases FOLDER` loads in addition:

| File | Content |
|---|---|
| `brief.md` | text for the worker |
| `start_state/` | files with which every repetition starts fresh |
| `case.json` | `name`, `role`, `check_command` (visible, as `--check`; or `null`), `time_limit_s`, `group`; optional `output` (`--output`), `expected_status` (`DONE`/`BLOCKED`), `needs_network` |
| `check/check.py` | hidden final check, gets the worker folder as its argument: exit 0 passed, 1 failed, otherwise check broken |
| `solution/` | reference solution, only for the case's tests |

The benchmark never copies the final check and the solution into the worker folder. But it is no sandbox: a worker that
deliberately searches the disk could find them.

## Limits / open
- **Tested in practice** (Linux laptop, Ollama): OpenCode 2.6.4 with qwen4_128k, workers in their own Herdr panes
  (v0.9.5), `orchestra worker/wait`, memory (read only), handoff file, and web search via SearXNG (`mcp-searxng`).
- **SearXNG:** DuckDuckGo answered with a CAPTCHA at times during the test, but the search still delivered hits.
- **One GPU:** parallel workers share Ollama and bring hardly any speed, see "Parallel workers".
- **Isolation:** workers run without containers. The deny list in `opencode.jsonc` blocks destructive things.

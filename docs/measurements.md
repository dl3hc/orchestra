# Orchestra: Measurements

Measured tables from the README, moved here. All values carried over unchanged.

## Context length (measured on 2026-12-19 on the Ollama server, GPU ~24 GB)
Measured with a fresh, non-cached prompt; "first token" = waiting time until the answer begins.

| Model, num_ctx | Prompt 25k | Prompt 50k | Prompt 92k | in VRAM |
|---|---|---|---|---|
| qwen4 (56B), 128k | 68 tok/s, first token 16 s | 64 tok/s, 19 s | **63 tok/s, 37 s** | 21/36 GB (rest on CPU) |
| **qwen4, 64k** ← chosen | ~108 tok/s | – | – | fully |
| qwen3-coder 30B, 64k | 54 tok/s, 14 s | 34 tok/s, 24 s | – | fully |
| qwen3-coder 30B, 128k | 53 tok/s | 31 tok/s | 19 tok/s, 50 s | 24.2/24.6 GB |
| qwen3.8 27B, 128k | 30 tok/s, 28 s | 26 tok/s, 54 s | 21 tok/s, 115 s | fully |

**Decision:** qwen4 with 64k context for all roles. It then fits entirely in VRAM and writes faster than with 128k.
If the context runs out, OpenCode compacts and keeps working. Measured with a context-heavy brief
(30 reports, 90 fields), two runs each without pre-emptive compaction:

| Context | tok/s in the worker | Compactions | correct fields |
|---|---|---|---|
| 128k | 87 / 81 | 0 / 1 | 90 / 90 |
| **64k** | 126 / 125 | 4 / 2 | 90 / 90 |
| 32k (1 run, with headroom) | – | 10 | 82 |
| 16k (1 run, with headroom) | – | 7 | aborted |

Many compactions cost accuracy, therefore `workers.max_compactions` limits them (default 3). Pre-emptive compaction is
off (`"background": false`), because the worker stood still for up to 59 s while it ran. At 64k, do **not** set `num_batch` to 2048:
the model then no longer fits in VRAM, and writing drops from 108 to 55 tok/s.
Measure again: `tools/bench_ctx.py` (speed) and `tools/bench_suite.py` (whole briefs, see README, "Benchmark").

## Parallel workers (measured on 2026-12-19 on the Ollama server)
**One worker for now** (enforced with `ORCHESTRA_MAX_WORKERS=1`). A second one only pays off if one of them waits a lot for something other than the
model (web pages, long test runs). From three on, only the queue grows longer.

Ollama processes concurrent requests one after another here. 400 output tokens each, short prompt, 2 rounds:

| Concurrent requests | Total throughput | last answer done after |
|---|---|---|
| 1 | 69–70 tok/s | 6 s |
| 2 | 71–75 tok/s | 11 s |
| 3 | 70–72 tok/s | 17 s |

Two small coder tasks (each one Python module with tests), first one after another, then at the same time:

| Round | one after another (sum) | at the same time (until both done) |
|---|---|---|
| 1 | 132 s, 9,822 tokens | 92 s, 6,645 tokens |
| 2 | 74 s, 5,735 tokens | 210 s, 13,869 tokens |
| **Total throughput** | **76 tok/s** | **68 tok/s** |

The runtimes alone are not comparable: the same model writes twice as much for one brief as for the
next. Per token, two workers together were not faster, but about 10% slower, and each individual one ran
only about half as fast. It is only two rounds, so the 10% is a rough value.

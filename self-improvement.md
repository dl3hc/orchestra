# Self-improvement: goal and state

This file records what Orchestra should achieve, and the target values of the metrics.
It is public: no project names, no paths, no task texts and no log excerpts from
sessions — this rule applies to this file.
`orchestra improve` only reads the table under "Metrics" and never changes it;
a human enters measured values by hand after a session.

## Goal

The master plans, decides, accepts and works along instead of waiting;
local workers execute. The yardstick: fewer failures and less quota
with the same quality of results.

## Metrics

| Key | Meaning | Direction | Target | Last measured value |
|---|---|---|---|---|
| `first_try_accepted` | Share of tasks that pass acceptance on the first attempt | at_least | 80 % | 50 % (3 of 6) |
| `blocked_by_compaction_limit` | Share of finished runs that fail at the compaction limit | at_most | 5 % | 25 % (2 of 8) |
| `lost_worker_time` | Share of the total worker time spent in runs without a usable result | at_most | 10 % | 55 % |
| `master_tokens_per_task` | Tokens read by the master per completed task | decreasing | (no target) | 2.5 M |

Baseline: one session with eight runs, measured with the state before the rebuild (limit 5, no progress check),
intentional aborts not counted. The tokens include content read repeatedly from the cache.

## Open weaknesses

- Tasks cut too large: 2 of 6 tasks ended at the compaction limit.
- Run aborts while summarizing or at the output limit: 2 runs.

## Decisions

Adopted or discarded changes are listed here: short, with the measured result.

- (none yet)

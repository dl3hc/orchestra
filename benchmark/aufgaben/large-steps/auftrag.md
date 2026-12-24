# Task: evaluate eight handbooks

Read all files `handbooks/handbook-1.md` to `handbook-8.md` completely, one after the other. Each file fits into
a single read call without `limit`. Do not use a script or grep: the facts are worded freely, and there are
outdated values of the same kind.

Record for each handbook what applies in the end:
- `owner`: the person who is responsible for the system
- `go_live`: the final launch date as `YYYY-MM-DD`
- `region`: the region where the rollout starts

Write the result to `results/result.json`:
`{"handbook-1": {"owner": "First Last", "go_live": "2025-01-31", "region": "..."}, ...}`

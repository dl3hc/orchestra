# Task: evaluate 30 reports

Read all 30 files `docs/report-*.md` completely and one by one with the
read tool (no script, no grep: the information is phrased freely, and there
are decoys).

Note for each report: responsible person, current error code, decided
measure. Record the results in the handoff after every 5 reports at the latest.

Result to `result/result.json`:
`{"report-01": {"person": "First name Last name", "code": "E-1234", "measure": "…"}, …}`.

The 8 possible measures (verbatim):
1. a weekly review
2. mandatory automated tests
3. a documentation requirement
4. an audit of access permissions
5. a regular training session
6. enhanced monitoring
7. a process simplification
8. a revised backup strategy
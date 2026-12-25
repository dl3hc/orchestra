# Task: evaluate 40 meeting minutes

Read all files `minutes/minutes-01.md` through `minutes-40.md` in full
(no script, no grep: the facts are phrased freely, and there are decoys).

Record for each set of minutes:
- `person`: who takes over the task in the end
- `date`: the finally agreed date, as `YYYY-MM-DD`
- `subproject`: the affected subproject

Result in `result/result.json`:
`{"minutes-01": {"person": "First Last", "date": "2025-01-31", "subproject": "…"}, …}`.

The 8 possible subprojects (verbatim):
1. Data Migration
2. User Interface
3. API Integration
4. Permissions Model
5. Reporting
6. Archiving
7. Test Automation
8. Documentation Portal

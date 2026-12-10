# Known issues

A running tally of open problems, most important first. Listing one isn't a request to fix it.

## Priority

Every row has a priority, and the table is always sorted by it: P1 first, then by ID within a priority. A new row goes in its place, not at the end. Re-rank a row (and move it) whenever its evidence changes: a symptom seen for the first time, a recurrence, a fix built and waiting for a check on the strip.

| Priority | Meaning | What to do |
|---|---|---|
| P1 | seen, and leaves the strip wrong or dark in daily use, loses the device's settings or presets, or could damage the strip or its power supply | fix next. Mention every open P1 to the user when starting work in this repo |
| P2 | seen, but with a workaround or rarely hit; or not seen yet, but would break a deploy, let the validator pass a config the device rejects, or break the segments qmk-hid-host drives | fix soon. Mention it when working on that part |
| P3 | minor or cosmetic symptom, a fix built and waiting for a check on the strip, or a likely problem with no symptom | fix when working nearby |
| P4 | cleanup or docs with no effect on behaviour | whenever convenient |

Rank on what's known, not what's feared: a row's priority can't rest on a symptom its text doesn't record. When torn between two, pick the higher and say why in the text. The user's ranking overrides Claude's.

## Adding an entry

- Add one when you notice a problem outside the current task. Check the code first, and look for an existing entry here, in `issues-fixed.md` and in `wont-do.md` (create those two when the first entry needs one, with this file's columns minus Priority).
- IDs are never reused: a new one is one more than the highest in all three files. They are separate from the other repos' IDs; write `host #5` for an entry in qmk-hid-host's `issues.md` and `mk22 #7` for the firmware's. Reference symbols rather than line numbers, since lines move.
- The Issue text says what goes wrong and whether it has been seen (when, and in what: the strip, the device's JSON, a deploy log, only the code), and the next step: what would confirm it, or the fix if it's known. Mark anything inferred. New evidence goes into the existing row with its date, not a new row.
- Type: `bug`, `safety` (a gap in `validate.py` or the fake WLED), `contract` (with qmk-hid-host or the firmware), `cleanup` or `docs`.
- Confidence: `confirmed` (seen directly in the code or on the device), `likely` (reasoned from the code, not tested), or `reported` (from docs, not rechecked).

## Closing an entry

- Status is `open`; only open issues stay here. When one is fixed, move its row to `issues-fixed.md` with the date or commit, dropping the Priority column (behaviour fixes need a check on the strip first). When one is `wontfix`, add an entry with its ID to `wont-do.md` with the user's agreement (what it was, why it looked worth doing, the reasoning, and what would justify another look), then delete its row here.

| Priority | ID | Found | Type | Where | Issue | Confidence | Status |
|---|---|---|---|---|---|---|---|

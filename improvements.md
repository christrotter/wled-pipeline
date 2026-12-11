# Improvements: made, tried, ideas

A running list of what wled-pipeline does, what was tried and taken out, and ideas not yet done.

Only this repo's own features go here. Anything that also needs the keyboard firmware or qmk-hid-host (the live segment colours, the mouse and dragscroll pulses, the sleep sparkle) is tracked in the shared list, the firmware's `improvements.md` (`~/git/qmk_firmware/keyboards/handwired/arcboard_mk22/improvements.md`). Its "Host integration" section and its "Host and WLED" ideas point back here.

How to keep it up to date:

- Update this file in the same change as the work: a new feature goes under **Current feature set**; a feature taken out moves to **Tried and removed**; an idea raised in conversation goes under **Ideas** straight away, even if it's half-formed.
- One line per entry, with the date (or commit). The detail lives in `README.md`, `CLAUDE.md` or the code; link to it rather than repeating it.
- This file is about features. Bugs go in `issues.md`.
- When an idea is done, move it to the feature set. When it's dropped, move it to **Tried and removed** (if it was tried) or delete it (if it was ruled out without trying).
- An idea that spans repos goes in the shared list, with a pointer here if this repo's part is large.

Entries were moved here from the firmware's `improvements.md` on 2026-12-10; dates before that are from there.

## Current feature set

- generates segments and two presets (`background`, `boot`) from `src/main.py`, with hardware settings (2025-06; modernised 2026-12-05)
- validation against the device's real limits, a rehearsal against a fake WLED, backups, read-back and rollback before reboot (2026-12-05)
- `./pipeline.sh` build → test → deploy; pytest suite as a pre-commit hook (2026-12-05)
- presets never touch the mouse segment's on/off or brightness, so a preset load doesn't break a running fade (2026-12-05)
- mouse segment's second colour at 30% so the pulse never goes dark (2026-12-06)
- base segment (the rest of the strip) off in both presets, so only the layer and mouse segments light; the keyboard's sleep sparkle lights the whole strip and puts the base back off on wake (2026-12-09)
- strip split to follow the monitor bezel: right (id 0, the old base), top (3), left (4), and the bottom 25/50/25 as dragscroll (5), qmk-layer (1), qmk-mouse (2) with 4 dark LEDs between each (1 until 2026-12-10); bezel and dragscroll off in both presets; counts estimated from the monitor size, checked on the strip. The sleep sparkle covers all six ids, the whole bezel, since qmk-hid-host's `WLED_SLEEP_SEGMENTS` was widened (2026-12-10)
- dragscroll segment (5) pulses orange (`DRAGSCROLL_COLOR`, floor at the mouse's 30%) while drag-scroll is on; presets leave its on/off to the keyboard like the mouse segment's, and only the boot preset turns it off (2026-12-10, confirmed on the strip)
- the bezel's left and right sides are the meeting segments: presets leave their on, brightness, colour and effect to qmk-hid-host (`MEETING_STATE_KEYS`), and the boot preset starts them dim white for no meeting (2026-12-11, deployed); each lights only its middle 90%, centred (`MEETING_FILL`, 2026-12-11; feature in the firmware's shared list)

## Tried and removed

| What | When | Why it went | Replaced by / detail |
|---|---|---|---|
| per-layer WLED presets | removed 2026-12-05 | colours had to be kept in step with firmware | keyboard sends the layer colour, host sets the segment (shared list) |

## Ideas

Not started unless the status says so. "Source" is where it came from, so the reasoning can be found again. WLED ideas that need qmk-hid-host or the firmware are in the shared list's "Host and WLED" ideas.

| Idea | Source | Added |
|---|---|---|

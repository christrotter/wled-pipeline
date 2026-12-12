# wled-pipeline

Python tool that generates the WLED strip's hardware settings, segments and presets, checks them, and deploys them to the device. The strip lights the desk around the arcboard mk22 keyboard: its `qmk` part is driven live by the keyboard through `qmk-hid-host`. Working branch: `main`. User docs are in README.md.

## Commands

- `./pipeline.sh --no-deploy`: generate, validate and run the tests. No device needed. Run it after every change.
- `uv run pytest`: the tests alone, against the fake WLED. Also runs as a pre-commit hook on changes to `src/`, `tests/` or `pyproject.toml`.
- `uv run src/main.py --host ""`: generate and validate only, offline.
- `./pipeline.sh` or `uv run src/main.py --upload` deploys to the real device (IP saved in `.wled-host` by `bootstrap.sh`). Don't deploy unless asked: it overwrites the device's settings and presets and reboots it.
- Python 3.10 through `uv`; don't call `python` or `pip` directly.

## Layout

- `src/main.py`: everything you'd change is at the top. The LED counts per side of the bezel (`RIGHT_LEDS`, `TOP_LEDS`, `LEFT_LEDS`, `BOTTOM_LEDS`, `BOTTOM_GAP`; `LAYOUT` derives the ranges), the segment ids, the hardware (`LED_COUNT`, `LED_PIN`, `LED_TYPE`, `LED_ORDER`, `POWER_LIMIT_MA`), `BOOT_PRESET`, `MOUSE_COLOR`, `MOUSE_PULSE_FLOOR`, and the presets in `WLEDConfigGenerator.__init__`. Below that are the generator and the deploy steps (backup, upload, read back, reboot, check again).
- `src/validate.py`: checks the presets and hardware settings against the device's real limits.
- `src/fake_wled.py`: a fake WLED that the deploy is rehearsed against first, and that the tests use.
- `tests/test_pipeline.py`: the generated config, a full deploy, and each safety check.
- `src/generated_configs/`, `src/backups/`, `.wled-host`: generated or local, gitignored. Don't edit them. Backups are the way back if a deploy goes wrong.

## Contract with qmk-hid-host and the firmware

`qmk-hid-host` (`~/git/qmk-hid-host`, `src/keyboard.rs`) posts straight to `/json/state`, naming segments by id. Read it before changing segments.

- Segment ids: 0 `bezel-right` (`WLED_BASE_SEGMENT`, once the whole bezel), 1 `qmk-layer` (`WLED_LAYER_SEGMENT`), 2 `qmk-mouse` (`WLED_MOUSE_SEGMENT`), 5 `qmk-dragscroll` (`WLED_DRAGSCROLL_SEGMENT`); 3 `bezel-top` and 4 `bezel-left` (`WLED_BEZEL_TOP_SEGMENT`, `WLED_BEZEL_LEFT_SEGMENT`); the top is used only by its sleep sparkle. If an id changes, the constant in qmk-hid-host has to change with it.
- Layer colours live only in the firmware (`LAYER_<name>_COLOUR` in the keymap `config.h`); the keyboard sends them and the host sets segment 1. Don't add per-layer presets: they were removed for this reason.
- The mouse and dragscroll segments' on/off and fade belong to the host. Presets must leave out `MOUSE_STATE_KEYS` (`on`, `bri`) on both, since a segment `bri` above 0 turns it on. Only the boot preset sets them, to off.
- Segment deletes (`{"stop": 0}`) must carry their ids, or WLED numbers them by position and one could delete the mouse segment.
- While the keyboard is asleep (any sleep: screen timeout, `UI_SLEEP` or `KC_MACLOCK`), qmk-hid-host runs Twinklefox (fx 80, palettes 5 and 11, "Cool" `o1` on, black second colour so the gaps stay dark) on segments 0-5 (`WLED_SLEEP_SEGMENTS`, which must list every segment here, or a new one stays out of the sparkle; it won't sleep at all if one of them is missing on the device), after saving their `on`, `bri`, `col`, `fx`, `sx`, `ix`, `pal` and `o1`, and posts them back on wake. So the base segment's look is whatever it was before sleep, not necessarily the preset's; a preset loaded while asleep is undone on wake.
- The bezel's sides mirror the keyboard's meeting keys (`MEETING_SEGMENTS`): qmk-hid-host sets bezel-left to the mic's state and bezel-right to the camera's, solid red, green or dim white (`WLED_MEETING_*` there). Each lights only its middle `MEETING_FILL` (90%), centred, so the ends of the right and left sides are dark. Presets must leave out `MEETING_STATE_KEYS` (`on`, `bri`, `col`, `fx`) on both; only the boot preset sets them, to the idle white (`MEETING_IDLE_COLOR`, `MEETING_IDLE_BRI`, matching the host's idle look).
- The mouse pulse is WLED's Fade between the segment's two colours, so the second colour (`MOUSE_PULSE_COLOR`) is the pulse's floor. The dragscroll segment pulses the same way while the keyboard's drag-scroll is on, down to `DRAGSCROLL_PULSE_COLOR`.

A change to this contract usually means changing qmk-hid-host too, and checking it on the keyboard and strip together. Say when that hasn't been done.

## Safety checks

The fake WLED and the validator only know the failure modes they've been taught. When a new way to break the device turns up, add a check to `src/validate.py` and a test for it, so it can't happen twice. Don't weaken or skip a check to get a deploy through; find out why it fails.

## Improvements list

`improvements.md` lists this repo's features, things tried and removed, and ideas. Its header explains the format.

- update it in the same change whenever a feature here is added, changed or removed
- add an idea the user mentions, or one you suggest that they don't reject, to its Ideas section right away, even mid-task, so it isn't lost
- check its Ideas, and the shared list's "Host and WLED" ideas, before proposing a feature

Anything that also needs the firmware or qmk-hid-host (the contract above) goes in the shared list instead, the firmware's `improvements.md` (`~/git/qmk_firmware/keyboards/handwired/arcboard_mk22/improvements.md`). Edit it from here, even though it's in another repo.

## Conventions

- Comments explain why rather than what, in the style of the surrounding code. Formatting is black (pre-commit).
- Keep diffs to what was asked. Log other problems in `issues.md` and mention them rather than fixing them. It's ranked by priority (P1 first); its header explains the format. Mention any open P1 when starting work here.
- Don't commit or push unless asked.

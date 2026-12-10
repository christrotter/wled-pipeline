# wled-pipeline
Caveat!  Copilot-generated, coaching by me.  I'm not a python developer by trade.

I needed a way to easily generate presets and segments, doing it via the UI only was sadness.  There is not much provided to do this beyond 'uhhh look at the API docs' or 'uhhh use this rust library' - which is fine, it's open source and I'm not complaining!

But we can get a full config json...and that means copilot can mangle it for us.  And when you have a functional full structure, copilot is actually pretty good at this.  As it's not my job and life dream to be an expert in the json schema of WLED, let's have copilot handle those duties, shall we?

This sets up the strip's segments and two presets (`background` and `boot`). Both leave the base segment (id 0, the rest of the strip) off, so only the qmk segments light the desk; the keyboard's sleep sparkle (any keyboard sleep, through `qmk-hid-host`) lights the whole strip and turns the base back off on wake. There are no per-layer presets: layer colours live only in the keyboard firmware (`LAYER_<name>_COLOUR`, the same colours as its layer fin). On a layer change the keyboard sends the colour, and `qmk-hid-host` sets the left half of the qmk strip (`qmk-layer`, segment id 1) to it with `{"tt": 0, "seg": [{"id": 1, "col": [[r, g, b]]}]}` sent to `/json/state`.

The right half of the qmk strip (`qmk-mouse`, segment id 2) follows the keyboard's automouse fin: on instantly when the mouse layer comes on, then a fade out over the automouse timeout once the trackball stops, or off at once if the layer drops early. For the mouse, `qmk-hid-host` sends `{"tt": <ms/100>, "seg": [{"id": 2, "on": true|false}]}`, with `"fx": 0` (solid) when it comes on, or `"fx": 12` (Fade) while the automouse is toggled on. Fade runs between the segment's two colours, so the second one is `MOUSE_COLOR` scaled by `MOUSE_PULSE_FLOOR` (30%) and the pulse never goes fully dark. Each call names only its own segment, so neither undoes the other: a layer change mid-fade changes the layer colour and the fade carries on. Two rules for presets keep that true when one is loaded:
- A preset keeps the mouse segment's bounds and `MOUSE_COLOR` but leaves out `"on"` and `"bri"` (`MOUSE_STATE_KEYS`), so loading one doesn't touch the segment's on/off or a running fade. Leaving out `"on"` isn't enough: a segment `"bri"` above 0 turns the segment on (checked on WLED 16.0.1). The boot preset is the only one that sets it, to off. The dragscroll segment follows the same rule.
- The segment deletes (`{"stop": 0}` for ids 3-31) carry their ids. Without them WLED numbers them by position, so one could delete the mouse segment.

The left part of the bottom (`qmk-dragscroll`, segment id 5) is lit while the keyboard's drag-scroll (`DRG_TOG`) is on: `qmk-hid-host` sends `{"tt": 0, "seg": [{"id": 5, "on": true, "fx": 12, "sx": 128}]}`, the same Fade as a toggled mouse, between `DRAGSCROLL_COLOR` (orange) and that scaled by `MOUSE_PULSE_FLOOR`, and `{"tt": 0, "seg": [{"id": 5, "on": false}]}` when it goes off.

If a segment's id changes, change `WLED_LAYER_SEGMENT`, `WLED_MOUSE_SEGMENT` or `WLED_DRAGSCROLL_SEGMENT` in `qmk-hid-host` too.

# How to use
Requires [uv](https://docs.astral.sh/uv/getting-started/installation/) (`brew install uv`).

Update your presets in `src/main.py`, tell copilot to add more bits to them if you need it.

## One command: build, test, deploy
```sh
./pipeline.sh               # generate + validate, run the tests, upload to the saved device
./pipeline.sh --no-deploy   # build and test only, no device needed
```
It stops at the first failing stage, so nothing is uploaded unless the build and tests pass. `--host <ip>` and `--no-reboot` are passed through to the deploy step. The individual steps are below.

Generate the json (one command; uv installs Python 3.10 and the deps on first run):
```sh
uv run src/main.py
```

If you've run `./bootstrap.sh` (below), the script uses the WLED IP saved there: it prints the device's current `/json/state` and the link to its file editor. Pass `--host <ip>` to use a different device.

Push it straight to the device:
```sh
uv run src/main.py --upload
```
The LED hardware is declared at the top of `src/main.py` (`LED_COUNT`, `LED_PIN`, `LED_TYPE`, `LED_ORDER`, `POWER_LIMIT_MA`), so a freshly wiped device gets set up too.

The preset the device turns on with after a reboot or power cut is `BOOT_PRESET` (also at the top of `src/main.py`, currently `boot`: roughly the base layer colour, with the mouse and dragscroll segments off; the keyboard sets the real layer colour on its next layer change). It's found by name, so its id can change. `--upload` sets it as WLED's boot preset (the "Apply preset at boot" setting); changing only this doesn't reboot the device.

Before touching the device it:
1. **Validates** the hardware settings (GPIO usable for LEDs, not taken by Ethernet, lengths add up, sane power limit) and the presets (preset ids, segment ranges/overlaps, colours, segment count, per-preset size) against the device's real limits from `/json/info` and `/json/cfg`.
2. **Rehearses** the entire run against a fake copy of the device (`src/fake_wled.py`) seeded with its real settings. The fake applies hardware settings and loads its presets on boot, and "bricks" if either is bad.

Only if both pass does it touch the real device. If the hardware settings differ, it backs up the current settings to `src/backups/cfg-*.json`, sends the new ones to `/json/cfg`, reboots and checks they stuck. Then for the presets it backs up the current `presets.json` to `src/backups/`, upload (the same request the `/edit` page makes), read it back to check it matches, reboot, and check again once it's back. If the read-back doesn't match it puts the backup back and does **not** reboot. Add `--no-reboot` to skip the reboot. Any failure stops with a non-zero exit.

Even plain `uv run src/main.py` validates the config and exits non-zero if it's bad, so don't paste a config that failed.

## Tests
`uv run pytest` runs the pipeline against the fake device: the generated config, a full upload/reboot, and each safety check (bad presets, bad hardware settings, setting up a wiped device, PIN lock, old firmware, corrupted save, device that never comes back or ignores a reboot). It runs as a pre-commit hook on every commit that touches `src/`, `tests/` or `pyproject.toml`.

The fake can also run on its own, e.g. to point the script at: `uv run src/fake_wled.py 8080`, then `uv run src/main.py --host 127.0.0.1:8080 --upload`.

**Caveat:** the fake and the validator only know the failure modes that have been taught to them. They are not WLED firmware. When a new way to break a device turns up, add a check to `src/validate.py` and a test case, so it can't happen twice.

Or do it by hand: copy the contents of `src/generated_configs/recreated_config.json` into `http://[WLED ip address]/edit` - choosing the `presets.json` file.  Overwrite whatever is there.  Save.

## Dev setup
Asks for your WLED's IP address (checks it can reach the device, saves it to `.wled-host`), then installs the linters and pre-commit hooks:
```sh
./bootstrap.sh
```

# todo
- Test the presets prior to jamming them in, but, see jobs/hopes/dreams comment above.

# Example preset
```python
self.presets = {
    "background": {
        "color": [66, 205, 255],
        "transition": 7,
        "main_sel": True,
        "qmk_sel": False,
    },
```

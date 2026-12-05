"""Sanity checks for a WLED presets.json before it goes anywhere near a device.

These catch config that WLED would reject, mangle, or choke on at boot. They
cannot prove WLED will be happy (only real firmware can), so keep a backup.
"""

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

# WLED preset ids are 1-250; "0" is the conventional empty placeholder
MIN_PRESET_ID, MAX_PRESET_ID = 1, 250

# WLED loads one preset at a time into its JSON buffer (10 KiB on ESP8266, more
# on ESP32). ArduinoJson needs far more memory than the text size, so keep each
# preset's compact JSON well under the smallest buffer.
MAX_PRESET_BYTES = 4096


@dataclass
class DeviceLimits:
    """What the target device can handle; None means unknown, so not checked"""

    led_count: Optional[int] = None
    max_segments: int = 32

    @classmethod
    def from_info(cls, info: Dict[str, Any]) -> "DeviceLimits":
        """Build from a device's /json/info response"""
        leds = info.get("leds", {})
        return cls(
            led_count=leds.get("count"),
            max_segments=leds.get("maxseg", cls.max_segments),
        )


def _is_byte(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 255


def _check_segment(seg: Any, where: str, limits: DeviceLimits) -> List[str]:
    if not isinstance(seg, dict):
        return [f"{where}: segment must be an object"]
    # {"stop": 0} (or start == stop) tells WLED to delete the segment: nothing else to check
    if seg.get("stop") == 0 or seg.get("start", 0) == seg.get("stop"):
        return []

    errors = []
    start, stop = seg.get("start"), seg.get("stop")
    if not (isinstance(start, int) and isinstance(stop, int)):
        errors.append(f"{where}: start/stop must be integers")
    elif not 0 <= start < stop:
        errors.append(f"{where}: needs 0 <= start < stop, got {start}-{stop}")
    elif limits.led_count is not None and stop > limits.led_count:
        errors.append(
            f"{where}: stop {stop} is past the device's {limits.led_count} LEDs"
        )

    seg_id = seg.get("id")
    if seg_id is not None and not (
        isinstance(seg_id, int) and 0 <= seg_id < limits.max_segments
    ):
        errors.append(f"{where}: id {seg_id!r} outside 0-{limits.max_segments - 1}")

    for key in ("bri", "fx", "sx", "ix", "pal", "c1", "c2", "cct"):
        if key in seg and not _is_byte(seg[key]):
            errors.append(f"{where}: {key} must be 0-255, got {seg[key]!r}")

    cols = seg.get("col", [])
    if not isinstance(cols, list) or len(cols) > 3:
        errors.append(f"{where}: col must be a list of up to 3 colours")
    else:
        for i, col in enumerate(cols):
            if not (
                isinstance(col, list)
                and len(col) in (3, 4)
                and all(_is_byte(c) for c in col)
            ):
                errors.append(
                    f"{where}: col[{i}] must be 3-4 values 0-255, got {col!r}"
                )
    return errors


def _check_preset(preset: Any, where: str, limits: DeviceLimits) -> List[str]:
    if not isinstance(preset, dict):
        return [f"{where}: preset must be an object"]

    errors = []
    size = len(json.dumps(preset, separators=(",", ":")))
    if size > MAX_PRESET_BYTES:
        errors.append(f"{where}: {size} bytes, over the {MAX_PRESET_BYTES} limit")
    if "n" in preset and not isinstance(preset["n"], str):
        errors.append(f"{where}: name (n) must be a string")
    if "bri" in preset and not _is_byte(preset["bri"]):
        errors.append(f"{where}: bri must be 0-255")

    segs = preset.get("seg", [])
    if not isinstance(segs, list):
        return errors + [f"{where}: seg must be a list"]
    if len(segs) > limits.max_segments:
        errors.append(
            f"{where}: {len(segs)} segments, device supports {limits.max_segments}"
        )

    live = []  # (id, start, stop) of segments that exist after this preset applies
    for i, seg in enumerate(segs):
        seg_errors = _check_segment(seg, f"{where} seg[{i}]", limits)
        errors += seg_errors
        if not seg_errors and seg.get("stop", 0) > seg.get("start", 0):
            live.append((seg.get("id", i), seg["start"], seg["stop"]))

    ids = [seg_id for seg_id, _, _ in live]
    dupes = sorted({x for x in ids if ids.count(x) > 1})
    if dupes:
        errors.append(f"{where}: duplicate segment ids {dupes}")

    live.sort(key=lambda s: s[1])
    for (id_a, _, stop_a), (id_b, start_b, _) in zip(live, live[1:]):
        if start_b < stop_a:
            errors.append(f"{where}: segments {id_a} and {id_b} overlap")

    # judged on every segment the preset defines, valid or not, so a bad
    # segment isn't reported twice
    defined = [
        s.get("id", i)
        for i, s in enumerate(segs)
        if isinstance(s, dict) and s.get("stop") != 0
    ]
    mainseg = preset.get("mainseg")
    if mainseg is not None and mainseg not in defined:
        errors.append(f"{where}: mainseg {mainseg} is not one of its segments")
    return errors


def validate_config(config: Any, limits: Optional[DeviceLimits] = None) -> List[str]:
    """Return a list of problems with a presets.json config (empty = looks fine)"""
    limits = limits or DeviceLimits()
    if not isinstance(config, dict):
        return ["presets.json must be a JSON object"]

    errors = []
    for key, preset in config.items():
        if key == "0":
            if preset != {}:
                errors.append('preset "0" is reserved and must be {}')
            continue
        if not (key.isdigit() and MIN_PRESET_ID <= int(key) <= MAX_PRESET_ID):
            errors.append(f"preset id {key!r} is not {MIN_PRESET_ID}-{MAX_PRESET_ID}")
            continue
        name = preset.get("n", "?") if isinstance(preset, dict) else "?"
        errors += _check_preset(preset, f"preset {key} ({name})", limits)
    return errors


# ESP32 GPIOs 34-39 are input-only; 6-11 are wired to the flash chip
_NOT_OUTPUT_PINS = set(range(6, 12)) | set(range(34, 40))


def validate_hardware(led: Any, reserved_pins: Optional[List[int]] = None) -> List[str]:
    """Check a /json/cfg hw.led section (LED outputs) for settings that can't work.

    reserved_pins: GPIOs already in use, e.g. by Ethernet (cfg "eth"."pin").
    """
    if not isinstance(led, dict):
        return ["hw.led must be an object"]
    reserved = {p for p in (reserved_pins or []) if isinstance(p, int) and p >= 0}
    buses = led.get("ins")
    if not isinstance(buses, list) or not buses:
        return ["hw.led.ins must list at least one LED output"]

    errors = []
    expected_start = 0
    for i, bus in enumerate(buses):
        where = f"LED output {i}"
        if not isinstance(bus, dict):
            errors.append(f"{where}: must be an object")
            continue
        length = bus.get("len")
        if not (isinstance(length, int) and length > 0):
            errors.append(f"{where}: len must be a positive integer, got {length!r}")
        elif bus.get("start") != expected_start:
            errors.append(
                f"{where}: starts at {bus.get('start')!r}, expected {expected_start} "
                "(outputs should follow on from each other)"
            )
        if isinstance(length, int):
            expected_start = bus.get("start", expected_start) + length

        pins = bus.get("pin")
        if not (
            isinstance(pins, list) and pins and all(isinstance(p, int) for p in pins)
        ):
            errors.append(f"{where}: pin must be a list of GPIO numbers")
            continue
        for pin in pins:
            if not 0 <= pin <= 39 or pin in _NOT_OUTPUT_PINS:
                errors.append(f"{where}: GPIO {pin} can't drive LEDs on an ESP32")
            elif pin in reserved:
                errors.append(f"{where}: GPIO {pin} is already used by Ethernet")

    total = led.get("total")
    if total is not None and total != expected_start:
        errors.append(
            f"hw.led.total is {total} but the outputs add up to {expected_start}"
        )
    maxpwr = led.get("maxpwr", 0)
    if not (isinstance(maxpwr, int) and (maxpwr == 0 or maxpwr >= 250)):
        errors.append(
            f"hw.led.maxpwr must be 0 (off) or at least 250 mA, got {maxpwr!r}"
        )
    return errors

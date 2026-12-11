import argparse
import copy
import json
import sys
import tempfile
import time
from pathlib import Path
from pprint import pprint
from typing import Any, Callable, Dict, List, Optional

import requests

from fake_wled import FakeWLED
from validate import DeviceLimits, validate_config, validate_hardware

# LED layout. The strip (160 LEDs/m, so 6.25 mm an LED) wraps the bezel of a Dell U4320Q (~954 x 565 mm). It starts
# 2 LEDs (10 mm) left of the bottom-right corner, by the power button, runs up the right side, right to left along
# the top, down the left side, then left to right along the bottom, ending ~125 mm short of the bottom-right corner
# so it stays clear of the monitor's controls. The counts are estimates from those sizes, to be tuned on the strip
RIGHT_LEDS = 93  # the 2 on the bottom before the corner, then the right side
TOP_LEDS = 153
LEFT_LEDS = 91
BOTTOM_LEDS = 133
# the bottom is split 25% / 50% / 25% (dragscroll, qmk layer, qmk mouse), with this many dark LEDs between the parts
BOTTOM_GAP = 4
# the bezel's right and left sides are the meeting segments (MEETING_SEGMENTS below); each lights only this fraction of
# its LEDs, centred, so a dark gap sets it apart from the top and the bottom
MEETING_FILL = 0.9


def _centred(start: int, stop: int, fill: float) -> tuple:
    """The middle fill of start..stop, with any odd LED left over at the end"""
    keep = round((stop - start) * fill)
    start += (stop - start - keep) // 2
    return (start, start + keep)


def _layout() -> Dict[str, tuple]:
    """Each segment's (start, stop) along the strip, from the counts above. WLED's "stop" is exclusive"""
    right = (0, RIGHT_LEDS)
    top = (right[1], right[1] + TOP_LEDS)
    left = (top[1], top[1] + LEFT_LEDS)
    end = left[1] + BOTTOM_LEDS
    side = round((BOTTOM_LEDS - 2 * BOTTOM_GAP) / 4)
    dragscroll = (left[1], left[1] + side)
    mouse = (end - side, end)
    layer = (dragscroll[1] + BOTTOM_GAP, mouse[0] - BOTTOM_GAP)
    return {
        "right": _centred(*right, MEETING_FILL),
        "top": top,
        "left": _centred(*left, MEETING_FILL),
        "dragscroll": dragscroll,
        "layer": layer,
        "mouse": mouse,
    }


LAYOUT = _layout()

# Hardware: one WS2812B strip (GRB) on GPIO 2, on a 5V/5A supply
LED_COUNT = RIGHT_LEDS + TOP_LEDS + LEFT_LEDS + BOTTOM_LEDS
LED_PIN = 2
LED_TYPE = 22  # WLED's code for WS281x
LED_ORDER = 0  # GRB
POWER_LIMIT_MA = 5000  # WLED's brightness limiter; 0 turns it off

# the preset WLED applies when it powers on (cfg.json "def"."ps"). It's the only preset that sets the mouse and
# dragscroll segments' on/off, so it boots with both off, as the keyboard does (its drag-scroll isn't saved)
BOOT_PRESET = "boot"

# WLED supports 32 segments. Ids 0-2 and 5 are the ones qmk-hid-host names (its WLED_BASE_SEGMENT, WLED_LAYER_SEGMENT,
# WLED_MOUSE_SEGMENT, WLED_DRAGSCROLL_SEGMENT). 0-2 kept their old ids: 0 was the whole bezel and is now its right
# side. The rest of the bezel and the dragscroll part of the bottom were added after, as 3-5
MAX_SEGMENTS = 32
BEZEL_SEGMENTS = {0: "right", 3: "top", 4: "left"}  # segment id -> LAYOUT key
LAYER_SEGMENT = 1
MOUSE_SEGMENT = 2
DRAGSCROLL_SEGMENT = 5
USED_SEGMENTS = 6

# every preset carries this on the mouse segment, so qmk-hid-host can light it with just {"on": true}
MOUSE_COLOR = [92, 172, 240]

# while the automouse is toggled on, qmk-hid-host runs WLED's Fade on the mouse segment, which fades between the
# segment's first and second colours. The second colour is MOUSE_COLOR scaled by this (0-1), so the pulse never goes
# fully dark. WLED's colour gamma correction is on, so the scaled value reads as roughly that fraction of brightness
MOUSE_PULSE_FLOOR = 0.3
MOUSE_PULSE_COLOR = [round(c * MOUSE_PULSE_FLOOR) for c in MOUSE_COLOR]

# the dragscroll segment, lit while the keyboard's drag-scroll (DRG_TOG) is on. qmk-hid-host runs the same Fade on it
# as on a toggled mouse, so its second colour is this scaled by the same floor
DRAGSCROLL_COLOR = [255, 140, 40]
DRAGSCROLL_PULSE_COLOR = [round(c * MOUSE_PULSE_FLOOR) for c in DRAGSCROLL_COLOR]

# keys a preset must leave off the mouse and dragscroll segments, so loading it leaves each on or
# off (and mid-fade) as the keyboard last set it. A segment "bri" above 0 turns it on in WLED
MOUSE_STATE_KEYS = ("on", "bri")

# the bezel's left and right sides mirror the keyboard's meeting keys (mic left, camera right): qmk-hid-host sets them
# red, green or idle dim white the moment a call's state changes. So presets leave out these keys on both, the way they
# leave the mouse segment's on/off, and only the boot preset sets them, to the idle look. MEETING_IDLE_BRI matches
# qmk-hid-host's WLED_MEETING_IDLE_BRI
MEETING_SEGMENTS = (0, 4)
MEETING_STATE_KEYS = ("on", "bri", "col", "fx")
MEETING_IDLE_COLOR = [255, 255, 255]
MEETING_IDLE_BRI = 63


class WLEDConfigGenerator:
    def __init__(self, output_dir: str | Path = "generated_configs"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

        # Define presets once as a class attribute.
        # There are no per-layer presets: the keyboard sends each layer's colour (its
        # LAYER_<name>_COLOUR, the same as its layer fin) and qmk-hid-host sets it straight
        # on the qmk-layer segment, so layer colours live only in the firmware
        self.presets = {
            "background": {
                "color": [66, 205, 255],
                "transition": 7,
                "main_sel": True,
                "qmk_sel": False,
            },
            "boot": {
                # roughly the firmware's base layer colour, until the keyboard sends the
                # real one on its next layer change
                "color": [255, 252, 251],
                "transition": 0,
                "main_sel": False,
                "qmk_sel": True,
                "mouse_on": False,
                "dragscroll_on": False,
                "meeting_idle": True,
            },
        }

    def create_bezel_segment(
        self, seg_id: int, meeting_idle: bool = False
    ) -> Dict[str, Any]:
        """Create one side of the bezel (BEZEL_SEGMENTS). A meeting segment (MEETING_SEGMENTS) has none of
        MEETING_STATE_KEYS unless meeting_idle, for the boot preset, which sets it to the idle dim white
        """
        side = BEZEL_SEGMENTS[seg_id]
        start, stop = LAYOUT[side]
        seg = {
            "id": seg_id,
            "start": start,
            "stop": stop,
            "grp": 1,
            "spc": 0,
            "of": 0,
            # dark (the top; the sides are the meeting segments, see MEETING_SEGMENTS), so only the
            # qmk segments light the desk. qmk-hid-host turns it on for the keyboard's sleep sparkle
            # and puts it back off on wake. "on" is applied after "bri"
            # in WLED, so it wins over the bri below
            "on": False,
            "n": f"bezel-{side}",
            "frz": False,
            "bri": 255,
            "cct": 127,
            "set": 0,
            "col": [[255, 207, 33], [0, 0, 0], [0, 0, 0]],  # Warm yellow/orange
            "fx": 115,
            "sx": 128,
            "ix": 128,
            "pal": 9,
            "c1": 128,
            "c2": 128,
            "c3": 16,
            "sel": False,
            "rev": False,
            "mi": False,
            "o1": False,
            "o2": False,
            "o3": False,
            "si": 0,
            "m12": 0,
        }
        if seg_id in MEETING_SEGMENTS:
            for key in MEETING_STATE_KEYS:
                del seg[key]
            if meeting_idle:
                seg.update(
                    on=True,
                    bri=MEETING_IDLE_BRI,
                    col=[MEETING_IDLE_COLOR, [0, 0, 0], [0, 0, 0]],
                    fx=0,
                )
        return seg

    def create_qmk_segment(
        self, color: List[int], selected: bool = True
    ) -> Dict[str, Any]:
        """Create the qmk layer segment (the middle of the bottom) with specified color"""
        return self._solid_segment(
            LAYER_SEGMENT,
            *LAYOUT["layer"],
            "qmk-layer",
            color,
            on=True,
            selected=selected,
        )

    def create_dragscroll_segment(self, on: Optional[bool] = None) -> Dict[str, Any]:
        """Create the dragscroll segment (the left of the bottom). Like the mouse segment, the keyboard
        owns its on/off, so by default it has none of MOUSE_STATE_KEYS; on=True/False sets it, for the boot preset
        """
        seg = self._solid_segment(
            DRAGSCROLL_SEGMENT,
            *LAYOUT["dragscroll"],
            "qmk-dragscroll",
            DRAGSCROLL_COLOR,
            on=False,
            selected=False,
        )
        seg["col"][1] = DRAGSCROLL_PULSE_COLOR
        for key in MOUSE_STATE_KEYS:
            del seg[key]
        if on is not None:
            seg["on"] = on
        return seg

    def create_mouse_segment(self, on: Optional[bool] = None) -> Dict[str, Any]:
        """Create the mouse segment (the right of the bottom). The keyboard owns its on/off (via
        qmk-hid-host), so by default it has none of MOUSE_STATE_KEYS and a preset only
        keeps its bounds, MOUSE_COLOR and MOUSE_PULSE_COLOR. on=True/False sets it, for the boot preset"""
        seg = self._solid_segment(
            MOUSE_SEGMENT,
            *LAYOUT["mouse"],
            "qmk-mouse",
            MOUSE_COLOR,
            on=False,
            selected=False,
        )
        seg["col"][1] = MOUSE_PULSE_COLOR
        for key in MOUSE_STATE_KEYS:
            del seg[key]
        if on is not None:
            seg["on"] = on
        return seg

    def _solid_segment(
        self,
        seg_id: int,
        start: int,
        stop: int,
        name: str,
        color: List[int],
        on: bool,
        selected: bool,
    ) -> Dict[str, Any]:
        """Build a solid-colour segment"""
        return {
            "id": seg_id,
            "start": start,
            "stop": stop,
            "grp": 1,
            "spc": 0,
            "of": 0,
            "on": on,
            "frz": False,
            "bri": 255,
            "cct": 127,
            "set": 0,
            "n": name,
            "col": [color, [0, 0, 0], [0, 0, 0]],
            "fx": 0,
            "sx": 128,
            "ix": 128,
            "pal": 0,
            "c1": 128,
            "c2": 128,
            "c3": 16,
            "sel": selected,
            "rev": False,
            "mi": False,
            "o1": False,
            "o2": False,
            "o3": False,
            "si": 0,
            "m12": 0,
        }

    def create_empty_segments(
        self, count: int = MAX_SEGMENTS - USED_SEGMENTS
    ) -> List[Dict[str, int]]:
        """Create placeholders that delete segments USED_SEGMENTS and up. Each has its id:
        WLED otherwise numbers them by position, so they'd hit a used segment if one moved"""
        return [{"id": USED_SEGMENTS + i, "stop": 0} for i in range(count)]

    def create_preset(
        self,
        name: str,
        qmk_color: List[int],
        transition: int = 1,
        main_sel: bool = False,
        qmk_sel: bool = True,
        mouse_on: Optional[bool] = None,
        dragscroll_on: Optional[bool] = None,
        meeting_idle: bool = False,
    ) -> Dict[str, Any]:
        """Create a complete preset configuration"""
        segments = {
            i: self.create_bezel_segment(i, meeting_idle) for i in BEZEL_SEGMENTS
        }
        if main_sel:
            for seg in segments.values():
                seg["sel"] = True
        segments[LAYER_SEGMENT] = self.create_qmk_segment(qmk_color, qmk_sel)
        segments[MOUSE_SEGMENT] = self.create_mouse_segment(mouse_on)
        segments[DRAGSCROLL_SEGMENT] = self.create_dragscroll_segment(dragscroll_on)
        empty_segments = self.create_empty_segments()

        return {
            "on": True,
            "bri": 100,
            "transition": transition,
            "mainseg": LAYER_SEGMENT,
            "seg": [segments[i] for i in sorted(segments)] + empty_segments,
            "n": name,
        }

    def preset_id(self, name: str) -> int:
        """The id a preset gets in presets.json (numbered in order from 1)"""
        names = list(self.presets)
        if name not in names:
            raise ValueError(f"no preset called {name!r}")
        return names.index(name) + 1

    def generate_segment_files(self):
        """Generate individual segment definition files"""
        for seg_id, side in BEZEL_SEGMENTS.items():
            with open(self.output_dir / f"segment_bezel_{side}.json", "w") as f:
                json.dump(self.create_bezel_segment(seg_id), f, indent=2)

        with open(self.output_dir / "segment_dragscroll.json", "w") as f:
            json.dump(self.create_dragscroll_segment(on=True), f, indent=2)

        # qmk segment template
        qmk_template = self.create_qmk_segment([255, 255, 255])  # White as template
        with open(self.output_dir / "segment_qmk_template.json", "w") as f:
            json.dump(qmk_template, f, indent=2)

        # mouse segment template (shown in its active state)
        mouse_template = self.create_mouse_segment(on=True)
        with open(self.output_dir / "segment_mouse_template.json", "w") as f:
            json.dump(mouse_template, f, indent=2)

        # Empty segments
        empty_segments = self.create_empty_segments()
        with open(self.output_dir / "segments_empty.json", "w") as f:
            json.dump(empty_segments, f, indent=2)

    def generate_preset_files(self):
        """Generate individual preset files for qmk layer indicators"""
        for name, config in self.presets.items():
            preset = self.create_preset(
                name,
                config["color"],
                config["transition"],
                config["main_sel"],
                config["qmk_sel"],
                config.get("mouse_on"),
                config.get("dragscroll_on"),
                config.get("meeting_idle", False),
            )
            with open(
                self.output_dir / f"preset_{name.replace('-', '_')}.json", "w"
            ) as f:
                json.dump(preset, f, indent=2)

    def generate_full_config(self) -> Dict[str, Any]:
        """Generate the complete configuration for qmk layer indicators"""
        config = {"0": {}}  # Empty preset

        # Generate presets using the shared presets dictionary
        for i, (name, preset_config) in enumerate(self.presets.items(), 1):
            config[str(i)] = self.create_preset(
                name,
                preset_config["color"],
                preset_config["transition"],
                preset_config["main_sel"],
                preset_config["qmk_sel"],
                preset_config.get("mouse_on"),
                preset_config.get("dragscroll_on"),
                preset_config.get("meeting_idle", False),
            )

        # Save complete config
        with open(self.output_dir / "recreated_config.json", "w") as f:
            json.dump(config, f, indent=4)

        return config

    def generate_all(self):
        """Generate all configuration files"""
        print(f"Generating WLED configuration files in {self.output_dir}/")

        # Generate individual components
        self.generate_segment_files()
        print("✓ Generated segment definition files")

        self.generate_preset_files()
        print("✓ Generated preset files")

        # Generate complete config
        config = self.generate_full_config()
        print("✓ Generated complete configuration file")

        return config


def call_api(url):
    """Call a JSON API and return the response"""
    try:
        response = requests.get(url, timeout=5)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"Error: {e}")
        return None


class WLEDError(Exception):
    """Raised when talking to the WLED device fails"""


def backup_presets(host: str, backup_dir: Path) -> Path:
    """Download the device's current presets.json so it can be restored"""
    response = requests.get(f"http://{host}/presets.json", timeout=10)
    response.raise_for_status()
    backup_dir.mkdir(parents=True, exist_ok=True)
    path = backup_dir / f"presets-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_bytes(response.content)
    return path


def upload_presets(host: str, body: bytes) -> None:
    """Upload body as /presets.json, the same request the /edit page makes.

    WLED 0.14+ accepts uploads at /upload; older firmware took them at /edit.
    """
    for endpoint in ("/upload", "/edit"):
        files = {"data": ("/presets.json", body, "application/json")}
        response = requests.post(f"http://{host}{endpoint}", files=files, timeout=15)
        if response.status_code == 404:
            continue
        if response.status_code == 401:
            raise WLEDError(
                "upload refused (401): the device has a settings PIN or OTA lock set"
            )
        response.raise_for_status()
        return
    raise WLEDError("device has no upload endpoint (/upload or /edit)")


def verify_presets(host: str, config: Dict[str, Any]) -> None:
    """Read presets.json back from the device and check it matches config"""
    response = requests.get(f"http://{host}/presets.json", timeout=10)
    response.raise_for_status()
    try:
        on_device = response.json()
    except ValueError as e:
        raise WLEDError(f"presets.json on the device is not valid JSON: {e}") from e
    if on_device != config:
        if not isinstance(on_device, dict):
            raise WLEDError("presets.json on the device is not a JSON object")
        missing = [k for k in config if k not in on_device]
        differs = [k for k in config if k in on_device and on_device[k] != config[k]]
        raise WLEDError(
            "presets.json on the device does not match what was uploaded "
            f"(missing presets: {missing or 'none'}, differing: {differs or 'none'})"
        )


def device_info(host: str) -> Dict[str, Any]:
    response = requests.get(f"http://{host}/json/info", timeout=5)
    response.raise_for_status()
    return response.json()


def reboot(
    host: str,
    timeout: float = 60,
    settle: float = 3,
    log: Callable[[str], None] = print,
    progress_every: float = 5,
) -> float:
    """Reboot the device and wait until it answers again, freshly booted.

    "Freshly booted" means its uptime is less than the time since we asked it
    to reboot, so it must have started after our request. That holds however
    quickly it comes back, and isn't fooled by a device that ignores the
    request or briefly drops off the network without rebooting.

    Logs a progress line every progress_every seconds while waiting, and
    returns how many seconds the device took to come back.
    """
    requested = time.monotonic()
    try:
        requests.post(f"http://{host}/json/state", json={"rb": True}, timeout=5)
    except requests.RequestException:
        pass  # it may drop the connection as it goes down

    last_seen = "never answered"
    next_progress = progress_every
    time.sleep(settle)  # give it a moment to actually go down
    while time.monotonic() - requested < timeout:
        try:
            uptime = device_info(host).get("uptime")
            since_request = time.monotonic() - requested
            if isinstance(uptime, (int, float)) and uptime <= since_request + 1:
                return since_request  # +1: WLED reports whole seconds
            last_seen = f"answered with uptime {uptime}s: it never rebooted"
        except (requests.RequestException, ValueError):
            last_seen = "didn't answer"
        waited = time.monotonic() - requested
        if waited >= next_progress:
            log(
                f"  … still waiting for {host} ({waited:.0f}s/{timeout:.0f}s, {last_seen})"
            )
            next_progress += progress_every
        time.sleep(0.5)
    raise WLEDError(
        f"device not back {timeout:.0f}s after asking it to reboot "
        f"(last check: {last_seen})"
    )


def push_to_device(
    host: str,
    config: Dict[str, Any],
    do_reboot: bool = True,
    backup_dir: Optional[Path] = None,
    reboot_timeout: float = 60,
    reboot_settle: float = 3,
    log: Callable[[str], None] = print,
) -> bool:
    """Back up, upload, verify and (optionally) reboot. Returns True on success.

    If the read-back doesn't match, the backup is put back and there is no
    reboot, so a bad upload never gets loaded at boot.
    """
    backup = None
    try:
        backup = backup_presets(host, backup_dir or BACKUP_DIR)
        log(f"✓ Backed up current presets to {backup}")

        upload_presets(host, json.dumps(config, separators=(",", ":")).encode())
        log(f"✓ Uploaded presets.json to {host}")

        try:
            verify_presets(host, config)
        except WLEDError as e:
            log(f"✗ {e}")
            upload_presets(host, backup.read_bytes())
            log(f"↩ Restored the backup to {host}; not rebooting")
            return False
        log(f"✓ Verified: presets.json on the device matches ({len(config)} entries)")

        if do_reboot:
            log("… Rebooting")
            took = reboot(host, reboot_timeout, reboot_settle, log)
            log(f"✓ Rebooted, {host} is back up after {took:.1f}s")
            verify_presets(host, config)
            log("✓ Verified presets again after reboot")
    except (requests.RequestException, WLEDError) as e:
        log(f"✗ {e}")
        if backup:
            log(f"  Backup of the previous presets: {backup}")
        return False
    return True


def get_cfg(host: str) -> Dict[str, Any]:
    response = requests.get(f"http://{host}/json/cfg", timeout=5)
    response.raise_for_status()
    return response.json()


def desired_led_config(current: Dict[str, Any]) -> Dict[str, Any]:
    """The device's hw.led settings with our hardware applied (rest kept as-is)"""
    led = copy.deepcopy(current)
    buses = led.get("ins") or [{}]
    bus = buses[0]  # one strip; extra outputs are dropped
    bus.update(
        start=0,
        len=LED_COUNT,
        pin=[LED_PIN],
        type=LED_TYPE,
        order=LED_ORDER,
        maxpwr=POWER_LIMIT_MA,
    )
    led.update(total=LED_COUNT, maxpwr=POWER_LIMIT_MA, ins=[bus])
    return led


def hardware_diffs(current: Dict[str, Any]) -> List[str]:
    """What differs between the device's hw.led and our hardware"""
    wanted = desired_led_config(current)
    diffs = [
        f"{key}: {current.get(key)!r} → {wanted[key]!r}"
        for key in ("total", "maxpwr")
        if current.get(key) != wanted[key]
    ]
    buses = current.get("ins") or []
    if len(buses) != 1:
        diffs.append(f"LED outputs: {len(buses)} → 1")
    have = buses[0] if buses else {}
    diffs += [
        f"output 0 {key}: {have.get(key)!r} → {value!r}"
        for key, value in wanted["ins"][0].items()
        if have.get(key) != value
    ]
    return diffs


def desired_boot_config(current: Dict[str, Any]) -> Dict[str, Any]:
    """The device's power-on settings ("def") with BOOT_PRESET applied"""
    boot = dict(current)
    boot.update(ps=WLEDConfigGenerator(OUTPUT_DIR).preset_id(BOOT_PRESET), on=True)
    return boot


def boot_diffs(current: Dict[str, Any]) -> List[str]:
    """What differs between the device's power-on settings and ours"""
    wanted = desired_boot_config(current)
    return [
        f"boot {key}: {current.get(key)!r} → {value!r}"
        for key, value in wanted.items()
        if current.get(key) != value
    ]


def setup_hardware(
    host: str,
    backup_dir: Optional[Path] = None,
    reboot_timeout: float = 60,
    reboot_settle: float = 3,
    save_wait: float = 2,
    log: Callable[[str], None] = print,
) -> bool:
    """Make the device's LED hardware and boot preset match ours. Returns True on success.

    Hardware changes take effect at boot, so a hardware change always reboots,
    then reads the settings back to check they stuck. A boot preset change on
    its own needs no reboot; it is read back straight away.
    """
    try:
        cfg = get_cfg(host)
        current = cfg["hw"]["led"]
        current_boot = cfg.get("def", {})
        hw_diffs = hardware_diffs(current)
        diffs = hw_diffs + boot_diffs(current_boot)
        if not diffs:
            log(
                f"✓ Hardware already set up ({LED_COUNT} LEDs on GPIO {LED_PIN}), "
                f"boots into {BOOT_PRESET}"
            )
            return True

        backup_dir = backup_dir or BACKUP_DIR
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / f"cfg-{time.strftime('%Y%m%d-%H%M%S')}.json"
        backup.write_text(json.dumps(cfg, indent=2))
        log(f"✓ Backed up current settings to {backup}")

        response = requests.post(
            f"http://{host}/json/cfg",
            json={
                "hw": {"led": desired_led_config(current)},
                "def": desired_boot_config(current_boot),
            },
            timeout=10,
        )
        if response.status_code == 401:
            raise WLEDError(
                "settings change refused (401): the device has a settings PIN set"
            )
        response.raise_for_status()
        log("✓ Sent settings:")
        for diff in diffs:
            log(f"    {diff}")

        if hw_diffs:
            time.sleep(save_wait)  # let it write cfg.json before pulling the plug
            log("… Rebooting to apply them")
            took = reboot(host, reboot_timeout, reboot_settle, log)
            log(f"✓ Rebooted, {host} is back up after {took:.1f}s")

        after = get_cfg(host)
        left = hardware_diffs(after["hw"]["led"]) + boot_diffs(after.get("def", {}))
        if left:
            raise WLEDError("settings didn't stick: " + "; ".join(left))
        if hw_diffs:
            count = DeviceLimits.from_info(device_info(host)).led_count
            if count != LED_COUNT:
                raise WLEDError(
                    f"device reports {count} LEDs after reboot, not {LED_COUNT}"
                )
        log(
            f"✓ Set up: {LED_COUNT} LEDs on GPIO {LED_PIN}, "
            f"boots into {BOOT_PRESET}, device is back"
        )
    except (requests.RequestException, WLEDError, KeyError, ValueError) as e:
        log(f"✗ {e}")
        return False
    return True


def rehearse(
    config: Dict[str, Any],
    info: Dict[str, Any],
    cfg: Dict[str, Any],
    do_reboot: bool,
) -> bool:
    """Run the full hardware setup + upload against a fake copy of the device.

    Each step's output is printed as it happens, indented under a step header.
    """
    limits = DeviceLimits.from_info(info)
    name = info.get("name") or "the device"
    started = time.monotonic()

    def log(line: str) -> None:
        print(f"      {line}", flush=True)

    def step(number: int, total: int, title: str, run: Callable[[], bool]) -> bool:
        print(f"  [{number}/{total}] {title}", flush=True)
        t0 = time.monotonic()
        ok = run()
        mark = "✓" if ok else "✗"
        print(
            f"  {mark} [{number}/{total}] {'done' if ok else 'failed'} "
            f"in {time.monotonic() - t0:.1f}s",
            flush=True,
        )
        return ok

    print("\n==> Rehearsal: dry run against a fake copy of the device", flush=True)
    with (
        tempfile.TemporaryDirectory() as tmp,
        FakeWLED(limits, cfg=cfg, reboot_seconds=0.5) as fake,
    ):
        print(
            f"  Fake {name} on http://{fake.host} "
            f"({limits.led_count} LEDs, {limits.max_segments} segments, "
            f"settings copied from the real device)",
            flush=True,
        )
        timing = {"reboot_timeout": 3, "reboot_settle": 0.2, "log": log}
        upload_title = "Upload presets, verify" + (
            ", reboot, verify again" if do_reboot else ""
        )
        ok = step(
            1,
            2,
            "Hardware settings and boot preset",
            lambda: setup_hardware(
                fake.host, backup_dir=Path(tmp), save_wait=0, **timing
            ),
        ) and step(
            2,
            2,
            upload_title,
            lambda: push_to_device(
                fake.host, config, do_reboot, backup_dir=Path(tmp), **timing
            ),
        )
    elapsed = time.monotonic() - started
    if fake.bricked:
        print("✗ Rehearsal: the fake device bricked when it booted with this config:")
        for error in fake.boot_errors or ["it never came back after rebooting"]:
            print(f"    {error}")
        return False
    if not ok:
        print(
            f"✗ Rehearsal against the fake device failed after {elapsed:.1f}s (see above)"
        )
        return False
    print(
        f"✓ Rehearsal passed in {elapsed:.1f}s "
        f"({fake.reboots} reboot{'s' if fake.reboots != 1 else ''}, "
        f"{fake.uploads} upload{'s' if fake.uploads != 1 else ''})"
    )
    return True


def report_problems(errors: List[str], against: str) -> bool:
    """Print validation errors; returns True if there were none"""
    if not errors:
        print(f"✓ Config is valid ({against})")
        return True
    print(f"✗ Config is invalid ({against}):")
    for error in errors:
        print(f"    {error}")
    return False


OUTPUT_DIR = Path(__file__).resolve().parent / "generated_configs"
BACKUP_DIR = Path(__file__).resolve().parent / "backups"
HOST_FILE = Path(__file__).resolve().parent.parent / ".wled-host"


def saved_host():
    """WLED address saved by bootstrap.sh, if any"""
    if HOST_FILE.exists():
        return HOST_FILE.read_text().strip() or None
    return None


def main():
    """Main function to generate WLED configuration"""
    parser = argparse.ArgumentParser(description="Generate WLED presets.json")
    parser.add_argument(
        "--host",
        default=saved_host(),
        help="WLED IP/hostname (default: the one saved by bootstrap.sh); "
        "its current /json/state is printed first",
    )
    parser.add_argument(
        "--upload",
        action="store_true",
        help="set up the device's LED hardware and boot preset if needed, then upload "
        "presets.json (backing up the old one), verify it, and reboot",
    )
    parser.add_argument(
        "--no-reboot",
        action="store_true",
        help="with --upload: don't reboot after uploading the presets "
        "(a hardware change always reboots)",
    )
    args = parser.parse_args()
    if args.upload and not args.host:
        parser.error("--upload needs a device: pass --host or run ./bootstrap.sh")

    if args.host and not args.upload:
        state = call_api(f"http://{args.host}/json/state")
        if state:
            pprint(state)

    generator = WLEDConfigGenerator(OUTPUT_DIR)
    config = generator.generate_all()

    print("\nGenerated files:")
    for file in sorted(generator.output_dir.glob("*.json")):
        print(f"  - {file.name}")

    print()
    if BOOT_PRESET not in generator.presets:
        print(f"✗ BOOT_PRESET {BOOT_PRESET!r} is not one of the presets")
        sys.exit(1)
    if not report_problems(validate_config(config), "generic WLED limits"):
        sys.exit(1)

    if args.upload:
        try:
            info, cfg = device_info(args.host), get_cfg(args.host)
        except (requests.RequestException, ValueError) as e:
            print(f"✗ Can't read {args.host}'s info and settings, not uploading: {e}")
            sys.exit(1)

        wanted_led = desired_led_config(cfg["hw"]["led"])
        hw_errors = validate_hardware(wanted_led, cfg.get("eth", {}).get("pin"))
        if not report_problems(hw_errors, "hardware settings"):
            sys.exit(1)
        # presets are checked against the hardware as it will be once set up
        limits = DeviceLimits(LED_COUNT, DeviceLimits.from_info(info).max_segments)
        against = f"{LED_COUNT} LEDs, {limits.max_segments} segments"
        if not report_problems(validate_config(config, limits), against):
            sys.exit(1)
        if not rehearse(config, info, cfg, not args.no_reboot):
            print("Not touching the real device.")
            sys.exit(1)

        print()
        if not setup_hardware(args.host):
            sys.exit(1)
        if not push_to_device(args.host, config, not args.no_reboot):
            sys.exit(1)
        return config

    print(f"\nUpload this as presets.json: {OUTPUT_DIR / 'recreated_config.json'}")
    if args.host:
        print(f"WLED file editor: http://{args.host}/edit")
        print("…or rerun with --upload to push it automatically")

    return config


if __name__ == "__main__":
    main()

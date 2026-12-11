"""Runs the real upload pipeline against the fake WLED device.

Every commit runs these (pre-commit), so a pipeline change or a generated
config that would brick a device fails here instead of on hardware.
"""

import copy
import json

import pytest

import main
from fake_wled import FakeWLED
from validate import DeviceLimits, validate_config, validate_hardware

LIMITS = DeviceLimits(led_count=470, max_segments=32)
PREVIOUS = b'{"0":{},"1":{"n":"old","on":true}}'


@pytest.fixture(name="config")
def fixture_config(tmp_path):
    return main.WLEDConfigGenerator(tmp_path / "out").generate_full_config()


def push(fake, config, tmp_path, **kwargs):
    return main.push_to_device(
        fake.host,
        config,
        backup_dir=tmp_path / "backups",
        reboot_timeout=2,
        reboot_settle=0.1,
        log=lambda _: None,
        **kwargs,
    )


def fake(**kwargs):
    kwargs.setdefault("limits", LIMITS)
    return FakeWLED(presets=PREVIOUS, reboot_seconds=0.3, **kwargs)


# --- the generated config itself -------------------------------------------


def test_generated_config_is_valid(config):
    assert validate_config(config, LIMITS) == []


def segment(preset, seg_id):
    (seg,) = [s for s in preset["seg"] if s.get("id") == seg_id]
    return seg


def mouse_segment(preset):
    return segment(preset, 2)


# the segments the keyboard turns on and off through qmk-hid-host: id -> (LAYOUT key, colour, pulse floor colour)
KEYBOARD_OWNED = {
    2: ("mouse", main.MOUSE_COLOR, main.MOUSE_PULSE_COLOR),
    5: ("dragscroll", main.DRAGSCROLL_COLOR, main.DRAGSCROLL_PULSE_COLOR),
}


@pytest.mark.parametrize("seg_id", KEYBOARD_OWNED)
def test_only_the_boot_preset_sets_a_keyboard_segment_on_or_off(config, seg_id):
    # the keyboard owns the mouse and dragscroll segments' on/off and pulses; a preset that set
    # "on", or "bri" (which turns a segment on), would cut a fade short or relight it
    side, color, floor = KEYBOARD_OWNED[seg_id]
    boot = str(main.WLEDConfigGenerator(main.OUTPUT_DIR).preset_id(main.BOOT_PRESET))
    for pid, preset in config.items():
        if pid in ("0", boot):
            continue
        seg = segment(preset, seg_id)
        assert not set(main.MOUSE_STATE_KEYS) & set(seg), (pid, seg)
        assert (
            seg["col"][0] == color
            and seg["col"][1] == floor
            and (seg["start"], seg["stop"]) == main.LAYOUT[side]
        )


def test_segment_deletes_carry_their_ids(config):
    # without ids WLED numbers them by position, which would delete a used segment
    for pid, preset in config.items():
        if pid == "0":
            continue  # WLED's empty placeholder
        deletes = [s for s in preset["seg"] if s.get("stop") == 0]
        ids = [s.get("id") for s in deletes]
        assert ids == list(range(main.USED_SEGMENTS, main.MAX_SEGMENTS)), (pid, ids)


def test_generated_config_survives_a_full_upload_and_reboot(config, tmp_path):
    with fake() as device:
        assert push(device, config, tmp_path)
        assert device.reboots == 1 and not device.bricked
        assert json.loads(device.presets) == config


def test_backup_holds_the_previous_presets(config, tmp_path):
    with fake() as device:
        assert push(device, config, tmp_path, do_reboot=False)
    (backup,) = (tmp_path / "backups").iterdir()
    assert backup.read_bytes() == PREVIOUS


# --- the safety checks ------------------------------------------------------


@pytest.mark.parametrize(
    "breakage, message",
    [
        (lambda c: c["1"]["seg"][0].update(stop=999), "past the device's 470 LEDs"),
        (lambda c: c["1"]["seg"][1].update(start=300), "overlap"),
        (lambda c: c["1"]["seg"].extend([{"stop": 0}] * 5), "37 segments"),
        (lambda c: c["1"]["seg"][1].update(col=[[300, 0, 0]]), "col[0]"),
        (lambda c: c["1"]["seg"][2].update(id=1), "duplicate segment ids"),
        (lambda c: c["1"].update(mainseg=9), "mainseg 9"),
        (lambda c: c.update({"251": {}}), "preset id '251'"),
        (lambda c: c["1"]["seg"][1].update(n="x" * 5000), "bytes, over"),
    ],
)
def test_validator_catches(config, breakage, message):
    broken = copy.deepcopy(config)
    breakage(broken)
    errors = validate_config(broken, LIMITS)
    assert any(message in e for e in errors), errors


def wiped_device():
    """info and cfg of a freshly wiped device: WLED's default 30 LEDs on GPIO 4"""
    with FakeWLED(DeviceLimits(30, 32)) as device:
        return main.device_info(device.host), main.get_cfg(device.host)


def test_rehearsal_fails_before_touching_anything_for_bad_config(config, capsys):
    broken = copy.deepcopy(config)
    broken["1"]["seg"][0]["stop"] = 999
    assert not main.rehearse(broken, *wiped_device(), do_reboot=True)
    assert "bricked" in capsys.readouterr().out


def test_rehearsal_passes_for_good_config(config):
    assert main.rehearse(config, *wiped_device(), do_reboot=True)


def test_fake_bricks_when_booting_bad_presets(config, tmp_path):
    """Upload skips the validator here, to prove the fake itself refuses to boot"""
    broken = copy.deepcopy(config)
    broken["1"]["seg"][0]["stop"] = 999
    with fake() as device:
        assert not push(device, broken, tmp_path)
        assert device.bricked


def test_smaller_device_rejects_config(config):
    assert validate_config(config, DeviceLimits(led_count=300, max_segments=16))


def test_corrupted_save_restores_backup_and_does_not_reboot(config, tmp_path):
    with fake(corrupt_saves=True) as device:
        assert not push(device, config, tmp_path)
        assert device.reboots == 0
        device.corrupt_saves = False  # so the restore can be read back intact
    assert device.uploads == 2  # the new config, then the backup


def test_restore_puts_previous_presets_back(config, tmp_path):
    with fake(corrupt_saves=True) as device:
        # corrupt only the first upload
        original = device._store_upload

        def store_once(body, ctype):
            result = original(body, ctype)
            device.corrupt_saves = False
            return result

        device._store_upload = store_once
        assert not push(device, config, tmp_path)
        assert device.presets == PREVIOUS
        assert device.reboots == 0


def test_pin_locked_device_is_reported(config, tmp_path):
    with fake(pin_locked=True) as device:
        assert not push(device, config, tmp_path)
        assert device.uploads == 0


def test_legacy_firmware_uploads_via_edit(config, tmp_path):
    with fake(legacy_upload=True) as device:
        assert push(device, config, tmp_path)
        assert json.loads(device.presets) == config


def test_device_that_never_returns_fails(config, tmp_path):
    with fake(never_comes_back=True) as device:
        assert not push(device, config, tmp_path)


def test_no_reboot_flag(config, tmp_path):
    with fake() as device:
        assert push(device, config, tmp_path, do_reboot=False)
        assert device.reboots == 0


# --- hardware setup ---------------------------------------------------------


def setup(device, tmp_path):
    return main.setup_hardware(
        device.host,
        backup_dir=tmp_path / "backups",
        reboot_timeout=2,
        reboot_settle=0.1,
        save_wait=0,
        log=lambda _: None,
    )


def test_hardware_setup_on_a_wiped_device(tmp_path):
    with fake(limits=DeviceLimits(30, 32)) as device:
        assert setup(device, tmp_path)
        assert device.reboots == 1 and not device.bricked
        led = device.cfg["hw"]["led"]
        assert led["total"] == main.LED_COUNT
        assert led["maxpwr"] == main.POWER_LIMIT_MA
        assert led["ins"][0]["pin"] == [main.LED_PIN]
        assert main.device_info(device.host)["leds"]["count"] == main.LED_COUNT
    (backup,) = (tmp_path / "backups").iterdir()
    assert json.loads(backup.read_text())["hw"]["led"]["total"] == 30


def test_hardware_already_set_up_means_no_reboot(tmp_path):
    with fake(limits=DeviceLimits(30, 32)) as device:
        assert setup(device, tmp_path)
        assert setup(device, tmp_path)
        assert device.reboots == 1


def test_then_presets_upload_on_the_set_up_device(config, tmp_path):
    with fake(limits=DeviceLimits(30, 32)) as device:
        assert setup(device, tmp_path)
        assert push(device, config, tmp_path)
        assert not device.bricked


def test_fake_bricks_on_led_pin_used_by_ethernet(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "LED_PIN", 25)
    with fake(limits=DeviceLimits(30, 32)) as device:
        assert not setup(device, tmp_path)
        assert device.bricked
        assert any("Ethernet" in e for e in device.boot_errors)


def test_hardware_change_refused_with_pin_lock(tmp_path):
    with fake(limits=DeviceLimits(30, 32), pin_locked=True) as device:
        assert not setup(device, tmp_path)
        assert device.reboots == 0


def test_rehearsal_catches_bad_hardware(config, monkeypatch, capsys):
    monkeypatch.setattr(main, "LED_PIN", 36)
    assert not main.rehearse(config, *wiped_device(), do_reboot=True)
    assert "can't drive LEDs" in capsys.readouterr().out


ETH_PINS = [21, 19, 22, 25, 26, 27, 16, 23, 18, 0]


def good_led():
    return {
        "total": 470,
        "maxpwr": 5000,
        "ins": [{"start": 0, "len": 470, "pin": [4], "type": 22, "order": 0}],
    }


def test_our_hardware_settings_are_valid():
    _, cfg = wiped_device()
    led = main.desired_led_config(cfg["hw"]["led"])
    assert validate_hardware(led, cfg["eth"]["pin"]) == []


@pytest.mark.parametrize(
    "breakage, message",
    [
        (lambda h: h["ins"][0].update(pin=[23]), "used by Ethernet"),
        (lambda h: h["ins"][0].update(pin=[35]), "can't drive LEDs"),
        (lambda h: h["ins"][0].update(pin=[7]), "can't drive LEDs"),
        (lambda h: h.update(total=400), "add up to 470"),
        (lambda h: h.update(maxpwr=100), "at least 250"),
        (lambda h: h["ins"][0].update(start=5), "expected 0"),
        (lambda h: h.update(ins=[]), "at least one"),
    ],
)
def test_hardware_validator_catches(breakage, message):
    led = good_led()
    breakage(led)
    errors = validate_hardware(led, ETH_PINS)
    assert any(message in e for e in errors), errors


def test_device_that_ignores_reboot_fails(config, tmp_path):
    with fake(ignores_reboot=True) as device:
        assert not push(device, config, tmp_path)
        assert device.reboots == 0


def test_back_to_back_reboots_are_detected(config, tmp_path):
    """The real failure: hardware reboot, then a presets reboot while uptime is
    still tiny. Coming back must be spotted however briefly it was down."""
    with FakeWLED(
        DeviceLimits(30, 32), presets=PREVIOUS, reboot_seconds=0.05
    ) as device:
        assert setup(device, tmp_path)
        assert push(device, config, tmp_path)
        assert device.reboots == 2


# --- boot preset ------------------------------------------------------------


def boot_id():
    return main.WLEDConfigGenerator(main.OUTPUT_DIR).preset_id(main.BOOT_PRESET)


def test_boot_preset_is_boot(config):
    assert config[str(boot_id())]["n"] == "boot"


@pytest.mark.parametrize("seg_id", KEYBOARD_OWNED)
def test_boot_preset_turns_the_keyboard_segments_off(config, seg_id):
    # the keyboard boots with the automouse and drag-scroll off
    assert segment(config[str(boot_id())], seg_id)["on"] is False


def test_every_preset_turns_the_bezel_top_off(config):
    # the top is dark until qmk-hid-host's sleep sparkle lights it
    for preset in config.values():
        if "seg" in preset:
            for seg_id in set(main.BEZEL_SEGMENTS) - set(main.MEETING_SEGMENTS):
                assert segment(preset, seg_id)["on"] is False, (preset["n"], seg_id)


@pytest.mark.parametrize("seg_id", main.MEETING_SEGMENTS)
def test_only_the_boot_preset_sets_a_meeting_segment(config, seg_id):
    # qmk-hid-host owns the meeting segments' look; a preset that set it would show the wrong
    # state mid-call until the next change
    for pid, preset in config.items():
        if pid in ("0", str(boot_id())):
            continue
        seg = segment(preset, seg_id)
        assert not set(main.MEETING_STATE_KEYS) & set(seg), (pid, seg)


@pytest.mark.parametrize("seg_id", main.MEETING_SEGMENTS)
def test_boot_preset_sets_the_meeting_segments_idle(config, seg_id):
    # no meeting until qmk-hid-host says otherwise: solid dim white
    seg = segment(config[str(boot_id())], seg_id)
    assert seg["on"] is True and seg["fx"] == 0
    assert seg["bri"] == main.MEETING_IDLE_BRI
    assert seg["col"][0] == main.MEETING_IDLE_COLOR


def test_segment_ids_match_qmk_hid_host(config):
    # qmk-hid-host names segments by id (WLED_BASE_SEGMENT, WLED_LAYER_SEGMENT,
    # WLED_MOUSE_SEGMENT, WLED_DRAGSCROLL_SEGMENT in its keyboard.rs), so these can't move without it
    for preset in config.values():
        if "seg" in preset:
            names = {s["id"]: s.get("n") for s in preset["seg"] if s.get("stop")}
            assert names[0] == "bezel-right"
            assert names[1] == "qmk-layer"
            assert names[2] == "qmk-mouse"
            assert names[5] == "qmk-dragscroll"


def test_layout_follows_the_strip_with_gaps_on_the_bottom():
    order = ["right", "top", "left", "dragscroll", "layer", "mouse"]
    ranges = [main.LAYOUT[k] for k in order]
    right, top, left = ranges[:3]
    # the sides are trimmed at both ends (test_meeting_sides_are_centred); the rest touch
    right_end = top[0] - right[1]
    left_start, left_end = left[0] - top[1], ranges[3][0] - left[1]
    assert right[1] + right_end == main.RIGHT_LEDS
    assert left_start + (left[1] - left[0]) + left_end == main.LEFT_LEDS
    assert top[1] - top[0] == main.TOP_LEDS and ranges[-1][1] == main.LED_COUNT
    gaps = [b[0] - a[1] for a, b in zip(ranges[3:], ranges[4:])]
    assert gaps == [main.BOTTOM_GAP, main.BOTTOM_GAP]
    # 25% / 50% / 25%
    drag, layer, mouse = (stop - start for start, stop in ranges[3:])
    assert drag == mouse and abs(layer - 2 * drag) <= 2


@pytest.mark.parametrize("side,full", [("right", "RIGHT_LEDS"), ("left", "LEFT_LEDS")])
def test_meeting_sides_are_centred(side, full):
    # MEETING_FILL of the side lit, the dark ends within an LED of each other
    leds = getattr(main, full)
    start, stop = main.LAYOUT[side]
    assert stop - start == round(leds * main.MEETING_FILL)
    before = start - (0 if side == "right" else main.RIGHT_LEDS + main.TOP_LEDS)
    after = leds - (stop - start) - before
    assert before > 0 and 0 <= after - before <= 1


def test_device_boots_into_the_boot_preset(config, tmp_path):
    with fake(limits=DeviceLimits(30, 32)) as device:
        assert setup(device, tmp_path)
        assert device.cfg["def"]["ps"] == boot_id()
        assert push(device, config, tmp_path)
        state = main.call_api(f"http://{device.host}/json/state")
        assert state["ps"] == boot_id()


def test_boot_preset_change_alone_does_not_reboot(tmp_path):
    with fake(limits=DeviceLimits(30, 32)) as device:
        assert setup(device, tmp_path)
        device.cfg["def"]["ps"] = device._pending_cfg["def"]["ps"] = 5
        assert setup(device, tmp_path)
        assert device.reboots == 1
        assert device.cfg["def"]["ps"] == boot_id()


def test_unknown_boot_preset_fails_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "BOOT_PRESET", "no-such-preset")
    with fake(limits=DeviceLimits(30, 32)) as device:
        assert not setup(device, tmp_path)
        assert device.reboots == 0

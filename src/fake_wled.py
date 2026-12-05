"""A fake WLED device for rehearsing uploads without touching real hardware.

It speaks the endpoints the pipeline uses (/json/info, /json/state, /json/cfg,
/presets.json, /upload or /edit) and, like the real thing, applies hardware
settings and loads its presets when it boots. If either is invalid it stays
down after a reboot, i.e. it bricks, so a bad config shows up here first.

Run standalone:  uv run src/fake_wled.py [port]
"""

import copy
import email.parser
import email.policy
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

from validate import DeviceLimits, validate_config, validate_hardware


class FakeWLED:
    """A fake device on 127.0.0.1. Use as a context manager, or start()/stop().

    Failure switches, for testing the pipeline's own safety checks:
      pin_locked       uploads get 401, like a device with a settings PIN
      legacy_upload    only /edit accepts uploads (pre-0.14 firmware)
      corrupt_saves    stored file differs from what was uploaded
      never_comes_back the device doesn't return after a reboot
      ignores_reboot   reboot requests get a success reply but nothing happens
    """

    def __init__(
        self,
        limits: Optional[DeviceLimits] = None,
        presets: bytes = b'{"0":{}}',
        cfg: Optional[Dict[str, Any]] = None,
        port: int = 0,
        reboot_seconds: float = 1.0,
        pin_locked: bool = False,
        legacy_upload: bool = False,
        corrupt_saves: bool = False,
        never_comes_back: bool = False,
        ignores_reboot: bool = False,
    ):
        self.limits = limits or DeviceLimits(led_count=470, max_segments=32)
        self.presets = presets
        self.reboot_seconds = reboot_seconds
        self.pin_locked = pin_locked
        self.legacy_upload = legacy_upload
        self.corrupt_saves = corrupt_saves
        self.never_comes_back = never_comes_back
        self.ignores_reboot = ignores_reboot
        # hardware settings: what /json/cfg reports, and what boots next time
        self.cfg = copy.deepcopy(cfg) if cfg else self._default_cfg()
        self._pending_cfg = copy.deepcopy(self.cfg)

        self.bricked = False
        self.boot_errors: list = []
        self.uploads = 0
        self.reboots = 0
        self.preset = -1  # preset applied at boot, as /json/state "ps" reports
        self._booted_at = time.monotonic() - 100  # been running a while
        self._down_until = 0.0
        self._server = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self._thread: Optional[threading.Thread] = None

    def _default_cfg(self) -> Dict[str, Any]:
        """A WT32-ETH01-like board with one strip on GPIO 4, sized to the limits"""
        count = self.limits.led_count or 30
        return {
            "hw": {
                "led": {
                    "total": count,
                    "maxpwr": 850,
                    "ins": [
                        {"start": 0, "len": count, "pin": [4], "order": 0, "type": 22}
                    ],
                }
            },
            "def": {"ps": 0, "on": True, "bri": 128},
            "eth": {"type": 1, "pin": [21, 19, 22, 25, 26, 27, 16, 23, 18, 0]},
        }

    @property
    def host(self) -> str:
        return f"127.0.0.1:{self._server.server_address[1]}"

    @property
    def is_up(self) -> bool:
        return not self.bricked and time.monotonic() >= self._down_until

    def start(self) -> "FakeWLED":
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> "FakeWLED":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    def _reboot(self) -> None:
        """Go down, then boot: apply hardware settings and load the presets,
        bricking if WLED would choke on either"""
        self.reboots += 1
        self._down_until = time.monotonic() + self.reboot_seconds
        self._booted_at = self._down_until
        self.cfg = copy.deepcopy(self._pending_cfg)
        led = self.cfg["hw"]["led"]
        self.boot_errors = validate_hardware(led, self.cfg.get("eth", {}).get("pin"))
        if not self.boot_errors:
            self.limits = DeviceLimits(led["total"], self.limits.max_segments)
            try:
                presets = json.loads(self.presets)
                self.boot_errors = validate_config(presets, self.limits)
                # WLED applies the boot preset if it exists, else boots without one
                ps = self.cfg.get("def", {}).get("ps", 0)
                self.preset = ps if str(ps) in presets and ps > 0 else -1
            except ValueError as e:
                self.boot_errors = [f"presets.json is not valid JSON: {e}"]
        if self.boot_errors or self.never_comes_back:
            self.bricked = True

    def _store_upload(self, body: bytes, content_type: str) -> Optional[str]:
        """Pull the 'data' file out of a multipart upload; returns an error or None"""
        message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body
        )
        for part in message.iter_parts():
            if part.get_param("name", header="content-disposition") == "data":
                if part.get_filename() != "/presets.json":
                    return f"unexpected filename {part.get_filename()!r}"
                data = part.get_payload(decode=True)
                self.presets = data[: len(data) // 2] if self.corrupt_saves else data
                self.uploads += 1
                return None
        return "no 'data' file in upload"

    def _handler(self):
        device = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, body=b"", ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _json(self, obj):
                self._send(200, json.dumps(obj).encode())

            def _unreachable(self):
                if device.is_up:
                    return False
                self.close_connection = True  # drop it, like a device that's off
                return True

            def do_GET(self):
                if self._unreachable():
                    return
                if self.path == "/json/info":
                    self._json(
                        {
                            "ver": "0.15.0",
                            "uptime": int(time.monotonic() - device._booted_at),
                            "leds": {
                                "count": device.limits.led_count,
                                "maxseg": device.limits.max_segments,
                            },
                        }
                    )
                elif self.path == "/json/state":
                    self._json({"on": True, "bri": 100, "ps": device.preset})
                elif self.path == "/json/cfg":
                    self._json(device.cfg)
                elif self.path == "/presets.json":
                    self._send(200, device.presets)
                else:
                    self._send(404, b"Not Found", "text/plain")

            def do_POST(self):
                if self._unreachable():
                    return
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                upload_path = "/edit" if device.legacy_upload else "/upload"
                if self.path == upload_path:
                    if device.pin_locked:
                        return self._send(401, b"Access Denied", "text/plain")
                    error = device._store_upload(body, self.headers["Content-Type"])
                    if error:
                        return self._send(400, error.encode(), "text/plain")
                    return self._send(200, b"File Uploaded!", "text/plain")
                if self.path == "/json/cfg":
                    if device.pin_locked:
                        return self._send(401, b"Access Denied", "text/plain")
                    sent = json.loads(body or b"{}")
                    # merge like WLED: given sections replace, the rest stay
                    for key, value in sent.get("hw", {}).items():
                        device._pending_cfg["hw"][key] = value
                        device.cfg["hw"][key] = value  # reported now, used at boot
                    for cfg in (device._pending_cfg, device.cfg):
                        cfg.setdefault("def", {}).update(sent.get("def", {}))
                    return self._json({"success": True})
                if self.path == "/json/state":
                    if json.loads(body or b"{}").get("rb"):
                        self._json({"success": True})
                        if not device.ignores_reboot:
                            device._reboot()
                        return None
                    return self._json({"success": True})
                return self._send(404, b"Not Found", "text/plain")

        return Handler


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    with FakeWLED(port=port) as fake:
        print(f"Fake WLED listening on http://{fake.host} (Ctrl-C to stop)")
        try:
            while True:
                time.sleep(1)
                if fake.bricked:
                    print("Bricked on boot:", *fake.boot_errors, sep="\n  ")
                    break
        except KeyboardInterrupt:
            pass

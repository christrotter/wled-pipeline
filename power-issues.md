# WLED board resets (power)

The WLED board resets at random: the strip flickers and comes back on the `boot` preset, and during a call the meeting segments (mic and camera) lose their state. It happens in bursts, sometimes a few times in 5-10 minutes, sometimes once an hour or less. Investigation started 2026-12-11. Times below are local (UTC-5); the host log is in UTC.

## Setup

- Board: WT32-ETH01 (ESP32 with a LAN8720 Ethernet chip), WLED 16.0.1, Ethernet only (`eth.type` 1, WiFi unused). LED data on GPIO 2.
- Strip: 470 WS2812 LEDs. WLED's own estimate of what they draw is 1.9-2.7 A, under the 5 A limit (`POWER_LIMIT_MA`).
- Power: the strip has its own 5 V supply. The board is fed 3.3 V straight to its 3V3 pin, from the 3.3 V rail of an ATX PC power supply that is jumpered on with no computer attached. Grounds are shared.

## What's been seen

- **These are real reboots, not network drops.** A reboot loads the boot preset, which explains both symptoms: the strip goes back to its default look and the meeting segments go back to idle white.
- **The host log shows the outages.** qmk-hid-host's log (`~/Library/Logs/qmk-hid-host.log`) has a WLED call time out on these dates (UTC):
  - 2026-12-10: 10:47 (30 s), 11:11, 11:27, 11:29, 11:30, 11:42, 11:52, 11:58, 12:50, 13:01, 13:06, 13:18, 23:44, 23:54
  - 2026-12-11: 00:04, 00:10, 10:39, 14:19, 18:21, 21:13, 21:20, 21:26, 21:27, 21:33

  That's the burst pattern: five in 20 minutes on 2026-12-11. A timeout is only logged when a call happened to be made during the outage, so this undercounts. Some may be deliberate reboots from deploys (not cross-checked).
- **The host's meeting check sees a reboot.** At 21:26 and 21:27 UTC it found the meeting segments not showing the meeting state and posted it again (host #26), which is what a reboot into the boot preset looks like to it.
- **The device's uptime fits a reset at about 16:33 local** (21:33 UTC, matching the last timeout).
- **The uptime logger caught six resets in under three hours** on 2026-12-11 (from 16:50 local, polling every 10 s). Each was a real reboot (uptime back to 5-9 s), and there were no network drops (no unanswered polls). Times are local, ±10 s:

  | Reset at | Up before |
  |---|---|
  | 18:01:56 | 5303 s |
  | 18:31:15 | 1752 s |
  | 19:24:50 | 3212 s |
  | 19:26:12 | 80 s |
  | 19:27:53 | 96 s |
  | 19:39:48 | 711 s |

  That's the burst pattern again: three in four minutes from 19:24. qmk-hid-host logged "wled rebooted" for each one from 18:31 on and posted the keyboard's state again within about 2 s.
- **No link to the strip's load that the logger can see.** WLED's own current estimate in the sample before each reset ranged from 1.5 A to 3.0 A, and the 18:31 reset came during a quiet 1.5 A stretch. That's an estimate sampled every 10 s, so it can't rule out short dips, but it doesn't support the idea that jumps in the strip's load are what trigger a reset.
- **The keyboard dropped off USB around both resets.**
  - 21:33 UTC on 2026-12-11: the mk22 disconnected at 21:33:10 and 21:33:42 UTC, either side of WLED's reset at about 21:33:30.
  - 18:01:56 local (23:01:56 UTC): the mk22 disconnected at 23:01:28 and 23:01:39 UTC. When it reconnected, the host's sync got "no storage", which happens when the keyboard has just started (inferred: the keyboard rebooted too, rather than only its USB dropping).

  Two coincidences aren't proof. But a power event shared by the keyboard (or its USB hub) and the board would explain both, so it's worth knowing what the keyboard's hub and the ATX supply are plugged into.

  **The link didn't hold up after that.** The next five resets (18:31-19:39 local) came with no keyboard disconnect in the host log. The keyboard and pedals did drop at 18:25:48 local, but that was six minutes before a reset. The reconnect at 19:25:33 was qmk-hid-host restarting after a redeploy. So a shared power event looks less likely, and a problem local to the board (its 3.3 V feed) fits better.
- **The board looks healthy between resets.** Free memory is steady at about 109-114 KB across all six logged resets and doesn't fall before one, which argues against a memory leak in the firmware.

## Ruled out or unlikely

- **The strip's current pulling the board's supply down:** the strip has its own 5 V supply.
- **The WT32-ETH01's onboard 3.3 V regulator overheating:** it's bypassed, since 3.3 V goes straight to the 3V3 pin.
- **WiFi:** it isn't used.
- **The GPIO 0 boot pin (the Ethernet clock sits on a startup pin):** it causes failed boots or boot loops, not random resets of a running board. The user doesn't suspect it either.

## Main suspect: the ATX supply's 3.3 V rail

- **The load is far below what the supply is built for.** An ATX supply is made for loads of amps on each rail. With no computer attached, the board's few hundred mA is close to no load at all, and many supplies (cheaper ones especially) regulate poorly and get noisy like that.
- **The rails may share one control loop.** In a group-regulated supply, the 12 V and 5 V rails share one control loop, and older ones control 3.3 V from the 5 V. If the strip's 5 V also comes from this supply, every jump in the strip's load moves the 3.3 V. That would explain why resets come in bursts while effects are running. Still to answer: is the strip's 5 V the same ATX supply?
- **The ESP32's own current comes in short peaks.** Together with the LAN8720 it draws peaks of a few hundred mA. A dip of a few milliseconds below the brownout threshold (about 2.4-2.7 V) resets it. A multimeter is too slow to show a dip like that.

## Next steps, cheapest first

1. **Confirm the reset reason on the serial port.** Leave a USB-serial adapter on TX0/GND (`screen /dev/cu.usbserial-* 115200`) until a reset.
   - `Brownout detector was triggered` confirms power.
   - A panic or watchdog message points at the firmware instead.
2. **Power the board on its own.** Feed its 5 V pin from a USB charger, so the onboard regulator does the cleanup, or use a separate small 3.3 V converter. This is the most likely fix, and it settles the question either way.
3. **If the ATX supply stays:**
   - put 470-1000 µF plus 0.1 µF across 3V3/GND at the board's pins;
   - give the rails a dummy load, e.g. 10 Ω 5 W on the 5 V rail, about 0.5 A, which runs hot.
4. **Log the uptime.** Poll `/json/info` every 10 s and flag any drop in `uptime`, to timestamp each reset and tell a reset (uptime drops) from a network drop (no answer, uptime keeps counting). A script that does this was run from a temporary folder during the investigation; it isn't kept in the repo.

## Making a reset cost less

qmk-hid-host now watches WLED's uptime and, when it drops, posts the keyboard's last layer colour, mouse and dragscroll state again; while asleep it restarts the sleep sparkle instead. The meeting segments already recover the same way (host #26). Together, a reset should cost a flicker of a few seconds instead of lost state until the next change. This doesn't fix the resets themselves.

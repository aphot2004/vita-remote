# Roadmap (not built)

- Real-fw kernel call: report true kernel version (`sysinfo fw_kernel` is `n/a`).
- Modal install lock: block input during install (sceMsgDialog cannot draw from a SceShell plugin; needs another approach).
- Memory peek: read-only inspection of app memory.
- Breakpoint-lite: pause/resume app threads, crash-on-address.
- OCR wait-for-text: `wait_screen` by text, not pixels.
- Gamepad passthrough: use a Mac controller as live input.
- Wi-Fi scan: nearby APs and channel congestion (no SSID/MAC exposure policy to decide).
- Power profiles: named clock/brightness presets.
- Hardware verification of every host-only item in `CHANGELOG.md`.
- Add a LICENSE file.

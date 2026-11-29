# Changelog

"HW" = verified on hardware (real fw 3.65 Enso; HENkaku spoofs 3.73 to user land). "Host" = unit/fake-server tested only, never run on a Vita.

## v2.2.0: open mode, banner toggle, activity line, stability (HW: real fw 3.65)
- No `token.txt` = open mode (any `auth` line, any FTP password). A token file, if present, is enforced; an invalid or unreadable one refuses everything (no fail-open). The plugin no longer generates a token.
- Settings: "Show on-screen banner" toggle (`ux0:data/pvremote/overlay.off`). Overlay: activity line from `status.txt` `act=` under the banner.
- Server: non-blocking recv/send with deadlines (fw 3.65 blocked recv may never time out), per-client socket close, atomic `status.txt`; overlay logs on change only; Settings `text_hook` early-outs for non-pv ids.
- Client: token optional everywhere (CLI, web UI, `vita_api`), `redact()` ignores tokens under 16 chars.

## v2.1.0: public release packaging (Host only, client only; plugin binaries unchanged)
- Standalone apps (PyInstaller, `packaging/`): macOS `Vita Remote.app` in a `.dmg`, Windows `VitaRemote.exe`, Linux `vita-remote-linux-x86_64`. Double-click starts the web UI on 127.0.0.1 (free port if 8080 is busy), opens the browser and keeps a window with the URL (macOS: Terminal; Ctrl+C or closing it quits). Any argument runs the CLI (`selftest`, `install-fresh`, ...); plugin files are bundled for `install-fresh`.
- Web UI remembers the Vita IP typed in the browser across ports (launcher `config.json`; never the token). UI server skips the reverse-DNS lookup in `HTTPServer.server_bind` (stalled startup ~35 s in the packaged app).
- `.github/workflows/release.yml`: selftest, matrix build, plugin bundle zip with `SHA256SUMS.txt`, GitHub Release on `v*` tags.
- Docs for the public repo: README rewrite, `docs/USAGE.md`, `docs/TROUBLESHOOTING.md`, `docs/REFERENCE.md` (old README reference), `LICENSE` (MIT), `THIRD_PARTY_NOTICES.md`, `RELEASE_NOTES.md`.
- The real-device crash dump test fixture is no longer in the repo (it held device network data); `crash_test` runs its checks only when a private copy is present (`plugin/test/fixtures-private/` or `$VR_REAL_DUMP`).

## Unreleased: packaging (Host only, client only)
- `pyproject.toml` (setuptools, no deps): `vita-remote` and `vita-remote-ui` console scripts. New `client/vr_launch.py` (remembers IP + token file path, `--open`, one-time prompt, hidden token paste kept in memory). `launchers/` (macOS `.command`, `.bat`, `.sh`, `make-macos-app.sh`).

## Unreleased: hardware deploy 2026-11-27 (HW: real fw 3.65)
Deployed on the real Vita: kernel 716655fd, user 76f2a496, settings e41a606a, overlay d82fb305; NoLockScreen (third party) in `*main`.
- HW verified: Settings toggle, live off, overlay banner v4 (60 fps with it on), `inputrec start|stop` on the home screen, Files tab write ops incl. Save with backup and stale-save refusal, `ftp push pull ls cat rm`.
- `inputrec start` fix (REVIEW 14a): SceCtrl/SceTouch are kernel modules, so runtime lookup from SceShell never resolved; now linked as weak syscall stubs. Still sees shell input only (a game needs a kernel-side reader).
- Overlay v4 (REVIEW 15): banner module revised after hardware runs; liveness via `status.txt`, reads `ur0:data/pvremote/enabled` mirror (see "off means off" below).
- FTP fixes (REVIEW 16): FTP thread priority 0x9C and bounded non-blocking I/O with a force-close path, after the web file manager wedged the server; regression `plugin/test/ftp_e2e_fm.py`.
- Client: `rm` of a protected path no longer ends in a Python traceback (double-loaded module `RemoteError`); regression in `selftest`.
- Not verified: shutdown, uninstall, install, plugins enable/disable, test runner/ci on a real app, watch, gamepad passthrough, find-image on a real app, .vpk drop-install, large-file speed, input effect or `inputrec` inside a game, real battery draw when off.

## Unreleased: "off" means off; `sleep` removed (2026-11-27, Host only, never run on a Vita)
- Removed the `sleep [display] get|off|<s>` command (registry key names never verified; did not work): plugin `sys.c`, client, web UI (whitelist + "Sleep settings" button), docs. `brightness` unchanged.
- Plugin off at boot (no `enabled`, safe mode, not SceShell, no kernel module): user `module_start` returns `SCE_KERNEL_START_NO_RESIDENT` (unloaded, nothing created) and writes `status.txt` `state=off`. Overlay module: no thread/hook unless `ur0:data/pvremote/enabled` (new mirror, written by the user module and Settings) exists at load.
- Live off: the awake thread checks the switch every 2 s (debounced: 2 misses); on off it stops server + clients + listener, FTP, install/popup, uninstall, netping/speedtest (clocks restored), auto-unlock, fps sampler, inputrec, then itself (no more power tick). Overlay hides, parks its hook (chain-on only) and exits its thread. On = next restart.
- `module_stop` now also stops the uninstall, perf and auto-unlock threads (`user/onoff.c` shared order). Settings toggle hint says what happens; Settings shows "off" for `state=off`.
- Host tests: `plugin/test/onoff_test.c` (decision, debounce, mirror, shutdown order), awake live-off exit (`host_test.c`), `status_off` (`status_test.c`), listener closed after stop (`server_e2e.py`).

## Unreleased: on-screen banner module (2026-11-26, Host only, never run on a Vita)
- New optional kernel module `plusvita_remote_overlay.skprx` (`plugin/overlay/`): "REMOTE CONTROL ON / anyone on this network can access this Vita" in the top-left over any app while the remote is enabled and alive. Not in the default config. Hook `ksceDisplaySetFrameBufInternal` (PSVshell precedent), installed lazily, user-copy primitives only.
- `overlay [status|on|off]` command (`plugin/user/sys.c`, `ux0:data/pvremote/overlay.off`) + client.
- Host tests: `plugin/test/overlay_test.c` (format gate, row clipping, layout; writes `dist/overlay-preview.png`), `crash_test.c` overlay command.

## Unreleased: session timeline + `inputrec` (2026-11-26, Host only, never run on a Vita)
- `session record` / `session report` (`client/vr_session.py`): concurrent recording over 3 connections, one self-contained HTML timeline with hitch flags and an in-browser bug-report zip.
- `inputrec start|stop|status|dump|clear` (`plugin/user/inputrec.c`, user-level, no hooks, no kernel change) + client `inputrec dump`, `record-from-vita FILE [--secs N]` -> macro for `replay`. Sees input only while SceShell has focus.
- Host tests: `plugin/test/inputrec_test.c` (store, deadzones, paged dump), `vr_session` selftest (converter, paging, record -> report).

## Unreleased: kernel `pvrFwInfo` + `pvrModules` (2026-11-26, Host only, never run on a Vita)
- `fwreal` and `sysinfo fw_kernel=`: real firmware from SceKblParam (not spoofed by HENkaku); `doctor` shows real vs spoofed.
- `appmods [pid|app]`: modules of a user process with segment base+size; used by `crash --symbols` (no raw dump) and `bundle`.
- `memmap` NOT built: no read-only kernel API lists a process's memory blocks (only lookup by address), so it would need sysmem internals or address probing.
- Older kernel module + new user module: `err kernel module too old for appmods|fwreal`; `sysinfo` prints `fw_kernel=n/a`.

## Unreleased (client only, Host: fake-server tested, never run on a Vita)
- Web UI **Files** tab (`client/vr_fm.py`): file manager over the plugin FTP (tree + list, breadcrumbs, bookmarks, search, chunked upload/zip download with progress + cancel, rename F2, copy/move, delete, editor with highlighting/line numbers/find-replace/conflict check/backups, image/hex/param.sfo viewers, drop-a-vpk install, diff vs `--fm-local-dir`). Replaces the Tests & Files browser (tab renamed Tests & Saves). HW: list/preview/download read-only on the real Vita; all writes Host only. `tools/fake_ftpd.py` gained MLSD/NLST/DELE/RMD/RNFR/RNTO/APPE/SIZE and an importable `serve()`; FakeVita reports its port via `$VR_FAKE_FTP_PORT`.
- `deploy` and `install-fresh` as pure python (`client/vr_deploy.py`, OS-agnostic, same safety as the bash scripts: lock, backups in the data dir, sha1 verify + restore, one reboot, 10 min wait, never retry); tested against `tools/fake_ftpd.py`. `tools/install-fresh.sh` is now a wrapper, `tools/deploy.sh` stays as legacy. Never run against a real Vita.
- `init <dir>`: VitaSDK project scaffold (CMake, logging sample, Makefile/justfile, VS Code, CLion notes, GitHub Actions HIL example). The generated project was not compiled (no VitaSDK here).
- `ci`: unattended install/launch/test/golden/perf/crash pipeline with JUnit and exit codes (`client/vr_ci.py`, `docs/CI.md`).
- Crash tooling (`client/vr_crash.py`): `crash --symbols` (ELF pick by name / build-id / base+size, addr2line or llvm-symbolizer, HEURISTIC backtrace from the raw dump), `crash-history` db hooked into `watch-crashes`, `run`, `watch`, `bundle`, `ci`; UI Crashes tab shows history + symbolized frames (`ui --symbols-dir`). The register layout used for the backtrace (r0-r12 = words 4-16) is inferred, unverified on a Vita.
- `log -f` live follow (`client/vr_follow.py`) and UI Logs stream (`client/vr_uilive.py`).
- `watch` hot-deploy loop (`client/vr_watch.py`) + web UI Watch toggle (path only from `ui --watch-dir`).
- `find-image`, `tap-image`, `wait-for-image` (`client/vr_find.py`, pure python SAD) + test steps `find_image`, `tap_image`, `wait_image`.
- `client/vita_api.py` `VitaRemote` library, `examples/api_example.py`, `examples/test_vita_example.py`.
- Web UI: browser Gamepad passthrough, pixel inspector, grid/crosshair, loupe, click-to-copy test step, Find on screen with template cropping (`client/vr_uix.py`).
- Portability: `client/vr_paths.py` (data dir: `%APPDATA%` on Windows), `ffmpeg`/`addr2line` lookup incl. `.exe`, `client/vr_portable.py` lint in `selftest`; "Mac" wording removed from messages. `tools/*.sh` remain bash.

## v2.0
Base (HW): TCP server with token auth, `ping info fbinfo log shot btn touch launch killapp install istatus restart ftp awake`, boot/safe-mode files, `*KERNEL` + `*main` modules.

Added, Host only unless noted:
- Input: `swipe`, `stick`, `mtouch`, `rtouch`, L2/R2 as rear corners, `record`/`replay`.
- Screen: `stream` (delta frames), `live`, `latency`, `wait-for-screen`, `imgdiff`.
- Apps/crash: `crashes`, `crash`, `apps`, `applog`, `uninstall`, `watch-crashes` (addr2line), `bundle`.
- Perf/net: `perf`, `fps`, `threads`, `clock`, `netping`, `speedtest`, `monitor`, `soak`.
- Device: `sysinfo storage wifi battery modules`, `doctor`, `brightness`, `sleep` (key names unverified).
- Dev loop: `unlock` (+ `autounlock.on`), `wait-ready`, `run`, `tools/deploy.sh` (HW use for deploys; unlock step host only), `plugins`.
- Tests/files: `test` (JSON/py, JUnit/HTML), `golden`, `push pull ls cat rm`, `savedata`.
- Web UI (`ui`): Dashboard, Install & run, Logs, Crashes, Perf & net, Macros & checks, Input, System, Tests & Files. UI render/security host-tested.
- Install notification popup (opt-in `popup.on`), Settings page plugin (`plusvita_remote_settings.suprx`, optional): both untested on hardware. Enable-on-boot row verified on fw 3.73.
- Up to 3 concurrent clients (host e2e only).
- `tools/install-fresh.sh` first-time installer over VitaShell FTP + `tools/install_fresh_test.sh` (fake FTP; not run on a real Vita).
- Docs: README restructure, `docs/GUIDE.md`, `docs/COMMANDS.md`, `docs/ROADMAP.md`.

Licensing: `dist/head.bin` is GPL-3.0-or-later VitaShell data (notice in `dist/head.bin.NOTICE.txt`, present). No project LICENSE file yet.

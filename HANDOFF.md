# vita-remote — handoff for the next developer/agent

Read this, then `README.md`, `docs/REFERENCE.md`, `dist/INSTALL.md`, `dist/REVIEW.md` (sections 11-17 = latest reviews, failure modes, open risks), `CHANGELOG.md` (HW vs Host markers), `docs/ROADMAP.md`.

> **Path note:** build tools break on paths with spaces; this repo lives under `ps plus/`. Per shell:
> `export VR=/tmp/vita-remote; ln -sfn "<abs path of this repo>" $VR` and use `$VR/...`. Nothing depends on the symlink.

## What it is
taiHEN plugin set for a PS Vita (HENkaku/Enso) that lets a host (Mac/Linux/Windows) drive the console over Wi-Fi: screenshots/stream/record, button/touch/stick injection, logs, launch/kill/install apps, FTP, perf/battery/storage readouts, crash tools, a web UI, test runner/CI. Purpose: let a developer (or an agent) test Vita apps hands-free. Device-wide (not hooked to one app).

**Real firmware is 3.65 (Enso). HENkaku spoofs 3.73 to user land**, so `info` says 3.73; `fwreal` / `sysinfo fw_kernel=` / `doctor` show the real value (kernel reads SceKblParam). Wi-Fi 2.4 GHz only.

### Modules deployed on the real Vita (sha1 prefixes = `dist/`)
| Module | Config line | sha1 |
|---|---|---|
| `plusvita_remote_kernel.skprx` | `*KERNEL` | 716655fd |
| `plusvita_remote.suprx` (user, inside SceShell) | `*main` | 76f2a496 |
| `plusvita_remote_settings.suprx` (Settings > Network toggle) | `*NPXS10015` | e41a606a |
| `plusvita_remote_overlay.skprx` (on-screen banner, v4) | `*KERNEL` | d82fb305 |
| `nolockscreen.suprx`, third party (TheOfficialFloW/VitaTweaks) | `*main` in `ur0:tai/config.txt` | n/a |

Verify the live hashes with `deploy --dry-run` / FTP before assuming this table is current.

## Connecting
| Item | Value / how |
|---|---|
| IP | e.g. 192.168.1.50 (example; DHCP can change it). Vita: Settings > Network > Connection Status, or VitaShell FTP banner, or `arp -a`. |
| Protocol | TCP 5555, token auth. `nc -zv <ip> 5555`. |
| Token | `$VR/token.txt` (git-ignored, mode 600); on Vita `ux0:data/pvremote/token.txt`. Lost: VitaShell, SELECT -> FTP on 1337 (anonymous), download it. Never commit/paste. Sent in cleartext on the LAN. |
| Client | `export VITA_IP=… VITA_TOKEN_FILE=$VR/token.txt; python3 $VR/client/vita_remote.py info` |
| Files | `ftp on` -> plugin FTP port 2121, user `pv`, password = token. `ftp off` when done (auto-off after 15 idle min). Fallback: VitaShell FTP 1337. |
| Logs | `ux0:data/pvremote/boot.log`, `kernel.log`, `overlay.log`; `log`, `crash`, `doctor` commands. |

## Verified on hardware vs host-only
Source of truth: CHANGELOG HW/Host markers and `dist/REVIEW.md` per-section headers.

| Verified ON HARDWARE (real fw 3.65) | NOT verified (Host/fake-server tests only) |
|---|---|
| `info perf fps threads appmods fwreal sysinfo storage wifi battery modules doctor` | `shutdown`, `uninstall`, `install` (VPK), `plugins enable/disable` |
| `crash crashes apps launch killapp` | test runner / `ci` on a real app, `watch` hot-deploy |
| `shot stream live record-video latency` | gamepad passthrough, `find-image` on a real app, `.vpk` drop-install in web UI |
| `btn touch mtouch rtouch swipe stick` (accepted) | large-file transfer speed |
| `brightness clock awake overlay` (banner on: 60 fps) | input *effect* inside a game |
| `ftp push pull ls cat rm` | `inputrec` inside a game (shell sees only shell input) |
| `bundle session monitor netping lagcheck` | real battery draw when off |
| `inputrec start/stop` on the home screen | `ftp ... unsafe`, PASV behind NAT |
| Web UI Files tab write ops: upload, rename, mkdir, copy, move, delete, overwrite-edit, Save with backup, stale-save refusal | `unlock` auto path beyond what was seen |
| Settings toggle + live off; overlay banner | |

## Settings toggle semantics ("off means off")
- Switch: `ux0:data/pvremote/enabled` (Settings toggle creates/removes it). Mirror for the overlay kernel module (ux0 not mounted at kernel load): `ur0:data/pvremote/enabled`, kept in sync by the user module each boot and on live off, and written by Settings (best effort).
- Safe mode: `ur0:data/pvremote/disable` (preferred, always mounted) or `ux0:data/pvremote/disable`: both modules do nothing.
- Off at boot: user `module_start` returns `SCE_KERNEL_START_NO_RESIDENT` (unloaded, no thread/socket/hook), writes `status.txt` `state=off`. Overlay starts no thread unless the ur0 mirror exists. Kernel module has no thread; unchanged.
- Off while running: awake thread checks every 2 s (2 misses), `onoff_shutdown`: server, clients, listener, FTP, install/popup, uninstall, netping/speedtest (clocks restored), auto-unlock, fps, inputrec, then itself. Applies within ~4 s. Overlay hides, parks its hook, exits its thread. Kernel touch hooks (only if `touch` ran) stay until reboot (pass-through).
- **Turning on needs a restart.** Overlay shows the banner from the boot after the mirror exists.
- Other flag files: `autounlock.on`, `popup.on`, `overlay.off`, `lockref.bin` (all `ux0:data/pvremote/`).
- Details/risks: REVIEW §17.

## Deploy procedure and lessons
`python3 client/vita_remote.py deploy --user [--kernel] [--autounlock] [--dry-run]` (`client/vr_deploy.py`). It: takes a lock, backs up the device module to `~/.vita-remote/backups`, uploads over the plugin/VitaShell FTP, hash-verifies (restores on mismatch), reboots once, waits up to 10 min, never retries. Legacy bash: `tools/deploy.sh`, `tools/deploy-plugin.sh`; first install: `install-fresh` (`tools/install-fresh.sh` wrapper).
- **NEVER run two deploys at once** (an overlapping pair once corrupted an upload; the lock file is the guard, do not delete it blindly).
- Boot to plugin-ready can take ~6 min after reboot (lock screen, Wi-Fi). Wait up to 10 min; do not re-reboot.
- Kernel and overlay module changes need a full reboot (and a copy of the previous file in `backup/` first).
- **Recovery:** hold **L** at power-on (skips plugins) -> start VitaShell -> SELECT for its FTP on 1337 (anonymous) -> restore from `backup/` / `~/.vita-remote/backups` (`config.txt.pre-*` for taiHEN config). Config is `ur0:tai/config.txt` (or `ux0:tai/config.txt` if that exists: then only it is read).
- The plugin FTP could wedge under CPU starvation (web file manager, REVIEW §16): fixed with FTP thread priority 0x9C (`FTP_PRIO`, numerically below the 0xA0 stream loop = higher priority) and bounded non-blocking I/O with a force-close path. Regression tests: `plugin/test/ftp_e2e_fm.py`, `ftp_test.c`. If `ftp off` says "still stopping", only a restart clears it.
- **Double-loaded module bug:** `vita_remote.py` run as a script is loaded as both `__main__` and `vita_remote`, so helper modules raised a different `RemoteError` class than the one `main()` caught (traceback on `rm` of a protected path). Fixed; regression in `selftest`: `rm --yes ux0:data/pvremote/x` must print "protected", no Traceback).  Keep that regression.
- If the Vita drops Wi-Fi when idle or the plugin is wedged (pings answer slowly, ports closed): nothing remote can fix it; a human reboots/wakes it (also check the lock screen after restart; NoLockScreen is installed to reduce this).

## Hard-won rules (still valid)
1. **Late-loaded user modules are weak-import NULL forever** (SceNet, ScePromoterUtil): resolve at runtime with `taiGetModuleExportFunc` + NULL checks (`imports.c`). **But SceCtrl/SceTouch are kernel modules with syscall user libs: link them as `_stub_weak` (`plugin/CMakeLists.txt`), runtime lookup from SceShell can never find them** (REVIEW §14a).
2. Never block `module_start`; never hook at boot (touch hooks lazy on first `touch`; overlay hook lazy once active).
3. Build paths must not contain spaces.
4. Kernel code: validate every user pointer (`ksceKernelCopy*User`), no big stack locals, no file flush from syscall context. Independent hostile review before anything runs in SceShell/kernel finds real bugs every pass. User thread priorities are 0x40..0xBF.
5. `awake` ticks regardless of charging (a charging Vita still suspends and drops Wi-Fi); stops on power-button press; 30 min no-activity cap.
6. After any restart the Vita is on the lock screen; remote `launch` does not work from it. `unlock` / `autounlock.on` exist (`unlock.c`, thumbnail vs `lockref.bin`; `unlock learn` while locked); check `unlock: result` in `log` if it fails.
7. System dialogs need focus moved first (right twice, screenshot, verify OK, cross); `launch` kills the running app first to avoid the dialog.
8. Server: up to 3 clients, one command lock, one stream owner, 300 s idle timeout. Client opens one connection per command.
9. `ur0:` is writable over plugin FTP; FTP password = full-trust token; system partitions hidden unless `ftp on unsafe` (can brick).
10. No `sleep` command (removed: registry keys unverified). `brightness` stays.

## Architecture map
- `plugin/kernel/` -> `plusvita_remote_kernel.skprx`: `main.c`, `klog.*` (RAM ring log), `screen.c` (fb shot), `input.c` (injection), `threads.c`, `procinfo.c` (fwreal/appmods). Keep tiny.
- `plugin/overlay/` -> `plusvita_remote_overlay.skprx`: `ovl_main.c` (hook `ksceDisplaySetFrameBufInternal`), pure `ovl_draw.h`, `font8x8.h`.
- `plugin/settings/` -> `plusvita_remote_settings.suprx` (Settings page; string ids via `scePafToplevelGetText`, ref: Wi-Fi Turbo settings).
- `plugin/user/` -> `plusvita_remote.suprx`: `main.c`, `server.c` (TCP 5555), `onoff.c` (off switch/shutdown order), `unlock.c`, `status.c`, `sysinfo.c`, `metrics.c` (fps), `perf.c`, `inputrec.c`, `popup.c`, `install.c`(+`unzip.c`,`sha1.c`), `ftp.c`/`ftppath.c`, `awake.c`, `launch.c`, `apps.c`, `crash.c`, `sys.c` (brightness/overlay), `stream.c`, `imports.c`. Shared: `plugin/common.h`, `pvstatus.h`.
- `client/`: `vita_remote.py` (entry, `selftest`), `vr_cli.py`, `vita_api.py` (`VitaRemote` lib), `vr_ui.py` + `vr_uix.py`/`vr_uilive.py`/`vr_uidev.py` (web UI), `vr_fm.py` (Files tab), `vr_tf.py`, `vr_extra.py`, `vr_session.py`, `vr_test.py`, `vr_ci.py`, `vr_sync.py`, `vr_tools.py`, `vr_dev.py`, `vr_deploy.py`, `vr_init.py`, `vr_crash.py`, `vr_follow.py`, `vr_find.py`, `vr_watch.py`, `vr_info.py`, `vr_screen.py`, `vr_paths.py` (data dir), `vr_portable.py` (lint). Stdlib only.
- `tools/`: `deploy*.sh`, `install-fresh.sh`, `fake_ftpd.py`, `parse-crash.py`, `contact-sheet.py`. `dist/`: built binaries + docs. `backup/`: old modules/configs.

## Test and build
```sh
export VITASDK=$HOME/vitasdk PATH=$HOME/vitasdk/bin:$PATH
cmake -S $VR/plugin -B /tmp/pvr2 -G Ninja && cmake --build /tmp/pvr2
$VR/plugin/test/run.sh                 # host C tests + server/FTP e2e + VPK extractor
python3 $VR/client/vita_remote.py selftest   # protocol/UI/deploy/regressions vs fake server
$VR/tools/deploy_test.sh               # deploy script vs fake FTP
$VR/tools/install_fresh_test.sh        # first-time installer vs fake FTP
```
Copy rebuilt binaries to `dist/` only after tests pass; update the sha table above.

## Known issues / roadmap
- `sleep` removed. Modal install lock not feasible from SceShell (sceMsgDialog cannot draw there). Real GPU load n/a. `memmap` skipped (no read-only kernel API). `inputrec` inside a game needs a kernel-side reader (`ksceCtrlPeekBufferPositive`); today it sees shell input only. Live re-enable without restart not done (would need an idle watcher thread).
- MIT `LICENSE`; `dist/head.bin` is GPL-3.0 VitaShell data (`THIRD_PARTY_NOTICES.md`). Token is cleartext on the LAN. 3-client limit and one global command lock. `NO_RESIDENT` return from a `*main` plugin is only partly proven (revert `IDLE` in `user/main.c` if the loader misbehaves).
- Open: hardware-verify every NOT-verified item above; `docs/ROADMAP.md` lists unbuilt ideas (memory peek, breakpoint-lite, OCR wait, Wi-Fi scan, power profiles).

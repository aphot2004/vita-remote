# Technical reference

Moved from the README. IP addresses in examples (192.168.1.50 etc.) are placeholders: use your Vita's address.

## Commands and UI tabs
| Area | Commands / UI tab |
|---|---|
| Screen | `shot`, `stream`, `live`, `fbinfo`, `wait-for-screen`, `imgdiff`, `golden`, `find-image`, `tap-image`, `wait-for-image`; UI live view, pixel inspector, grid, loupe, Find on screen |
| Input | `btn`, `touch`, `mtouch`, `rtouch`, `swipe`, `stick`, `record`/`replay`; UI pad, sticks, rear pad, browser gamepad passthrough |
| Apps | `install`, `istatus`, `launch`, `killapp`, `uninstall`, `apps`, `applog`, `log -f`, `run`, `watch`; UI Install & run (+ Watch toggle), Logs stream |
| Crash | `crashes`, `crash [--symbols]`, `crash-history`, `watch-crashes`, `bundle`; UI Crashes banner, history, symbolized frames |
| Project & CI | `init` (scaffold a VitaSDK project), `ci` (unattended pipeline, JUnit, exit codes; `docs/CI.md`), `deploy`, `install-fresh` (pure python) |
| Perf | `perf`, `fps`, `threads`, `appmods`, `clock`, `monitor`, `soak`, `latency`; UI Perf & net |
| Network | `netping`, `speedtest`/`speedserver`, `wifi`; UI Perf & net |
| System | `info`, `sysinfo`, `storage`, `battery`, `modules`, `doctor`, `awake`, `brightness`, `unlock`, `wait-ready`, `restart`/`reboot`/`shutdown`, `ftp`, `plugins`, `overlay` (optional on-screen banner module, see `dist/INSTALL.md`); UI Dashboard, System |
| Tests | `test` (JSON/py scripts, JUnit + HTML report), `golden`, `soak`; UI Macros & checks, Tests & Saves |
| Files | `push`, `pull`, `ls`, `cat`, `rm`, `savedata`; UI Files tab (file manager), save data in Tests & Saves |
| Capture & diagnosis | `record-video`, `ab`/`ab-run`, `profile`, `lagcheck`; UI Record button, Lag check, Profiles, log filter, macro editor |

Python API: `client/vita_api.py` (`from vita_api import VitaRemote`; `examples/api_example.py`, `examples/test_vita_example.py` pytest-style, no pytest needed with `--fake`).
Hot deploy: `vita_remote.py watch build/ ABCD12345` redeploys on every new `.vpk`; in the UI start with `ui --watch-dir build/` to enable the Watch toggle (the browser never supplies paths).
Platforms: client and UI are stdlib Python 3 and run on Windows, Linux and macOS (data in `~/.vita-remote`, `%APPDATA%\vita-remote` on Windows, or `$VITA_REMOTE_HOME`; `ffmpeg`/`arm-vita-eabi-addr2line` optional on PATH). Plugin deploy and first-time install are pure python too (`deploy`, `install-fresh`); `tools/deploy.sh`, `tools/install-fresh.sh` remain as legacy bash (the latter now just calls the python). Not tested on Windows or Linux by me (selftest runs a portability lint, `client/vr_portable.py`).

## CLI quickstart (from a source checkout)

**Install & launch** (stdlib only, Python 3.8+; no device contact):
- `pip install .` or `pipx install .` in the repo, then `vita-remote selftest`, `vita-remote --help`, `vita-remote-ui --open`.
- Double-click `launchers/Vita Remote.command` (macOS; `launchers/make-macos-app.sh` builds `dist-app/Vita Remote.app`), `launchers/vita-remote.bat` (Windows), `launchers/vita-remote.sh` (Linux).
- No install: `python3 client/vita_remote.py ui`.
- The launcher remembers the Vita IP and token *file path* in `config.json` in the data dir (never the token) and prompts once if missing. UI stays on 127.0.0.1. See `docs/GUIDE.md`.

1. Start VitaShell on the Vita, press SELECT (FTP, port 1337). Note the IP.
2. `python3 client/vita_remote.py install-fresh <vita-ip> --dry-run`, then without `--dry-run` (`tools/install-fresh.sh` is a wrapper). It uploads the modules, backs up and edits `config.txt`, creates `ux0:data/pvremote/enabled`.
3. Reboot the Vita. First plugin start can take ~6 min. Hold L at power-on if it will not boot.
4. In VitaShell (FTP again) download `ux0:data/pvremote/token.txt`. Keep it private.
5. `export VITA_IP=<ip> VITA_TOKEN_FILE=<token.txt>` then:

```sh
python3 client/vita_remote.py wait-ready      # waits for the plugin, unlocks
python3 client/vita_remote.py doctor          # PASS/WARN/FAIL with fixes
python3 client/vita_remote.py shot a.png
python3 client/vita_remote.py run my.vpk MYAPP00001   # install, launch, tail log, crash summary
python3 client/vita_remote.py ui              # web UI on http://127.0.0.1:8080
```

Manual install and recovery: `../dist/INSTALL.md`.

## Layout

| Path | What |
|---|---|
| `plugin/kernel/` | `plusvita_remote_kernel.skprx` (`*KERNEL`): log ring (`klog.c`), screenshot (`screen.c`), input (`input.c`), the `SceVitaRemote` syscalls (`main.c`). |
| `plugin/user/` | `plusvita_remote.suprx` (`*main`, inside SceShell): start-up (`main.c`), TCP server (`server.c`), runtime imports (`imports.c`), logging (`ulog.c`), VPK install (`install.c`, `unzip.c`, `sha1.c`, progress notification `popup.c`), FTP server (`ftp.c`; the parser and path sandbox are in `ftppath.c`), stay-awake (`awake.c`), launch sequencing (`launch.c`), crash dump parser (`crash.c`), app list/log/uninstall (`apps.c`), brightness/overlay (`sys.c`), the on/off switch (`onoff.c`). |
| `plugin/common.h` | The kernel/user ABI. `plugin/kernel.yml` exports the syscall library. |
| `plugin/settings/` | `plusvita_remote_settings.suprx` (`*NPXS10015`, optional, untested on hardware): Settings > Network > Vita Remote control panel. Enable-on-boot row (creates/deletes `ux0:data/pvremote/enabled`, verified on fw 3.73) plus, untested on hardware: info rows from `ux0:data/pvremote/status.txt` (IP:5555, FTP ip:port + user, version/uptime/client/awake/battery/install, last crash dump) and FTP / Stay awake / Restart console rows that append whitelisted lines to `cmd.txt`. `plugin/user/status.c` writes the status (every 5 s and on change) and runs the commands; format in `plugin/pvstatus.h`. Every string is an id resolved by the `scePafToplevelGetText` hook; installs no hooks if any import is missing. |
| `plugin/test/` | Host tests (`run.sh`): VPK path, awake policy, launch sequencing on a simulated Vita, FTP parser/sandbox unit tests, and an FTP end-to-end test that runs the real `ftp.c` on BSD sockets against Python's ftplib. |
| `client/vita_remote.py` | Mac client (python3 stdlib). `selftest` runs the protocol against a fake in-process server. `vr_screen.py` stream/image helpers, `vr_ui.py` local web UI (`ui`). |
| `dist/` | Built binaries, `config-snippet.txt`, `INSTALL.md`, `REVIEW.md`, `head.bin` (VitaShell data template, GPL-3.0). |

## Build

Build from a space-free symlink (`export VR=/tmp/vita-remote; ln -sfn "<this repo>" $VR`):

```sh
export VITASDK=$HOME/vitasdk PATH=$HOME/vitasdk/bin:$PATH
cmake -S $VR/plugin -B /tmp/pvr2 -G Ninja && cmake --build /tmp/pvr2
cp /tmp/pvr2/plusvita_remote_kernel.skprx /tmp/pvr2/plusvita_remote.suprx $VR/dist/
$VR/plugin/test/run.sh                       # host tests (cc + zlib + python3)
python3 $VR/client/vita_remote.py selftest   # client/protocol self-test
```

## Enable

Default is **OFF**. Create `ux0:data/pvremote/enabled` to enable (or the Settings > Network > Vita Remote toggle). **Off means nothing runs**: at boot the user module unloads itself (no thread, socket or hook) and the overlay module starts no thread; switching off while running (toggle, or deleting `enabled`) stops every thread, socket, FTP and stay-awake tick within ~4 s and leaves a `state=off` status. Turning it back on needs a console restart. The user module mirrors the switch to `ur0:data/pvremote/enabled` for the overlay module (ux0 is not mounted when kernel modules load). Create `ur0:data/pvremote/disable` for safe mode, where both modules do nothing. ur0 is the reliable location; the ux0 equivalent also works for the user module. `dist/INSTALL.md` has the full steps and recovery (hold L at boot).

## Protocol (TCP 5555, up to 3 clients, one line per command)

Up to 3 authenticated clients at once (one thread each in SceShell); a 4th connection gets `err busy (too many clients)` and is closed. Commands of all clients run one at a time under one lock, so a slow command (`launch` ~25 s, a long `btn` hold) delays the others and the stream; only one client may `stream` (`err stream busy`, and only the owner can `stream stop`). A failed auth holds its slot for 1 s. The first line must be `auth <token>`, where the token is in `ux0:data/pvremote/token.txt`. The server replies `ok` or `err auth`. Each command then gets exactly one reply line (`ok ...`, `err ...` or data), except `shot` and `log`, which are followed by binary data, and the text commands below, which reply either one line or `text <len>` followed by `len` bytes.

| Command | Reply |
|---|---|
| `ping` | `pong` |
| `shot [0\|1]` | `ppm <len>` + P6 480x272. Framebuffer index: auto if omitted. |
| `btn <a+b> [ms]` | `ok` after the hold plus an explicit release. Names: cross circle square triangle up down left right l r start select ps none. ms ≤ 5000, default 100. |
| `touch <x> <y> [ms]` | `ok`. x 0–959, y 0–543. |
| `mtouch x,y x,y … [ms]` | Multi-touch, ≤6 front points, same ranges; returns at once, plugin holds ms (default 100, ≤5000). |
| `rtouch x,y … [ms]` | Rear panel, ≤4 points, x 0–959, y 0–443; returns at once. |
| `swipe x1 y1 x2 y2 [ms]` | Linear front drag (~16 ms steps), blocks ms (32–5000, default 300), then lifts. |
| `stick l\|r x y [ms]` | Analog stick, x/y −127..127 (0 = center), other stick centered; blocks ms then re-centers. Uses `ksceCtrlSetAnalogEmulation` (unverified on hardware). |

Client-only: `btn l+r2 200` — **L2/R2 = rear-touch corners** (60,60)/(900,60), the usual Vita remap convention (no L2/R2 ctrl bits exist); the client sends `rtouch` then `btn`. `record <file>` (stdin REPL; logs btn/touch/mtouch/rtouch/stick/swipe with timestamps) and `replay <file> [speed]`.
| `log [n]` | `log <len>` + text |
| `stream [fps 1-30] [scale 1\|2\|4\|8]` | `stream <w> <h> <fps> <scale>` (defaults 10, 2 = 240x136), then until `stream stop`: frames `F` `<flags=0>` `<u32 LE len>` + delta payload (RGB, nearest-neighbour downscale; token format in `plugin/user/stream_enc.h`; empty payload = unchanged). Other commands (`btn`, `touch`, ...) still work mid-stream; their reply lines arrive between frames (a frame starts with byte `F`, a reply line never does). Buffers (~3 frames) are allocated only while streaming. |
| `stream stop` | `ok stream stopped` / `ok stream not running` |
| `info` | `info version=… fw=… battery=… charging=… shell_free_user=… fb0_title=… fb1_title=… kstatus=… install=… ftp=off\|on:<port> awake=on\|off\|off(no thread)` |
| `fbinfo` | Both framebuffer slots (pid, title, base, pitch, format, size, vblank). |
| `launch <TITLEID> [keep]` / `killapp` | `ok` / `err <code>` / `err launch not started`. launch closes the running app first (no "will close" prompt) unless it is the target or `keep` is given, waits for it to exit, and checks the target started (screen owner or running-app list changed), with one retry (up to about 25 s). |
| `install <ux0:…vpk> [nopopup]` | `ok started`. Poll with `istatus`: `run <stage> n/m`, then `ok installed <TITLEID>` or `err <stage>: <reason>`. If `ux0:data/pvremote/popup.on` exists (opt-in) and `nopopup` is not given, the Vita shows a system notification "Installing <vpk name>" with a percentage, then "Installed" / "Install failed: <reason>" (`popup.c`, SceNotificationUtil, own thread, 10 min watchdog, no popup if anything fails). **Not modal**: sceMsgDialog cannot draw from a SceShell plugin (needs the caller's own GXM frame loop), so input is not locked. Untested on hardware. |
| `restart` / `reboot` / `shutdown` | `ok`, then the action 500 ms later. restart and reboot are both a cold reset; shutdown is standby. |
| `ftp on [port] [unsafe] [idle=min]` | `ok ftp port=<bound> user=pv unsafe=0 idle_min=15`. Built-in FTP server (PASV), login `pv` / token. Defaults: port 2121, next free up to +10. |
| `ftp off` / `ftp status` | `ok ftp off` / `ftp state=… port=… client=… unsafe=… idle_min=… idle_left_s=…` |
| `awake on\|off\|auto\|status\|grace <sec>` | `ok awake mode=… active=… sessions=… grace_s=… thread=… power=… battery=… charging=…`. auto (default) prevents auto-suspend while a client or FTP session is connected and for 5 min after (also while charging); the screen still dims. Released on the power button, and in auto after 30 min with no activity. |
| `netping <ipv4> [n≤100] [port]` | `ok started` (worker thread). Poll `nstatus`: `run ping <phase> i/n`, then `ok ping host=… sent=… recv=… loss_pct=… rtt_us min=… avg=… max=… jitter=…`. RTT is TCP connect time (RST counts as a reply; timeout 1 s = loss); default port 80. |
| `speedtest <ipv4> <port> <secs≤60>` | `ok started`; poll `nstatus`: `run speed down\|up t/s`, then `ok speed … down_kbps=… up_kbps=…`. Needs the Mac helper `vita_remote.py speedserver [port]` (default 5556); the CLI fills in the Mac's IP. `nstop` cancels. |
| `perf` | `perf cpu_mhz= bus_mhz= gpu_mhz= xbar_mhz= cpu_load=c0/c1/c2/c3 gpu_load=n/a mem_user_free= mem_cdram_free= mem_phycont_free= batt_pct= charging= temp_c= volt_mv= cycles=` (-1 = unavailable). `cpu_load` = per-core busy % of SceShell + foreground-app threads (`pvrThreads` run-time growth) since the previous `perf` (or over 200 ms); `gpu_load` has no known firmware counter, so it is always n/a. The `mem_*` values come from `sceKernelGetFreeMemorySize`, which reports the **calling process's (SceShell's) budget**, not system RAM; a negative user value (SceShell over budget) is shown as -1. |
| `fps [secs 1-10]` | `fps <n.n> pid= title= window_ms= flips= frame_ms avg= worst= hitches= repeated_vblanks= setfb= src=vblank\|poll4ms`. The first call starts a sampler thread in SceShell (it exits 30 s after the last `fps`) and waits `secs` to fill the window; later calls answer at once, so polling `fps 1` gives a live graph (`vita_remote.py fps --watch`). On every vblank it reads the main framebuffer (`pvrFbInfo`): a changed base address = one flip. `worst` includes the still-open frame (frozen screen shows), hitch = frame > 1.5x the window average, `repeated_vblanks` = 60 Hz refreshes with no new frame. Single-buffered apps read 0 fps. `setfb` counts changes of the firmware `vblankcount` field (diagnostic, meaning unverified). |
| `appmods [pid\|app]` | `text` body: header + one row per module: `0x<uid> <name> <base>+<size> ...` (segment 0 = text, 1 = data; no paths), max 64 (`total=` = loaded count). Default = owner of the main framebuffer. Kernel `pvrModules`: read-only `ksceKernelGetModuleList`/`GetModuleInfo` (SceModulemgrForKernel, runtime-resolved: 3.63+ NIDs first, then 3.60), kernel pid refused, statics under a mutex, copy-out checked. `crash --symbols` without a raw dump uses it to pick the right segment when it agrees with the summary (process still alive); `bundle` saves it as `appmods.txt`. |
| `threads [pid\|app]` | `text` body: header + one row per thread (uid, prio, last cpu, affinity, state, run_ms, preemptions, stack base, stack size, name), max 64. Default = owner of the main framebuffer. Kernel `pvrThreads`: read-only `ksceKernelGetThreadIdList`/`GetThreadInfo` (runtime-resolved), kernel pid refused, statics under a mutex, copy-out checked. |
| `clock cpu\|gpu\|bus\|xbar <mhz>` / `clock reset` | `ok clock <dom>=<readback>(req <mhz>)`; value clamped to cpu 41-444, gpu 41-222, bus/xbar 55-222, garbage -> `err`. reset restores the values seen before the first change. |
| `crashes` | `text <len>` + up to 10 newest `ux0:data/psp2core-*.psp2dmp` (`name bytes yyyy-mm-dd hh:mm`) |
| `crash [name]` | `text <len>` + summary parsed on the Vita (newest if no name): crashed thread (first THREAD_REG_INFO record, heuristic like `tools/parse-crash.py`), pc/lr/sp as `module+0xoff`, module bases. pc=0 = call through NULL. |
| `apps` | `text <len>`: `<TITLEID> <title> [running]` per `ux0:app/*` (title from `sce_sys/param.sfo`; running = owns a framebuffer). |
| `applog <TITLEID> [n≤500]` | `text <len>`: line 1 `source: …`, then last n lines of the newest `*.log` / `*log*.txt` in `ux0:data/<TID>/` (or `ux0:data/<TID>.log`); else the kernel log ring filtered by TID. Apps that log elsewhere are not found. |
| `uninstall <TITLEID>` / `uninstall status` | `ok started`, then `status` -> `run …` / `ok uninstalled <TID>` / `err <why>` (ScePromoterUtil DeletePkg on a worker thread). Refuses `NPXS*` (system/shell), non-ux0 apps, the running app, and while an install runs. Save data is not removed. |
| `brightness [get\|0-100]` | `ok brightness=<pct> raw=<n> max=<n>` (AVConfig set + `/CONFIG/DISPLAY` registry mirror). |
| `unlock [status\|learn]` | `unlock` (`plugin/user/unlock.c`): wake tick + PS button, then swipe up, max 3 attempts, each verified by a 32x17 luma thumbnail of the screen vs `ux0:data/pvremote/lockref.bin`. Reply `ok unlocked tries=n` / `ok unverified ...` (no reference) / `err still locked ...`. `status` -> `unlock ref=yes\|none state=locked\|unlocked\|off\|unknown auto=on\|off`. `learn` stores the CURRENT screen as the lock-screen reference (refuses a black screen); run it once while the lock screen shows (`tools/deploy.sh` does it after the reboot when there is no reference). **Untested on hardware.** |
| `inputrec start\|stop\|status\|dump [from]\|clear` | `inputrec` (`plugin/user/inputrec.c`): user-level thread polls `sceCtrlPeekBufferPositive` + `sceTouchPeek` (front, first point) at ~60 Hz, both resolved at runtime (no ctrl function = `err`, no touch = buttons/sticks only); change-only store, max 20 000 events, auto-stop after 10 min. `status` -> `inputrec state=run\|stopped\|idle events= dur_ms= samples= intercepted= read_errs= full= auto_stopped= touch=`. `dump [from]` -> `text` reply: header `inputrec_dump from= next= events= end_ms= state=`, lines `ms buttons_hex lx ly rx ry [tx ty]` (page until next=events). `clear` frees the 320 KB buffer. **Runs in SceShell: sees input only while SceShell has the input focus (home screen, LiveArea, system UI); in a game it reads `SCE_CTRL_INTERCEPTED` (counted as `intercepted=`). Untested on hardware.** |
| `quit` | `bye` |

Client-only helpers (`client/vr_screen.py`, stdlib; options go after the command): `live [fps] [scale] [--seconds N] [--dir D] [--every N] [--window]` (FPS counter, `D/latest.png`), `latency <btn> [--runs N]` (press to first changed frame, measured on the stream), `wait-for-screen <ref.ppm|png> [--timeout s] [--threshold t] [--region x,y,w,h]` (exit 1 on timeout), `imgdiff a b [--threshold t] [--region ...]` (mean abs diff, % changed; exit 0 same, 1 differs, 2 error).

Client-only tools (`client/vr_tools.py`):
- `watch-crashes [--interval 5] [--elf app.elf] [--module NAME]`: polls `crashes`; for every dump that appears after start prints the `crash` summary. With `--elf`, `module+0xoff` on pc/lr/stack lines is symbolized with `arm-vita-eabi-addr2line` (PATH or `~/vitasdk/bin`) as ELF first PT_LOAD vaddr + offset, for non-`Sce*` modules (or `--module`). Heuristic: offsets into a data segment symbolize wrong.
- `bundle [out.zip]`: `info`, `perf`, `fps 1`, `threads`, `appmods`, `log 1000`, `applog` of the app on screen, `crashes` + newest `crash` summary, a screenshot, and over the plugin FTP `ur0:tai/config.txt`, `ux0:data/pvremote/*` (any name containing `token` excluded) and the newest raw dump; `manifest.json` lists files and per-item errors. The token is overwritten (same length, also inside gzip dumps) in every member. FTP is switched on/off around it if it was off.
- `plugins list | enable <name> | disable <name> [--section S] [--force] [--backup-dir D]`: edits `ur0:tai/config.txt` over the plugin FTP. Name = path, file name or stem; `--section` (e.g. `main`, `KERNEL`, `NPXS10015`) disambiguates. Before writing: copy to `~/.vita-remote/backups/config.txt.<ts>` and `ur0:tai/config.txt.bak-<ts>` (verified). Only adds/removes a leading `# ` on one line (never deletes), refuses `plusvita_remote*` and `henkaku.*` lines unless `--force`, re-downloads to verify (re-uploads the original on mismatch), prints recovery steps (hold L at boot, restore the backup). Applies after `restart`.

## Device facts and `doctor`
`sysinfo`, `storage`, `wifi`, `battery`, `modules` (plugin, `sysinfo.c`) and `doctor` (client, `vr_info.py`). Read-only; **never** output a serial, PSN/account id, MAC/BSSID or SSID (plugin does not read them; client parsers drop non-whitelisted keys).
| Command | Reply |
|---|---|
| `sysinfo` | `model= fw_user= fw_user_raw= fw_kernel= enso= taihen= uptime_s= plugin=`. `fw_user` is what user land sees (HENkaku spoofs it: 3.73 on a real 3.65). `fw_kernel` is the real version from the kernel boot parameters (`pvrFwInfo`); `n/a` with an older kernel module. `doctor` shows both. |
| `fwreal` | `fwreal kernel= kernel_raw= factory= factory_raw= user= user_raw= spoofed=yes\|no\|unknown`. Kernel `pvrFwInfo` reads `current_fw_version`/`factory_fw_version` of SceKblParam via `ksceKernelSysrootGetKblParam` (runtime-resolved, header size checked). HENkaku's spoof hooks `ksceKernelGetSystemSwVersion`, so that call is deliberately not used. Older kernel module: `err kernel module too old`. |
| `storage` | `ux0_card=official\|sd2vita\|internal\|unknown`, then `dev=ux0: total= free= used_pct=` per answering device (ux0 ur0 imc0 uma0 xmc0 grw0). |
| `wifi` | `link rssi_dbm signal_pct quality(0-3) channel band ip gateway` (SceNetCtl). |
| `battery` | `pct charging low time_min temp_c volt_mv cycles health_pct remain_mah full_mah`. |
| `modules` | names of modules loaded in SceShell (kernel plugins are invisible from user land; `plugins list` shows config.txt). |
`doctor` prints PASS/WARN/FAIL + fix hint for: ping/auth, kernel module (kstatus safe bit), plugin vs client version, taiHEN config, `*KERNEL`/`*main` lines, `enabled` / `disable` files, `boot.log` errors, crash dumps, Wi-Fi signal and gateway latency (plugin `netping` to the gateway), storage space. It uses the plugin FTP (turned on and back off if needed). The web UI **Dashboard** tab (first) shows the same plus device card, storage bars, battery, Wi-Fi, modules; `/dash` is POST-only, ops `facts|doctor` (doctor needs confirm), no free-form command.
`perf` `cpu_load` now comes from `pvrThreads` run-time deltas (SceShell + foreground app threads per last core), not idle clocks; it is a lower bound of whole-system load. **Unverified on hardware**: model code, storage devices/card probe, NetCtl RSSI/channel, module list, cpu_load values.

## Lock screen, dev loop, deploy (no touching the Vita)

- **Auto-unlock**: create `ux0:data/pvremote/autounlock.on` (`deploy.sh --autounlock` does it). ~20 s after module_start a thread polls up to 90 s for the lock screen (needs `lockref.bin`; none = idle, fail closed), then runs the unlock sequence once (max 3 attempts, no key spam), then exits. It never runs inside `module_start`. Screen-off is detected (black frame) and woken; a *suspended* Vita has no Wi-Fi/plugin, so it cannot be woken remotely.
- `vita_remote.py wait-ready [--timeout 600]` (waits for port 5555 + auth, then `unlock` if needed), `vita_remote.py run <vpk|ux0:path> [TITLEID] [--secs N] [--no-launch]` (unlock, install with `istatus`, launch, tail `applog` or the klog ring, crash summary for a new `psp2core-*` dump, exit 1). A local `.vpk` is uploaded over the plugin FTP to `ux0:data/pvremote/run.vpk` and sha1-verified first. Code: `client/vr_dev.py`.
- `tools/deploy.sh [--user [f]] [--kernel [f]] [--autounlock] [--dry-run]`: one deploy at a time (lock dir, stale pid reclaimed), backs up the device modules to `backup/*.<timestamp>.bak`, uploads and verifies every file by sha1 (bad upload: restores the backup once, does not reboot), one cold reboot, waits up to 10 min, unlocks, learns the lock reference if missing, prints `info`. On any failure it prints recovery steps and stops (never retries). `tools/deploy-plugin.sh` = `deploy.sh --user`. Test: `tools/deploy_test.sh` (no device).
- Ready-made alternative: **NoLockScreen** (`nolockscreen.suprx`, `*main`; per gamebrew.org it skips the lock screen at boot and resume, v2.0+, listed for fw 3.60/3.67, also bypasses a passcode; not downloaded or tested here). Could be dropped into `ur0:tai/` via `plugins`/FTP instead of our own `unlock`; ours needs no extra binary and fails closed, but is unverified on hardware.

## Web UI

```sh
python3 client/vita_remote.py ui [--port 8080] [--ip 192.168.1.50] [--token-file token.txt]
```

Open http://127.0.0.1:8080. `client/vr_ui.py` (stdlib, one embedded page, dark/light, responsive) runs everything over one plugin connection while the live `stream` stays up. Left: the screen (FPS/scale set in the connect form, Save screenshot = current frame), full pad incl. L2/R2 (rear corners), hold ms; click = `touch`, drag = `swipe`, shift-click queues points for `mtouch`. Tabs, in dev-loop order:

- **Install & run**: VPK path on the Vita -> `install` with `istatus` progress, then optionally launch + follow its log; launch by title ID (keep), kill; app list (`apps`) with Launch / Log / Kill / Uninstall (confirm, polls `uninstall status`).
- **Logs**: `applog <TID>` or the plugin `log` ring, auto-refresh every 2 s.
- **Crashes**: `crashes` list, `crash` summary per dump or newest. The page polls `crashes` every 10 s and shows a red banner (Summarize / Dismiss) when the newest dump changes (last seen kept in localStorage).
- **Perf & net**: live fps + per-core CPU graph (`fps 1` each second), app thread table (`threads`), `perf` tiles (auto-refresh), latency probe (`ping` RTT + press -> first changed frame), `netping` (blank host = this Mac), `speedtest` (starts the speedserver on :5556 itself), clocks set/reset (confirm).
- **Macros & checks**: record the inputs you send from the page and replay them (speed, stop); files in `~/.vita-remote/macros/NAME.txt` (`--data-dir`), same format as CLI `record`/`replay`, re-validated on replay. Screen checks: save the current frame as a named reference, diff now, or wait for a match (threshold, timeout, region) - the stream-side `wait-for-screen`/`imgdiff`.
- **Input**: draggable L/R sticks (`stick`), rear-touch pad (`rtouch`, shift-click for up to 4 points).
- **System**: `info`/`fbinfo`, FTP on/off/status with the `ftp://pv@ip:port/` hint, stay-awake mode/grace, brightness, restart/reboot/standby (confirm), taiHEN plugins (`POST /plugins`: list, Enable/Disable with confirm; protected lines and `--force` CLI-only).

Security: binds 127.0.0.1 only, one user, token server-side (never in URLs or responses), foreign `Host`/`Origin` rejected, POST JSON only, CSP + no framing. `/cmd` takes only lines that fully match a fixed per-command regex whitelist (ASCII, ranges, title IDs, `ux0:` paths without `..`; no `stream`/`shot`/`quit`/raw passthrough); `uninstall`, `clock`, `restart`/`reboot`/`shutdown` also need `"confirm": true`, which the page sends only after a confirm dialog. Covered by `selftest` against the fake server.

Security: anyone on your LAN who has the token can see the screen, press buttons, install software and, while FTP is on, read and write ux0:/ur0:. Delete `enabled` when you are not developing.

## Tests, soak, files (host side; `client/vr_test.py`, `vr_sync.py`, `vr_tf.py`)

Not yet run against a real Vita: exercised by `selftest` (fake server + fake FTP) only. The `unlock` step needs the plugin's `unlock` command.

```sh
vita_remote.py test examples/app_launch.json [--out DIR] [--record] [--no-bundle]   # exit 1 on failure
vita_remote.py golden record|check <dir> [name] [--threshold t] [--region x,y,w,h] [--mask x,y,w,h]
vita_remote.py monitor [--secs N] [--csv out.csv] [--interval 3]
vita_remote.py soak <macro> --hours 2 [--csv out.csv]
vita_remote.py push <local> <ux0:data/x> [--force] | pull <ux0:data/x> <local> | ls|cat <path> | rm <path> --yes
vita_remote.py savedata backup <TID> | restore <TID> [archive] --yes | list [<TID>]  [--dir D]
```

- **test**: `examples/*.json` (`{"steps":[{"do": ...}]}`) or `.py` (`def run(t): t.btn(keys="cross")`). Steps: `unlock`, `launch`, `wait_screen`, `btn`, `touch`, `stick`, `swipe`, `wait`, `assert_screen` (`ref` path or `golden` name in `<script dir>/golden/`, `threshold` = mean abs diff, `region`, `mask` = ignored rects), `assert_fps` (`fps`), `assert_no_crash` (no new dump since start), `assert_log_contains` (`log` or `app:<TID>`), `screenshot`, `macro`. First failure stops the run (rest reported skipped), a failure screenshot and `bug-bundle.zip` (same as `bundle`) are saved. Output: `DIR/report.html`, `report.xml` (JUnit), `shots/`. `--record` writes the goldens instead of comparing.
- **monitor/soak**: CSV columns `t_s batt_pct charging temp_c volt_mv cpu_mhz gpu_mhz bus_mhz xbar_mhz fps cpu_load mem_*`. `mem_*` is SceShell's budget (see `perf`), not system RAM. soak runs the macro (path or `~/.vita-remote/macros/NAME.txt`) in a loop on the same connection while sampling; stops on a new crash dump, battery < 15% and not charging, or Ctrl-C. Summary = first vs last quarter drift; flags memory fall > 5% (possible leak), fps drop > 10%, temperature rise >= 10 C.
- **files** (plugin FTP, switched on/off automatically): reads `ux0:` and `ur0:data|user|tai`; writes/deletes only `ux0:data|user`, `ur0:data`; never `ux0:data/pvremote`, `ux0:user/NN` itself or the savedata dir; no `..`, system partitions refused. push skips same size and remote mtime >= local (the Vita clock/timezone is unknown, so `--force` when in doubt); pull skips same size and mtime and sets the local mtime. `rm` and `restore` need `--yes`. Restore is refused while the app runs, backs up the current save first (`*-pre-restore*`), only adds/overwrites files, and archives are `~/.vita-remote/savedata/<TID>-<ts>.tar.gz`.
- **Web UI "Tests & Saves" tab**: run an `examples/` test (confirm; report link opens `report.html`), monitor chart (own connection, CSV `~/.vita-remote/monitor.csv`, any metric), save-data Back up / Restore (confirm). Same security model: whitelisted ops, no raw passthrough. File browsing moved to the Files tab.
- **Web UI "Files" tab** (`client/vr_fm.py`, POST `/fm` + `/fm/dl`): file manager over the plugin FTP (turned on when needed, closed and turned back off after 60 s idle, when you leave the tab or close the page, and on disconnect). Breadcrumbs, lazy folder tree, bookmarks (ux0:data, ux0:app, app on screen, savedata, ux0:tai, ur0:tai, ur0:data + your own), sort/filter, recursive name search, free space. Upload by button or drag-and-drop (files and folders, 1 MB JSON chunks, progress + cancel, 512 MB per file, written to `NAME.vrpart` and renamed at the end), download (file streamed, folders/selections as a streamed zip, progress + cancel), rename (inline, F2), new folder/file, cut/copy/paste, delete (confirm with item count; Del key). Viewer/editor: text (UTF-8 only, <=256 KB, BOM + CRLF kept, line numbers, light syntax colours, find/replace, undo/redo, Ctrl/Cmd+S, dirty marker, refuses to save if the file changed on the Vita since it was opened, original backed up to `ux0:data/pvremote/.bak/`), images (png/jpg/gif/bmp, magic-checked), hex (first 4 KB), param.sfo table. Drop one `.vpk` to upload + install (existing `install`/`istatus` flow). `ui --fm-download-dir D` enables "Save to Mac dir", `ui --fm-local-dir D` enables "Diff with local" (vr_sync size/mtime rule); local paths come only from these launch args. Sandbox: ux0:, ur0:data, ur0:tai only (never os0 sa0 vs0 pd0 tm0 vd0 ud0); strict ASCII name regex, no `..`, `:`, `\`, trailing dot/space, upper-case device, <=128 chars per name; all checks case-insensitive (FAT). `ux0|ur0:data/pvremote` token/enable/disable files are never read; the plugin's own files there are read-only (subfolders are writable, `.bak` is not). ur0:tai writes need a confirm, show a warning and back up the original (device `.bak` + `~/.vita-remote/backups/fm`). Top-level folders, `ux0:app/<TID>` and similar are never deleted. Device names are rendered with textContent only. Real Vita (fw 3.65/3.73 spoofed): list, preview, hex, sfo, image, download verified read-only; writes are fake-server tested only.

## Recording, A/B perf, profiles, lag check (host side; `client/vr_extra.py`)

Host-tested only (selftest with the fake plugin; GIF decoded by an independent decoder and by ffmpeg, mp4 via ffmpeg); not yet run against a real Vita. Uses only existing plugin commands (`stream`, `fps`, `perf`, `netping`, `nstatus`, `speedtest`, `wifi`, `clock`, `brightness`).

```sh
vita_remote.py record-video [--secs 5] [--out x.gif|x.mp4] [--fps 10] [--scale 2] [--stamp]
vita_remote.py ab-run <label> [--secs 30 | --script s.json] [--dir D]     # one measured run -> D/<label>.json
vita_remote.py ab <A> <B> [--out report.html] [--gap s]                    # A/B: script | seconds | saved label
vita_remote.py profile list | profile apply <battery|balanced|performance|dev-bright|yours> [--yes] [--dry-run]
vita_remote.py lagcheck
```

- **record-video**: GIF is pure python (3-3-2 colour, identical frames merged); `.mp4` needs `ffmpeg` on PATH, otherwise it falls back to `.gif`. `--stamp` burns time and delivered stream fps (not game fps) into the corner. Max 60 s.
- **ab / ab-run**: a second connection samples `fps 1` (frame ms, hitches), `perf` (cpu, temp, battery) and `netping` while the script (or a fixed time) runs on the first. The HTML report has medians, p95 and worst frame times with inline-SVG bars and lines, and a verdict: B REGRESSED / IMPROVED / NO SIGNIFICANT DIFFERENCE (fps +/-5%, frame ms +/-10%, worst frame +/-25%). Frame stats come from the plugin's 1 s windows (median/p95 of per-window averages, worst = max of per-window worst). Use `--gap` to swap the build between runs.
- **profile**: clock + brightness presets through `clock` / `brightness`, clamped (cpu 41-444, gpu 41-222, bus/xbar 55-222 MHz, brightness 5-100). CLI needs `--yes` or a `y` at the prompt. Your own presets: `~/.vita-remote/profiles.json` as `{"name": {"desc": "..", "clock": "reset" | {"cpu": 333}, "brightness": 40}}`. Built-in values are unverified starting points.
- **lagcheck**: netping (loss, rtt, jitter) + speedtest against its own `speedserver` (the Mac firewall may ask once) + `wifi` + `fps` of the foreground app + stream KB/s; prints evidence and a verdict (Wi-Fi / app / both / neither). Heuristic thresholds: loss >= 2%, jitter > 15 ms, rtt > 50 ms, down < 3000 kbps, rssi <= -80 dBm; app < 28 fps, >= 1 hitch/s, worst frame > 100 ms.
- **Web UI**: screen panel **Record** (seconds, gif/mp4, stamp; saved to `~/.vita-remote/recordings`, newest 20 kept, served at `/rec/`); Perf **Lag check**; System **Profiles** (confirm dialog; goes through the normal `/cmd` whitelist); Logs **filter / level / pause / download** and **Command history** (kept in the browser); Macros **editor** (load, edit times and lines, add pad steps, retime, save, replay; only whitelisted input commands are saved).

## Session timeline + Vita input recorder (host side; `client/vr_session.py`)

Host-tested only (FakeVita selftest; report page checked in a browser); never run against a real Vita.

```sh
vita_remote.py session record [--secs N] [--out DIR] [--fps 2] [--scale 4] [--tick 1] [--net-every 5] [--macro F [--speed X]] [--app TID] [--no-stream]
vita_remote.py session report DIR [--out FILE.html] [--max-frames 600]
vita_remote.py inputrec start|stop|status|clear | inputrec dump [--out FILE]
vita_remote.py record-from-vita FILE [--secs N]      # then: vita_remote.py replay FILE
```

- **session record**: uses all 3 plugin connections (close the web UI first): stream (changed frames as PNG), sampler (`fps 1`, `perf`, `log`, `crashes`, `applog`, `netping` every K ticks), macro replay (each sent input logged). Writes `meta.json`, `events.jsonl`, `frames/` (default `~/.vita-remote/sessions/<time>`). A failing source becomes an `error` event, the rest keeps recording.
- **session report**: one HTML file, no network: frame scrubber (slider, play, arrow keys) synced to fps / frame ms / cpu / temp / battery / RTT graphs; markers for logs, inputs, crashes, errors, and hitches (worst frame > max(50 ms, 2.5x median avg)); click a marker, list row or graph to jump; log search; **Export bug-report zip** (meta, events, logs, markers, notes, current frame) built in the browser.
- **record-from-vita**: with `--secs`, starts `inputrec`, waits, stops; then dumps and converts to the `replay` macro format (`btn a+b ms`, `stick l|r x y ms`, `touch x y ms`, `swipe ...`; holds > 5 s split). The plugin's input commands block for their hold, so overlapping inputs (stick + button) replay one after another. Ignored: PS/intercepted bit, L1/R1/L3/R3. If every sample was intercepted the client says so (a game had the focus).


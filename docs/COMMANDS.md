# Command reference

Source of truth: `python3 client/vita_remote.py --help`, docs/REFERENCE.md protocol table, `plugin/user/`. Global options: `--ip` (`$VITA_IP`), `--port` (5555), `--token`/`--token-file` (`$VITA_TOKEN`/`$VITA_TOKEN_FILE`), `--fb 0|1`. Wire protocol: TCP 5555, `auth <token>` first, one line per command, <=3 clients. Marks: **HW** verified on hardware (fw 3.73), **host** host/fake-server tested only.

## Plugin commands (sent to the Vita)

| Command | Does | Status |
|---|---|---|
| `ping` | `pong` | HW |
| `info` | version, fw, battery, free mem, fb titles, kstatus, install, ftp, awake | HW |
| `fbinfo` | both framebuffer slots | HW |
| `shot [out.png] [--fb 0\|1]` | 480x272 screenshot | HW |
| `btn <a+b..> [ms]` | cross circle square triangle up down left right l r start select ps none; ms<=5000; `l2`/`r2` = rear corners (client) | HW (l2/r2 host) |
| `touch <x> <y> [ms]` | front tap, x0-959 y0-543 | HW |
| `mtouch x,y x,y.. [ms]` | <=6 front points, non-blocking | host |
| `rtouch x,y.. [ms]` | rear panel <=4 points, y0-443 | host |
| `swipe x1 y1 x2 y2 [ms]` | front drag, 32-5000 ms | host |
| `stick l\|r x y [ms]` | analog, -127..127 | host (unverified API) |
| `log [n]` | kernel+user log ring | HW |
| `stream [fps] [scale]` / `stream stop` | delta-coded frames (fps 1-30, scale 1/2/4/8) | host |
| `launch <TID> [keep]` / `killapp` | start app (closes current unless `keep`) / kill | HW |
| `install <ux0:..vpk> [popup\|nopopup]` / `istatus` | install, progress | HW |
| `uninstall <TID>` / `uninstall status` | remove ux0 app; refuses NPXS*, running | host |
| `apps` / `applog <TID> [n]` | installed apps, app log tail | host |
| `crashes` / `crash [name]` | list / parse `psp2core-*.psp2dmp` | host |
| `restart` / `reboot` / `shutdown` | cold reset, cold reset, standby | restart HW (reboot alias, shutdown host) |
| `ftp on [port] [unsafe] [idle=min]` / `ftp off` / `ftp status` | built-in FTP, user `pv`, password token, default 2121 | HW (unsafe not) |
| `awake on\|off\|auto\|status\|grace <s>` | stay awake | HW |
| `overlay [status\|on\|off]` | show/hide the on-screen "REMOTE CONTROL ON" banner (optional `plusvita_remote_overlay.skprx`) | Host |
| `brightness [get\|0-100]` | display brightness | host |
| `unlock [status\|learn]` | wake + unlock vs reference thumbnail | host |
| `netping <ip> [n] [port]` / `nstatus` / `nstop` | TCP-connect RTT; client `netping [host] [n] [port]` defaults host to the Mac | host |
| `speedtest <ip> <port> <secs>` | TCP throughput; client `speedtest [secs] [port]` needs `speedserver` | host |
| `perf` | clocks, per-core cpu, SceShell mem budget, battery | host |
| `fps [secs 1-10] [--watch] [--count N]` | frame rate/hitches of on-screen app | host |
| `threads [pid\|app]` | thread table | host |
| `appmods [pid\|app]` | modules of a user process: uid, name, segment base+size (no paths) | host |
| `fwreal` | real kernel fw (boot params) + factory fw vs spoofed user-land | host |
| `clock cpu\|gpu\|bus\|xbar <mhz>` / `clock reset` | set clocks (clamped) | host |
| `sysinfo` `storage` `wifi` `battery` `modules` | device facts, no serial/PSN/MAC/SSID | host |
| `inputrec start\|stop\|status\|dump [from]\|clear` | physical pad + front touch recorder, ~60 Hz, <=20 000 change events, <=10 min; SceShell focus only | host |
| `quit` | `bye` | HW |

## Client-side commands

| Command | Does |
|---|---|
| `selftest` | offline protocol test, no Vita |
| `ui [--port 8080] [--ip IP] [--token-file F] [--watch-dir P] [--symbols-dir D] [--fm-download-dir D] [--fm-local-dir D]` | local web UI (127.0.0.1 only) |
| `live [fps] [scale] [--seconds N] [--dir D] [--every N] [--window]` | stream viewer, `D/latest.png` |
| `latency <btn> [--runs N]` | press to first changed frame |
| `wait-for-screen <ref> [--timeout s] [--threshold t] [--region x,y,w,h]` | exit 1 on timeout |
| `imgdiff a b [--threshold t] [--region ..]` | local; exit 0 same, 1 differs, 2 error |
| `record <file>` / `replay <file> [speed]` | input recording |
| `speedserver [port]` | local helper, default 5556 |
| `doctor` | PASS/WARN/FAIL checks with fix hints |
| `wait-ready [--timeout 600]` | wait for plugin, then unlock |
| `run <vpk\|ux0:path> [TID] [--secs N] [--no-launch]` | unlock, install, launch, tail log, crash summary; exit 1 on crash |
| `watch <dir-or-vpk> [TID] [--secs N] [--no-launch]` | hot-deploy: on each changed `.vpk` (mtime+size debounce, zip check, sha1 differs) run the `run` flow; one status line per deploy, bell on crash, Ctrl-C stops. Web UI: `ui --watch-dir PATH` enables the Watch toggle |
| `find-image <ref.png> [--threshold t] [--region x,y,w,h]` | best template match on screen: `found x= y= w= h= cx= cy= score=` (score = mean RGB diff/255, default threshold 0.06); exit 1 if not found |
| `tap-image <ref.png> [--threshold t] [--region ..] [--timeout s] [--ms hold]` | find, then `touch` its centre (screen x2) |
| `wait-for-image <ref.png> [--timeout s] [--threshold t] [--region ..]` | poll until found (default 30 s), exit 1 on timeout |
| `watch-crashes [--interval s] [--elf f] [--module M]` | summarize new dumps, symbolize with addr2line, record in the crash history |
| `crash [name] --symbols <dir\|elf> [--dump F] [--no-stack]` | plugin summary with `-> func (file:line)` for pc/lr/stack words; ELF picked per module by name, GNU build-id in the dump, then load base+size; needs `arm-vita-eabi-addr2line` or `llvm-symbolizer` on PATH. Fetches the raw dump over the plugin FTP (or `--dump F`, works with no Vita) for a **heuristic** backtrace (pc, lr, frame-pointer chain via r7/r11 guessed at record words 11/15, else stack scan); frames may be stale or missing. `$VITA_SYMBOLS` is the default for `--symbols` |
| `crash-history [--limit N] [--json] [--clear --yes]` | Mac-side db (`<data dir>/crash-history.json`): one row per signature (module+offset of the pc, `NULL<-lr` for a call through NULL), count, first/last seen, title id, last frames; a dump counts once. Filled by `crash --symbols`, `watch-crashes`, `run`, `watch`, `ci`, `bundle` and the UI Crashes tab. No Vita needed |
| `log -f [--app TID] [--grep S] [--regex R] [--level warn\|error] [--save F] [--alert R] [--interval s] [--tail N] [--secs N] [--no-color]` | live follow of the log ring (or `applog`): polls, prints only new lines (timestamp dedupe, else window overlap), colors errors/warnings, `--alert` rings the terminal bell, `--save` appends plain lines to a file |
| `deploy [--user [f]] [--kernel [f]] [--autounlock] [--dry-run]` | pure-python port of `tools/deploy.sh`: lock file, timestamped backups in `<data dir>/backups`, sha1 read-back verify, restore on mismatch (no reboot), one reboot, wait up to 10 min, unlock, `info`, never retries. Exit 0 / 2 failed / 64 / 66 / 69 / 75 |
| `install-fresh <vita-ip> [--port 1337] [--dist DIR] [--dry-run]` | pure-python port of `tools/install-fresh.sh` (VitaShell FTP, idempotent) |
| `init <dir> [--name N] [--tid T] [--force]` | scaffold a VitaSDK project: CMake, `src/main.c` logging to `ux0:data/<TID>.log`, Makefile + justfile (`build run watch test ci log crash`), VS Code tasks/launch, GitHub Actions hardware-in-the-loop example, sample tests |
| `ci [<vpk>] [TID] [--suite D\|F] [--junit F] [--out D] [--bundle-on-fail] [--perf P] [--golden F.png] [--symbols S] [--wait s] [--settle s] [--no-launch]` | unattended pipeline, exit 0/1/2/3/64; see `docs/CI.md` |
| `bundle [out.zip]` | bug-report zip, token scrubbed |
| `plugins list\|enable <n>\|disable <n> [--section S] [--force] [--backup-dir D]` | edit `ur0:tai/config.txt` over FTP, backed up |
| `test <script.json\|.py> [--out DIR] [--record] [--no-bundle]` | scripted test, JUnit+HTML |
| `golden record\|check <dir> [name] [--threshold t] [--region ..] [--mask ..]` | golden frames |
| `monitor [--secs N] [--csv f] [--interval 3]` | metrics CSV |
| `soak <macro> --hours H [--csv f]` | loop a macro, flag drift/leaks |
| `record-video [--secs N] [--out f.gif\|f.mp4] [--fps F] [--scale S] [--stamp]` | stream to GIF (pure python) or mp4 (ffmpeg on PATH) |
| `ab-run <label> [--secs N\|--script f] [--dir D]` | one measured run (fps/frame ms/cpu/temp/battery/netping) saved as JSON |
| `ab <A> <B> [--out report.html] [--gap s]` | A/B: script, seconds or saved label; HTML report + verdict |
| `profile list\|apply <name> [--yes] [--dry-run]` | clock + brightness presets (built-in + `~/.vita-remote/profiles.json`) |
| `lagcheck` | netping + speedtest + wifi + fps + stream KB/s -> Wi-Fi or app verdict |
| `session record [--secs N] [--out DIR] [--fps F] [--scale S] [--macro F] [--app TID]` | concurrent frames + fps/perf/RTT/log/crash/input events -> session folder |
| `session report DIR [--out f.html]` | one self-contained HTML timeline (scrub, graphs, markers, log search, bug-report zip) |
| `inputrec dump [--out f]` / `record-from-vita FILE [--secs N]` | Vita-side input -> raw RLE / `replay` macro |
| `push <local> <ux0:data/x> [--force]` / `pull <remote> <local>` / `ls` / `cat` / `rm <path> --yes` | FTP files |
| `savedata backup <TID>` / `restore <TID> [archive] --yes` / `list [<TID>]` `[--dir D]` | save-data archives |

Python library: `client/vita_api.py` (`VitaRemote`: connect, cmd, btn, tap, swipe, stick, shot, fps, perf, launch, install, applog, crashes, crash, wait_for_screen, find_image, tap_image, wait_for_image, unlock; context manager). Examples: `examples/api_example.py`, `examples/test_vita_example.py`.

Web UI: Crashes tab has a Crash history table and symbolizes summaries (symbols dir only from `ui --symbols-dir DIR` or `$VITA_SYMBOLS`; the backtrace needs a confirm because it turns the plugin FTP on briefly); Logs tab has a **stream** checkbox (server-side dedupe, appends only new lines to the existing filter/level/pause view) and an alert regex (`client/vr_uilive.py`, POST `/live`).

Web UI dev views (`client/vr_uidev.py`, POST `/dev`): Perf tab live frame-time graph + CPU/temp/battery sparklines (fed by the fps/perf replies, no extra polling), thread table with sort/filter and CPU % from run_ms deltas; Install & run app launcher grid; Dashboard storage bars, session notes (.md export) and **Report** (`bundle` zip + notes.txt, confirm: turns FTP on briefly).

Web UI extras (`client/vr_uix.py`): Gamepad card (Input tab), Find on screen card (Macros tab), screen toolbar Inspect / Grid / Loupe, Watch card (Install & run).

Test steps (`.json`): `unlock launch wait_screen find_image tap_image wait_image btn touch stick swipe wait assert_screen assert_fps assert_no_crash assert_log_contains screenshot macro`. Examples in `examples/`.

Web UI Files tab (`client/vr_fm.py`, POST `/fm` JSON ops `list df mkdir rename paste delete read save up_begin up_chunk up_end up_abort find diff save_local status close`, POST `/fm/dl` streamed download): file manager over the plugin FTP; sandbox and limits in the README and the module docstring. Read-only use verified on hardware; uploads/edits/deletes fake-server tested only (`tools/fake_ftpd.py`).

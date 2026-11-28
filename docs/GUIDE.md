# Developer guide

Assumes `export VITA_IP=... VITA_TOKEN_FILE=...` and `V="python3 client/vita_remote.py"`. Install & launch (pip/pipx, launchers): docs/REFERENCE.md (CLI quickstart); packaged app: README.

## 1. Install, run, logs, crash
```sh
$V wait-ready                       # after any reboot
$V run build/app.vpk MYAPP00001 --secs 30   # unlock, upload+install, launch, tail log, crash summary (exit 1 on crash)
$V applog MYAPP00001 200            # app log (ux0:data/<TID>/*.log), else kernel ring
$V watch-crashes --elf build/app.elf        # leave running; symbolized pc/lr per new dump
$V crashes; $V crash                # list / parse newest
```
Web UI equivalent: `ui`, tabs Install & run, Logs, Crashes.

## 2. Unattended tests
`examples/smoke.json` shows the shape. Run `$V test examples/smoke.json --out out/ --record` once (writes goldens), then without `--record` to compare. First failing step stops the run; you get `report.html`, `report.xml` (JUnit), a failure shot and `bug-bundle.zip`. One-off: `$V golden record goldens/ menu`, `$V golden check goldens/ menu --threshold 4 --mask 0,0,480,20` (mask clock/battery). `soak <macro> --hours 2` for leaks (macro = `record` output).

## 3. Perf, latency, Wi-Fi
- `$V fps 3`, `$V fps --watch`: flips/s, worst frame, hitches. Single-buffered apps read 0.
- `$V perf`, `$V threads`: cpu_load is a lower bound; `mem_*` is SceShell's budget, not system RAM.
- `$V latency cross --runs 5`: input to photon over the stream.
- `$V netping` (blank host = this Mac, or gateway IP) for loss/jitter; `$V speedserver &` then `$V speedtest 10`. Vita is 2.4 GHz only; check `wifi` rssi/channel. Poor jitter: move closer, change channel, try Wi-Fi Turbo "Max performance".
- `$V monitor --secs 600 --csv m.csv` for thermals/battery.

## 4. Bug-report bundles
`$V bundle bug.zip`: info, perf, fps, threads, log, applog, crash summary + raw dump, screenshot, `config.txt`, `ux0:data/pvremote/*`. Token overwritten everywhere, `token*` files excluded. Check `manifest.json` for per-item errors before sending.

## Troubleshooting
| Symptom | Fix |
|---|---|
| Connect refused/timeout | Wake Vita (sleep drops Wi-Fi); `nc -zv $VITA_IP 5555`; IP may have changed (DHCP); `enabled` file exists? |
| Lock screen after restart | `$V unlock` (needs `unlock learn` once while locked; unverified on hardware) or press PS. `launch` does not work from the lock screen. |
| Slow boot | Plugin up ~6 min after reboot. `wait-ready` (600 s). Do not re-reboot meanwhile. |
| Plugin down | Over VitaShell FTP read `ux0:data/pvremote/boot.log`, `kernel.log`. Check config lines (`doctor`). |
| Boot crash | Hold **L** while powering on (skips plugins). Restore `ur0:tai/config.txt.bak-*` or remove `plusvita_remote*` lines. |
| Safe mode | Create `ur0:data/pvremote/disable` (both modules do nothing; wins over `enabled`). Delete to resume. |
| VitaShell FTP | Start VitaShell, press SELECT, port **1337**, anonymous, must stay foreground. Fallback when plugin is down; also how to get `token.txt`. |
| Plugin FTP | `$V ftp on` (2121, user `pv`, password token); auto-off after 15 idle min. |
| fw 3.73 vs 3.65 | Device may be real 3.65 (Enso); HENkaku spoofs 3.73 to user land, so `info`/`sysinfo` show 3.73. Real kernel version is `n/a` until a kernel call exists. |
| Deploy stuck | Never run two deploys; `tools/deploy.sh` prints recovery; keep `backup/*.bak`. |

## Security model
Anyone on the LAN with the token controls the console (screen, input, installs, and while FTP is on, ux0:/ur0: files). Default OFF (`enabled` file). Token: 128-bit, `ux0:data/pvremote/token.txt`, never logged or sent. Plugin FTP hides system partitions unless `ftp on unsafe` (can brick; avoid). Web UI binds 127.0.0.1, whitelisted ops, destructive ones need confirm. Delete `enabled` (or create `ur0:data/pvremote/disable`) when not developing. Do not use on untrusted networks.

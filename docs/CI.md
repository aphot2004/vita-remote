# Hardware-in-the-loop CI

`vita_remote.py ci` runs one unattended pipeline against a real Vita and reports with exit codes and JUnit XML. Client only, stdlib Python, runs on Windows, Linux and macOS. Host-tested against the fake plugin; **never run on a Vita yet**.

```sh
python3 client/vita_remote.py ci build/app.vpk ABCD12345 --suite tests --perf tests/perf.json \
    --symbols build --out ci-out --junit ci-out/junit.xml --bundle-on-fail
```

`--ip` / `--token-file` (or `$VITA_IP`, `$VITA_TOKEN`, `$VITA_TOKEN_FILE`) as for every command.

## Stages (in order)

1. Wait up to `--wait` seconds (default 300) for the plugin, then unlock (`wait-ready` logic). Failure = exit 3.
2. Note the crash dumps that exist (baseline).
3. Install the VPK (`<vpk>` is a local file, uploaded over the plugin FTP and sha1-verified, or a `ux0:` path). TITLEID is the optional second argument or comes from the install reply. Failure = exit 3.
4. Launch it (skip with `--no-launch`), wait `--settle` seconds (default 5).
5. `--golden FILE.png` (repeatable): the current screen must match (mean abs diff <= `--golden-threshold`, default 4.0). Make the file with `golden record <dir> [name]`.
6. `--suite DIR|SCRIPT`: every `*.json` test (steps list, see `test` in `COMMANDS.md`) and `*.py` test in the directory, sorted. Other JSON files (like `perf.json`) are skipped. Each script gets `--out/<name>/report.html`; their JUnit suites are merged into one file.
7. `--perf perf.json`: samples `fps <secs>` and `perf` and checks the thresholds.
8. Crash detection: any new `psp2core-*.psp2dmp` fails the run, is summarized (symbolized with `--symbols`, heuristic backtrace if the dump can be fetched over FTP) and recorded in the crash history.
9. With `--bundle-on-fail` and any failure: `bug-bundle.zip` in `--out` (token scrubbed).

## perf.json

All keys optional:

| Key | Meaning |
|---|---|
| `secs` | sampling window, 1-10, default 5 |
| `min_fps` | average fps of the app on screen must be >= |
| `max_frame_ms` | worst frame in the window must be <= |
| `max_avg_frame_ms` | average frame time must be <= |
| `max_hitches` | hitches (frame > 1.5x average) must be <= |
| `max_cpu` | busiest core, % busy over the window, must be <= |

An unknown key is a usage error (exit 64). A single-buffered app reads 0 fps: the failure message says so.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | all checks passed |
| 1 | a test script, golden check or perf threshold failed |
| 2 | a new crash dump appeared (wins over 1) |
| 3 | infrastructure: plugin unreachable, unlock, install or launch failed |
| 64 | usage error (bad option, missing file, bad perf.json) |

## Output

`--out` (default `vita-ci-<time>/`): `junit.xml` (or `--junit PATH`), `summary.json` (exit code, per-check status), one folder per script (`report.html`, `report.xml`, `shots/`), `bug-bundle.zip` on failure with `--bundle-on-fail`. The JUnit file has a `ci` suite (stages, golden, perf, crash) and one `suite:<script>` per script.

## Self-hosted runner

`vita_remote.py init <dir>` writes `.github/workflows/hil.yml`. Setup: one machine on the Vita's LAN with VitaSDK and Python 3, the runner labelled `self-hosted, vita`, a variable `VITA_IP`, a secret `VITA_TOKEN` (contents of `ux0:data/pvremote/token.txt`) and a variable `VITA_REMOTE_PY` (path of `vita_remote.py`). One device means one job at a time: the workflow uses a `concurrency` group. The token is read from the environment and never printed.

Keep the Vita awake and the plugin enabled; `touch ux0:data/pvremote/autounlock.on` (`deploy --autounlock`) lets `unlock` run without learning a reference first.

## Related

- `crash --symbols DIR`, `crash-history`: `docs/COMMANDS.md`.
- `deploy`: updates the plugin itself, not part of `ci` (CI never changes the plugin).

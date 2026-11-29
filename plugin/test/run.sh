#!/bin/sh
# Host tests: VPK path (extractor, path checks, param.sfo,
# SHA-1, head.bin) and the FTP server. Needs cc, zlib, python3. Usage: plugin/test/run.sh
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(mktemp -d)
trap 'rm -rf "$ROOT"' EXIT
TPL="$HERE/../../dist/head.bin"
[ -f "$TPL" ] || { echo "missing $TPL (VitaShell resources/head.bin)"; exit 1; }
python3 "$HERE/make_fixtures.py" "$ROOT" "$TPL"
cc -std=gnu99 -Wall -Wno-unused-function -I"$HERE/shim" -DAWAKE_CAP_US=2000000ull -o "$ROOT/host_test" "$HERE/host_test.c" -lz -lpthread
"$ROOT/host_test" "$ROOT"
python3 "$HERE/make_fixtures.py" --check "$ROOT" "$TPL"

# launch sequencing against a simulated Vita (reproduces the 3.73 close/launch race).
cc -std=gnu99 -Wall -Wno-unused-function -I"$HERE/shim" -o "$ROOT/launch_test" "$HERE/launch_test.c" -lpthread
"$ROOT/launch_test"

# FTP server: real ftp.c/ftppath.c on BSD sockets, unit tests + ftplib end-to-end.
# Short timeouts in the test build: login 2 s, data accept 2 s, stall 2 s, idle 6 s, preempt 1 s.
cc -std=gnu99 -Wall -Wno-unused-function -I"$HERE/shim" -DFTP_PREAUTH_US=2000000ull -DFTP_ACCEPT_US=2000000ull \
   -DFTP_STALL_US=2000000ull -DFTP_IDLE_US=6000000ull -DFTP_PREEMPT_US=1000000ull -o "$ROOT/ftp_test" "$HERE/ftp_test.c" -lpthread
"$ROOT/ftp_test"                       # unit tests of the parser / sandbox
mkdir -p "$ROOT/ftp" "$ROOT/ftpfm"
python3 "$HERE/ftp_e2e.py" "$ROOT/ftp_test" "$ROOT/ftp"
# fw 3.65 hang regression: web file manager sequence, stalls, disconnects, parallel clients, off mid-transfer,
# with socket timeouts that never fire (FTP_SHIM_NO_TIMEO, the hardware model) + the real client/vr_fm.py FM.
FTP_SHIM_NO_TIMEO=1 python3 "$HERE/ftp_e2e_fm.py" "$ROOT/ftp_test" "$ROOT/ftpfm"

# perf/netping pure logic (IP parse, RTT stats, clock clamp).
cc -std=gnu99 -Wall -o "$ROOT/perf_test" "$HERE/perf_test.c"
"$ROOT/perf_test"

# fps window stats, cpu %, threads arg/name helpers.
cc -std=gnu99 -Wall -o "$ROOT/metrics_test" "$HERE/metrics_test.c"
"$ROOT/metrics_test"

# inputrec change-only store + paged dump.
cc -std=gnu99 -Wall -o "$ROOT/inputrec_test" "$HERE/inputrec_test.c"
"$ROOT/inputrec_test"

# sysinfo pure helpers (model, fw word, band, quality, name cleaning).
cc -std=gnu99 -Wall -o "$ROOT/sysinfo_test" "$HERE/sysinfo_test.c"
"$ROOT/sysinfo_test"

# install popup: status-line parser, label, UTF-16.
cc -std=gnu99 -Wall -o "$ROOT/popup_test" "$HERE/popup_test.c"
"$ROOT/popup_test"

# stream delta encoder: golden vector + randomized round-trip.
cc -std=gnu99 -Wall -o "$ROOT/stream_test" "$HERE/stream_test.c"
"$ROOT/stream_test"

# crash parser + apps/applog/uninstall guards + sys arg checks (real crash.c/apps.c/sys.c).
mkdir -p "$ROOT/cr"
python3 "$HERE/make_dump.py" "$ROOT/cr"
cc -std=gnu99 -Wall -Wno-unused-function -I"$HERE/shim" -o "$ROOT/crash_test" "$HERE/crash_test.c" -lz -lpthread
"$ROOT/crash_test" "$ROOT/cr"

# Settings-page channel: pvstatus.h parsers + real status.c (status.txt, cmd.txt whitelist).
mkdir -p "$ROOT/st"
cc -std=gnu99 -Wall -Wno-unused-function -I"$HERE/shim" -o "$ROOT/status_test" "$HERE/status_test.c" -lpthread
"$ROOT/status_test" "$ROOT/st"

# plugin on/off switch: boot decision, debounced live off, ur0 mirror, shutdown order (real onoff.c).
mkdir -p "$ROOT/oo"
cc -std=gnu99 -Wall -Wno-unused-function -I"$HERE/shim" -o "$ROOT/onoff_test" "$HERE/onoff_test.c" -lpthread
"$ROOT/onoff_test" "$ROOT/oo"

# TCP server: real server.c/stream.c, 3 concurrent clients, single stream owner, session counts.
mkdir -p "$ROOT/srv"
cc -std=gnu99 -Wall -Wno-unused-function -I"$HERE/shim" -o "$ROOT/server_test" "$HERE/server_test.c" -lpthread
# FTP_SHIM_NO_TIMEO: socket timeouts never fire (fw 3.65 model); the server must poll.
FTP_SHIM_NO_TIMEO=1 python3 "$HERE/server_e2e.py" "$ROOT/server_test" "$ROOT/srv" 2>"$ROOT/srv.err" || { tail -20 "$ROOT/srv.err"; exit 1; }

# plugin manager: ur0:tai/config.txt parse/toggle logic (client/vr_tools.py).
python3 "$HERE/../../client/vr_tools.py" selftest

# lock-screen unlock: classify + retry/verify logic (real unlock.c, simulated screen).
cc -std=gnu99 -Wall -Wno-unused-function -I"$HERE/shim" -o "$ROOT/unlock_test" "$HERE/unlock_test.c" -lpthread
"$ROOT/unlock_test"

# deploy.sh arg parsing / dry-run / lock exclusion (no device).
"$HERE/../../tools/deploy_test.sh"
python3 "$HERE/../../client/vr_dev.py" selftest

# overlay banner renderer (overlay/ovl_draw.h): format gate, clipping, layout; refreshes the preview PNG.
cc -std=gnu99 -Wall -Wextra -o "$ROOT/overlay_test" "$HERE/overlay_test.c"
"$ROOT/overlay_test" "$ROOT/overlay.ppm"
python3 "$HERE/ppm2png.py" "$ROOT/overlay.ppm" "$HERE/../../dist/overlay-preview.png"

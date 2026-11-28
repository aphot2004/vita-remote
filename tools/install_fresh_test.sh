#!/bin/bash
# Host test for install-fresh.sh against tools/fake_ftpd.py (no device). Run twice => idempotent.
set -eu
D="$(cd "$(dirname "$0")" && pwd)"; T=$(mktemp -d); trap 'kill $P 2>/dev/null; rm -rf "$T"' EXIT
export HOME="$T"; unset VITA_REMOTE_HOME APPDATA
printf '*KERNEL\nur0:tai/henkaku.skprx\n*main\nur0:tai/henkaku.suprx\n' > "$T/cfg"
python3 "$D/fake_ftpd.py" "ur0:tai/config.txt=$T/cfg" > "$T/port" & P=$!
for _ in 1 2 3 4 5 6 7 8 9 10; do [ -s "$T/port" ] && break; sleep 0.3; done; PORT=$(cat "$T/port")
get() { python3 - "$PORT" "$1" <<'PY'
import ftplib,io,sys; f=ftplib.FTP(); f.connect("127.0.0.1",int(sys.argv[1])); f.login(); b=io.BytesIO()
try: f.retrbinary("RETR "+sys.argv[2],b.write); sys.stdout.buffer.write(b.getvalue())
except ftplib.error_perm: sys.exit(3)
PY
}
"$D/install-fresh.sh" 127.0.0.1 --port "$PORT" --dry-run | grep -q "dry-run"
! get ux0:data/pvremote/enabled >/dev/null                       # dry-run wrote nothing
"$D/install-fresh.sh" 127.0.0.1 --port "$PORT" >/dev/null
get ux0:data/pvremote/enabled >/dev/null
get ur0:tai/plusvita_remote.suprx | wc -c | grep -qv '^ *0$'
get ur0:tai/config.txt > "$T/c1"; grep -q henkaku.skprx "$T/c1"; grep -q plusvita_remote_kernel "$T/c1"
"$D/install-fresh.sh" 127.0.0.1 --port "$PORT" | grep -q "unchanged"
get ur0:tai/config.txt | cmp - "$T/c1"                           # idempotent
[ "$(grep -c plusvita_remote "$T/c1")" = 2 ]
ls "$T"/.vita-remote/backups/config.txt.* >/dev/null            # local backup
! "$D/install-fresh.sh" 127.0.0.1 --port 1 >/dev/null 2>&1       # unreachable refused
echo "install_fresh_test OK"

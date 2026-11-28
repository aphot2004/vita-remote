#!/bin/bash
# LEGACY (bash+curl): the OS-agnostic port with the same safety is `python3 client/vita_remote.py deploy` (client/vr_deploy.py).
# Safe deploy of the plugin modules to a running Vita. One run at a time, backups first, every upload
# hash-verified, one reboot, wait <=10 min for the plugin, unlock, print info. NEVER retries a failed
# step: it prints the recovery steps and stops.
# usage: VITA_IP=... VITA_TOKEN_FILE=... tools/deploy.sh [--user [file]] [--kernel [file]] [--autounlock] [--dry-run]
#   default (no flags) = --user with dist/plusvita_remote.suprx. --kernel = dist/plusvita_remote_kernel.skprx.
#   --autounlock creates ux0:data/pvremote/autounlock.on. --dry-run = parse, lock, hash, print plan; no network.
set -uo pipefail
DRY=0; DO_USER=0; DO_KERNEL=0; AUTO=0; UFILE=""; KFILE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --user) DO_USER=1; if [ $# -gt 1 ] && [ "${2#--}" = "$2" ]; then UFILE="$2"; shift; fi ;;
    --kernel) DO_KERNEL=1; if [ $# -gt 1 ] && [ "${2#--}" = "$2" ]; then KFILE="$2"; shift; fi ;;
    --autounlock) AUTO=1 ;;
    --dry-run) DRY=1 ;;
    *) echo "unknown arg $1"; exit 64 ;;
  esac; shift
done
[ $DO_USER = 0 ] && [ $DO_KERNEL = 0 ] && DO_USER=1
[ $DRY = 1 ] && export VITA_IP="${VITA_IP:-dry-run}" VITA_TOKEN_FILE="${VITA_TOKEN_FILE:-/dev/null}"
source "$(dirname "$0")/common.sh"
DIST="$HERE/../dist"; BK="$HERE/../backup"; mkdir -p "$BK"
UFILE="${UFILE:-$DIST/plusvita_remote.suprx}"; KFILE="${KFILE:-$DIST/plusvita_remote_kernel.skprx}"
U_DEV="ur0:/tai/plusvita_remote.suprx"; K_DEV="ur0:/tai/plusvita_remote_kernel.skprx"
TS="$(date +%Y%m%d-%H%M%S)"
sha() { shasum "$1" | cut -c1-40; }

# --- one deploy at a time (mkdir is atomic; stale lock = dead pid) ---
LOCK="${DEPLOY_LOCK:-${TMPDIR:-/tmp}/vita-deploy.lock}"
if ! mkdir "$LOCK" 2>/dev/null; then
  if kill -0 "$(cat "$LOCK/pid" 2>/dev/null)" 2>/dev/null; then echo "ABORT: another deploy is running (pid $(cat "$LOCK/pid")). Not starting."; exit 75; fi
  rm -rf "$LOCK"; mkdir "$LOCK" || exit 75
fi
echo $$ > "$LOCK/pid"
FTP_ON=0
cleanup() { [ $FTP_ON = 1 ] && V ftp off >/dev/null 2>&1; rm -rf "$LOCK"; }
trap cleanup EXIT

RECOVERY="RECOVERY (do not retry blindly):
  1. Wake the Vita (power button), press PS on the lock screen, wait up to 10 more minutes (boot can take ~6 min).
  2. Still no ping on $VITA_IP:5555: hold L while powering on (plugins skipped), then over VitaShell FTP (SELECT, port 1337)
     restore the backups from $BK (*.$TS.bak) to ur0:tai/ and reboot. Config: ur0:tai/config.txt (backups backup/config.txt.pre-*).
  3. Safe mode without removing files: create ur0:data/pvremote/disable."
fail() { echo "FAILED: $1"; echo "$RECOVERY"; exit 2; }

[ $DO_USER = 1 ] && { [ -s "$UFILE" ] || { echo "missing/empty $UFILE"; exit 66; }; }
[ $DO_KERNEL = 1 ] && { [ -s "$KFILE" ] || { echo "missing/empty $KFILE"; exit 66; }; }
[ $DO_USER = 1 ] && echo "user:   $(sha "$UFILE") $UFILE"
[ $DO_KERNEL = 1 ] && echo "kernel: $(sha "$KFILE") $KFILE  (kernel update: full reboot, recovery = hold L)"
[ $DRY = 1 ] && { echo "dry-run: would back up to $BK/*.$TS.bak, upload+verify, restart, wait 600 s, unlock, info"; exit 0; }

V ping >/dev/null 2>&1 || { echo "plugin not reachable at $VITA_IP:5555 - nothing changed"; exit 69; }
V ftp on | grep -q '^ok' || fail "ftp on"; FTP_ON=1

# --- 1. back up what is on the device (must be non-empty, kept in backup/) ---
backup() {  # <device path> <local name>
  local out="$BK/$2.$TS.bak"
  FTP "$FTPB/$1" -o "$out"; [ -s "$out" ] || fail "backup of $1 failed (empty); nothing was changed"
  echo "backup: $(sha "$out") -> $out"
}
[ $DO_USER = 1 ] && backup "$U_DEV" plusvita_remote.suprx
[ $DO_KERNEL = 1 ] && backup "$K_DEV" plusvita_remote_kernel.skprx

# --- 2. upload + verify by hash (a bad upload is restored from the backup once, then we stop) ---
put() {  # <local> <device path> <backup>
  local chk="$BK/.verify.$$"
  FTP -T "$1" "$FTPB/$2"; FTP "$FTPB/$2" -o "$chk"
  if [ "$(sha "$chk" 2>/dev/null)" = "$(sha "$1")" ]; then rm -f "$chk"; echo "uploaded+verified: $2"; return 0; fi
  rm -f "$chk"; echo "HASH MISMATCH on $2 - restoring backup"
  FTP -T "$3" "$FTPB/$2"; FTP "$FTPB/$2" -o "$chk"
  [ "$(sha "$chk" 2>/dev/null)" = "$(sha "$3")" ] && echo "backup restored and verified" || echo "BACKUP RESTORE ALSO FAILED"
  rm -f "$chk"; fail "upload of $2 not verified; NOT rebooting"
}
[ $DO_USER = 1 ] && put "$UFILE" "$U_DEV" "$BK/plusvita_remote.suprx.$TS.bak"
[ $DO_KERNEL = 1 ] && put "$KFILE" "$K_DEV" "$BK/plusvita_remote_kernel.skprx.$TS.bak"
if [ $AUTO = 1 ]; then
  echo "x" > "$BK/.auto.$$"; FTP -T "$BK/.auto.$$" "$FTPB/ux0:/data/pvremote/autounlock.on" && echo "autounlock.on created"; rm -f "$BK/.auto.$$"
fi
V ftp off >/dev/null; FTP_ON=0

# --- 3. one cold reboot, wait for the port to drop, then up to 10 min for the plugin ---
V restart >/dev/null || fail "restart command"
echo "rebooting; waiting for plugin (up to 10 min; boot can take ~6 min)..."
for _ in $(seq 1 30); do nc -z -w 2 "$VITA_IP" 5555 2>/dev/null || break; sleep 2; done
V wait-ready --timeout 600 || fail "plugin did not come up / unlock failed within 10 min"
if V unlock status | grep -q 'ref=none'; then   # first boot on this build: this IS the lock screen
  echo "no lock-screen reference yet: learning it now"
  V unlock learn || { V btn ps 150 >/dev/null; sleep 4; V unlock learn; }
fi
V info
echo "deploy OK ($TS). backups in $BK"

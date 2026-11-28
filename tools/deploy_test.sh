#!/bin/bash
# Host test of tools/deploy.sh without a device: args, dry-run plan, lock exclusion, stale lock.
set -eu
D="$(cd "$(dirname "$0")" && pwd)"; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export DEPLOY_LOCK="$T/lock" VITA_IP=dry
printf x > "$T/u.suprx"; printf y > "$T/k.skprx"
out=$("$D/deploy.sh" --dry-run --user "$T/u.suprx" --kernel "$T/k.skprx"); echo "$out" | grep -q "^user:" && echo "$out" | grep -q "^kernel:" && echo "$out" | grep -q "dry-run"
"$D/deploy.sh" --dry-run | grep -q "^user:"                    # default = user

"$D/deploy.sh" --bogus >/dev/null 2>&1 && { echo "bad arg accepted"; exit 1; }
[ ! -e "$DEPLOY_LOCK" ]                                         # lock released after a run
mkdir "$DEPLOY_LOCK"; sleep 30 & echo $! > "$DEPLOY_LOCK/pid"; LPID=$!
r=0; "$D/deploy.sh" --dry-run >"$T/o" 2>&1 || r=$?
kill $LPID; [ "$r" = 75 ] && grep -q "another deploy is running" "$T/o"      # live lock refuses
[ -d "$DEPLOY_LOCK" ]                                            # and leaves the other run's lock alone
echo 999999 > "$DEPLOY_LOCK/pid"
"$D/deploy.sh" --dry-run >/dev/null                              # stale pid: reclaimed
! grep -Eq -- '-u +"?pv:' "$D"/*.sh                              # token never on a curl command line (ps leak)
# the stdin-config login really authenticates (curl against a local FTP-less port must at least parse it)
( set +e; . "$D/common.sh" 2>/dev/null; TOK=abc; r=0; FTP "ftp://127.0.0.1:9/x" 2>"$T/e" || r=$?; ! grep -qi "option -K\|config" "$T/e" ) || { echo "curl -K parse failed"; exit 1; }
echo "deploy_test OK"

# Shared helpers. Source me. Env: VITA_IP (required), VITA_TOKEN_FILE (default ./token.txt)
: "${VITA_IP:?set VITA_IP}"; : "${VITA_TOKEN_FILE:=$PWD/token.txt}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
V() { python3 "$HERE/../client/vita_remote.py" --ip "$VITA_IP" --token-file "$VITA_TOKEN_FILE" "$@"; }
TOK="$(tr -d '\n' < "$VITA_TOKEN_FILE")"
# curl against the plugin's built-in FTP (run `V ftp on` first, `V ftp off` after)
# the login goes through curl's config on stdin: a -u argument would show the token in `ps` to other local users
FTP() { printf 'user = "pv:%s"\n' "$TOK" | curl -s --max-time "${FTP_TIMEOUT:-120}" --disable-epsv -K - "$@"; }
FTPB="ftp://$VITA_IP:2121"
wait_plugin() { for _ in $(seq 1 60); do nc -z -w 3 "$VITA_IP" 5555 2>/dev/null && return 0; sleep 5; done; return 1; }

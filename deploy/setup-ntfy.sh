#!/usr/bin/env bash
# One-time: lets Voice Bridge send messages to the phone through an ntfy server running on this machine.
# Creates ntfy user "voicebridge" (write-only on the phone topic, and read-only on the alerts topic if
# NTFY_ALERTS_TOPIC is set) and saves
# one access token in /etc/voice-bridge.env. The token is never shown. Safe to re-run.
#   sudo bash /opt/voice-bridge/deploy/setup-ntfy.sh            does nothing if a token is already set
#   sudo bash /opt/voice-bridge/deploy/setup-ntfy.sh --rotate   replaces the user, which cancels its old token
set -euo pipefail

ENVF=${VOICE_BRIDGE_ENV:-/etc/voice-bridge.env}
NTFY_USER=voicebridge

rotate=0
case "${1:-}" in
    "") ;;
    --rotate) rotate=1 ;;
    *) echo "usage: setup-ntfy.sh [--rotate]"; exit 1 ;;
esac

[[ $EUID -eq 0 ]] || { echo "run with sudo"; exit 1; }
[[ -f $ENVF ]] || { echo "$ENVF is missing; run setup.sh first"; exit 1; }
command -v ntfy >/dev/null || { echo "the ntfy command is not on this machine's PATH"; exit 1; }

if grep -qE "^NTFY_TOKEN=[\"']?[^\"'[:space:]]" "$ENVF" && [[ $rotate -eq 0 ]]; then
    echo "NTFY_TOKEN is already set in $ENVF; nothing changed (use --rotate to replace it)"
    exit 0
fi

setting() {     # name, default
    local value
    value=$(sed -n "s/^$1=//p" "$ENVF" | tail -n 1 | tr -d "\"'[:space:]")
    echo "${value:-$2}"
}
topic=$(setting NTFY_TOPIC voice-bridge)
alerts=$(setting NTFY_ALERTS_TOPIC "")      # blank = the briefing reads no alerts
for t in "$topic" $alerts; do      # no wildcards: they would widen the access
    [[ $t =~ ^[-_A-Za-z0-9]{1,64}$ ]] || { echo "not a valid topic name: $t"; exit 1; }
done
[[ $topic != "$alerts" ]] || { echo "NTFY_TOPIC and NTFY_ALERTS_TOPIC must be different"; exit 1; }

users=$(ntfy user list 2>&1) || { echo "ntfy user list failed:"; echo "$users"; exit 1; }
if grep -q "^user $NTFY_USER (" <<<"$users"; then
    if [[ $rotate -eq 0 ]]; then
        echo "ntfy user $NTFY_USER exists but $ENVF has no token; run again with --rotate to replace that user"
        exit 1
    fi
    ntfy user remove "$NTFY_USER"     # also cancels its tokens, without putting one on a command line
fi

password=$(python3 -I -c 'import secrets; print(secrets.token_urlsafe(32))')
NTFY_PASSWORD=$password ntfy user add --role=user "$NTFY_USER"
unset password
ntfy access "$NTFY_USER" "$topic" write-only >/dev/null
if [[ -n $alerts ]]; then
    ntfy access "$NTFY_USER" "$alerts" read-only >/dev/null
fi
echo "access: write-only on $topic${alerts:+, read-only on $alerts}, nothing else"

made=$(ntfy token add --label=voice-bridge "$NTFY_USER" 2>&1) || { echo "ntfy could not create a token"; exit 1; }
[[ $made =~ tk_[A-Za-z0-9]+ ]] || { echo "ntfy did not return a token"; exit 1; }

# printf is a shell builtin, so the token goes through a pipe and never appears in a process list
printf '%s' "${BASH_REMATCH[0]}" | python3 -I -c '
import os, sys, tempfile
path = os.path.realpath(sys.argv[1])
line = b"NTFY_TOKEN=" + sys.stdin.buffer.read() + b"\n"
with open(path, "rb") as f:
    old, info = f.read().splitlines(keepends=True), os.fstat(f.fileno())
new, placed = [], False
for row in old:
    if not row.startswith(b"NTFY_TOKEN="):
        new.append(row)
    elif not placed:
        new.append(line)
        placed = True
if not placed:
    if new and not new[-1].endswith(b"\n"):
        new[-1] += b"\n"
    new.append(line)
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".voice-bridge.env.")
try:
    with os.fdopen(fd, "wb") as f:
        f.writelines(new)
        f.flush()
        os.fsync(f.fileno())
    os.chown(tmp, info.st_uid, info.st_gid)
    os.chmod(tmp, info.st_mode & 0o7777)
    os.replace(tmp, path)
except BaseException:
    os.unlink(tmp)
    raise
' "$ENVF"
unset made BASH_REMATCH 2>/dev/null || true

echo "saved NTFY_TOKEN in $ENVF (not shown)"
echo
echo "Next: sudo systemctl restart voice-bridge, then subscribe to \"$topic\" in the ntfy app on the phone"

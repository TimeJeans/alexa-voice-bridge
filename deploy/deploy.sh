#!/usr/bin/env bash
# Pull origin/main, install dependencies, install the unit, restart the service.
#   sudo /opt/voice-bridge/deploy/deploy.sh [--dry-run]
set -euo pipefail

APP=/opt/voice-bridge
UNIT=voice-bridge.service
ENVF=/etc/voice-bridge.env

main() {
    local dry=0
    [[ ${1:-} == --dry-run ]] && dry=1
    [[ $EUID -eq 0 ]] || { echo "run with sudo"; exit 1; }
    run() { if ((dry)); then echo "would run: $*"; else "$@"; fi; }

    local owner
    owner=$(stat -c %U "$APP")
    run sudo -H -u "$owner" git -C "$APP" pull --ff-only origin main
    echo "at commit $(sudo -H -u "$owner" git -C "$APP" rev-parse --short HEAD)"

    [[ -x $APP/.venv/bin/python ]] || run python3 -m venv "$APP/.venv"
    run "$APP/.venv/bin/pip" install --quiet --upgrade -r "$APP/requirements.txt"

    if ! cmp -s "$APP/deploy/$UNIT" "/etc/systemd/system/$UNIT"; then
        run install -m 644 "$APP/deploy/$UNIT" "/etc/systemd/system/$UNIT"
        run systemctl daemon-reload
    fi

    if ! grep -q '^ANTHROPIC_API_KEY\(_ENV\)\?=.\+' "$ENVF" || ! grep -q '^ALEXA_SKILL_ID=.\+' "$ENVF"; then
        echo "ANTHROPIC_API_KEY or ALEXA_SKILL_ID is still empty in $ENVF; not starting the service."
        exit 0
    fi

    run systemctl enable "$UNIT"
    run systemctl restart "$UNIT"
    ((dry)) && exit 0
    systemctl --no-pager --lines=5 status "$UNIT" || true
    python3 - <<'EOF'
import time, urllib.request
port = "8094"
for line in open("/etc/voice-bridge.env"):
    if line.startswith("AGENT_PORT="):
        port = line.split("=", 1)[1].strip() or port
for attempt in range(20):      # it needs a few seconds to start listening
    try:
        print("healthz:", urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5).read().decode())
        break
    except OSError as e:
        error = e
        time.sleep(1)
else:
    print("healthz FAILED:", error)
    raise SystemExit(1)
EOF
}

# everything is inside main so a pull that changes this file cannot alter a run in progress
main "$@"; exit

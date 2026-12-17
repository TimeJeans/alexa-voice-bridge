#!/usr/bin/env bash
# One-time server preparation. Safe to re-run. Installs nothing with apt and starts nothing.
#   sudo /opt/voice-bridge/deploy/setup.sh
set -euo pipefail

APP=/opt/voice-bridge
ENVF=/etc/voice-bridge.env

[[ $EUID -eq 0 ]] || { echo "run with sudo"; exit 1; }
[[ -f $APP/requirements.txt ]] || { echo "$APP is not the voice-bridge clone"; exit 1; }

if ! python3 -c 'import venv, ensurepip' 2>/dev/null; then
    echo "python3-venv is missing. Install it, then re-run:  sudo apt install python3-venv"
    exit 1
fi

if ! systemctl is-active --quiet voice-bridge.service; then
    for port in 8093 8094; do
        if ss -ltnH "sport = :$port" | grep -q .; then
            echo "port $port is already in use; change PUBLIC_PORT/AGENT_PORT in $ENVF and in tailscale-publish.sh"
            exit 1
        fi
    done
fi

if id voicebridge &>/dev/null; then
    echo "user voicebridge exists"
else
    useradd --system --no-create-home --shell /usr/sbin/nologin voicebridge
    echo "created system user voicebridge"
fi

if [[ -e $ENVF ]]; then
    echo "kept existing $ENVF"
else
    install -m 640 -o root -g voicebridge "$APP/deploy/voice-bridge.env.example" "$ENVF"
    token=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
    sed -i "s|^AGENT_TOKEN=.*|AGENT_TOKEN=$token|" "$ENVF"
    echo "created $ENVF with a fresh AGENT_TOKEN"
fi

echo
echo "Next: fill in $ENVF. Open setup/index.html in a browser for ready-made commands, or run"
echo "  sudo bash $APP/deploy/configure.sh --ask ANTHROPIC_API_KEY   and set ALEXA_SKILL_ID the same way or with sudoedit,"
echo "then sudo bash $APP/deploy/deploy.sh"

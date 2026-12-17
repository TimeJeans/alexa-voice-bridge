#!/usr/bin/env bash
# Publish Voice Bridge through Tailscale. Each step is separate and deliberate.
#
#   sudo deploy/tailscale-publish.sh status   show the current serve/funnel config
#   sudo deploy/tailscale-publish.sh agent    tailnet-only: agent hub + healthz on https port 8449
#   sudo deploy/tailscale-publish.sh alexa    PUBLIC: Alexa endpoint at /voice-bridge on port 443 (Funnel)
#   sudo deploy/tailscale-publish.sh undo     remove both mappings (only if they point at Voice Bridge)
#
# "alexa" adds one path next to whatever is already on 443 (ntfy). It snapshots the config first,
# refuses if it would expose anything that is not already public, and checks afterwards that every
# existing handler is unchanged.
set -euo pipefail

PUBLIC_PORT=8093
AGENT_PORT=8094
AGENT_HTTPS=8449
MOUNT=/voice-bridge

[[ $EUID -eq 0 ]] || { echo "run with sudo"; exit 1; }

snapshot() { tailscale serve status --json; }

# check.py <mode> <before.json> [after.json]
check() {
    python3 - "$@" <<'EOF'
import json, sys
mode, before = sys.argv[1], json.load(open(sys.argv[2])) or {}
web = before.get("Web") or {}
funnel = before.get("AllowFunnel") or {}

def handlers(cfg, port):
    return {(hp, path): h for hp, site in (cfg.get("Web") or {}).items() if hp.endswith(f":{port}")
            for path, h in ((site or {}).get("Handlers") or {}).items()}

if mode == "pre-agent":
    port, target = sys.argv[3], sys.argv[4]
    existing = handlers(before, port)
    if existing and any(h.get("Proxy") != target for h in existing.values()):
        sys.exit(f"port {port} is already serving something else: {existing}")
    if any(v for hp, v in funnel.items() if hp.endswith(f":{port}")):
        sys.exit(f"port {port} has Funnel on; the agent hub must stay tailnet-only")
elif mode == "pre-alexa":
    mount = sys.argv[3]
    on443 = handlers(before, 443)
    if any(path == mount for _, path in on443):
        sys.exit(f"{mount} is already mounted on 443 (run 'undo' first if you want to redo it)")
    public = any(v for hp, v in funnel.items() if hp.endswith(":443"))
    if on443 and not public:
        sys.exit("port 443 has tailnet-only handlers and Funnel is off. Turning Funnel on would make "
                 "them public, so this script will not do it: " + ", ".join(p for _, p in on443))
elif mode == "ours":
    port, path, target = sys.argv[3:6]
    sys.exit(0 if any(p == path and h.get("Proxy") == target for (_, p), h in handlers(before, port).items()) else 1)
elif mode == "post":
    after = json.load(open(sys.argv[3])) or {}
    changed = [f"{hp}{path}" for hp, site in web.items()
               for path, h in ((site or {}).get("Handlers") or {}).items()
               if ((after.get("Web") or {}).get(hp) or {}).get("Handlers", {}).get(path) != h]
    newly_public = [hp for hp, v in (after.get("AllowFunnel") or {}).items() if v and not funnel.get(hp)]
    if changed:
        sys.exit("EXISTING HANDLERS CHANGED: " + ", ".join(changed))
    if newly_public and web:
        print("note: Funnel is now on for", ", ".join(newly_public))
    print("existing handlers unchanged")
EOF
}

case "${1:-}" in
status)
    tailscale serve status
    ;;
agent)
    before=$(mktemp); snapshot > "$before"
    check pre-agent "$before" "$AGENT_HTTPS" "http://127.0.0.1:$AGENT_PORT"
    tailscale serve --bg --https="$AGENT_HTTPS" "http://127.0.0.1:$AGENT_PORT"
    after=$(mktemp); snapshot > "$after"
    check post "$before" "$after"
    tailscale serve status
    ;;
alexa)
    backup=/var/backups/voice-bridge-serve-before-$(date +%Y%m%d-%H%M%S).json
    snapshot > "$backup"
    echo "saved current config to $backup"
    check pre-alexa "$backup" "$MOUNT"
    tailscale funnel --bg --https=443 --set-path="$MOUNT" "http://127.0.0.1:$PUBLIC_PORT"
    after=$(mktemp); snapshot > "$after"
    if ! check post "$backup" "$after"; then
        echo "Rolling back the new path. Compare $backup with: tailscale serve status --json"
        tailscale funnel --https=443 --set-path="$MOUNT" off || true
        exit 1
    fi
    tailscale funnel status
    echo
    echo "Alexa endpoint URL: https://$(tailscale status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')$MOUNT"
    ;;
undo)
    before=$(mktemp); snapshot > "$before"
    if check ours "$before" 443 "$MOUNT" "http://127.0.0.1:$PUBLIC_PORT"; then
        tailscale funnel --https=443 --set-path="$MOUNT" off
    else echo "$MOUNT is not ours or not mounted; left alone"; fi
    if check ours "$before" "$AGENT_HTTPS" / "http://127.0.0.1:$AGENT_PORT"; then
        tailscale serve --https="$AGENT_HTTPS" off
    else echo "port $AGENT_HTTPS is not ours or not in use; left alone"; fi
    tailscale serve status
    ;;
*)
    sed -n '2,12p' "$0"
    exit 1
    ;;
esac

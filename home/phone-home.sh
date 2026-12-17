#!/bin/sh
# Runs every minute on an always-on machine at home (a NAS, a Raspberry Pi, any Linux box on the same
# network as the phone): if the phone is on the home Wi-Fi, tell Voice Bridge. Says nothing otherwise.
# Needs ping, ip and curl, and Tailscale on this machine. setup/index.html builds the install commands.
# Settings come from phone-home.conf beside this script (root only, chmod 600):
#   PHONE_IP=192.168.1.50            reserved for the phone in the router
#   PHONE_MAC=aa:bb:cc:dd:ee:ff      the address the phone uses on this Wi-Fi network
#   URL_HOST=myserver.example.ts.net the server's Tailscale name
#   URL_PORT=8449
#   SERVER_IP=100.x.y.z              optional: the server's Tailscale address, if the name does not resolve here
#   PRESENCE_TOKEN=...
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/phone-home.conf"

answered=no
ping -c 3 -W 2 "$PHONE_IP" >/dev/null 2>&1 && answered=yes
neigh=$(ip neigh show "$PHONE_IP" | tr 'A-Z' 'a-z')
mac=$(printf '%s' "$PHONE_MAC" | tr 'A-Z' 'a-z')

# The address must belong to the phone itself, not to something else that was given its IP
case "$neigh" in *"$mac"*) ;; *) echo "phone not seen"; exit 0 ;; esac
# A sleeping phone may ignore ping but still answer the network's "who has this address"
case "$neigh" in *reachable*) answered=yes ;; esac
[ "$answered" = yes ] || { echo "phone not seen"; exit 0; }

set --
[ -n "${SERVER_IP:-}" ] && set -- --resolve "$URL_HOST:$URL_PORT:$SERVER_IP"
# The token goes in on stdin so it never shows in the process list
printf 'header = "Authorization: Bearer %s"\n' "$PRESENCE_TOKEN" |
    curl -fsS -m 10 -K - -X POST "$@" "https://$URL_HOST:$URL_PORT/presence" &&
    echo "phone home, reported"

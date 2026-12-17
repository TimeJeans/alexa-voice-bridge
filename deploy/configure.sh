#!/usr/bin/env bash
# Saves settings in /etc/voice-bridge.env, keeping everything else in the file. Safe to re-run.
#   sudo bash deploy/configure.sh <<'END'      one NAME=value per line; blank lines and # comments are skipped
#   VOICE=Amy
#   END
#   sudo bash deploy/configure.sh --ask ANTHROPIC_API_KEY     asks for one value without showing it
#   sudo bash deploy/configure.sh --show                      which settings are filled in (secrets hidden)
# Only names listed in voice-bridge.env.example are accepted, so a typo is refused instead of saved.
# Restart afterwards:  sudo systemctl restart voice-bridge
set -euo pipefail

ENVF=${VOICE_BRIDGE_ENV:-/etc/voice-bridge.env}
EXAMPLE=$(dirname "$0")/voice-bridge.env.example

[[ $EUID -eq 0 ]] || { echo "run with sudo"; exit 1; }
[[ -f $ENVF ]] || { echo "$ENVF is missing; run setup.sh first"; exit 1; }

mode=save
case "${1:-}" in
    "") ;;
    --show) mode=show ;;
    --ask)
        mode=ask
        name=${2:-}
        [[ -n $name ]] || { echo "usage: configure.sh --ask NAME"; exit 1; }
        ;;
    *) sed -n '2,9p' "$0"; exit 1 ;;
esac

if [[ $mode == ask ]]; then
    { : < /dev/tty; } 2>/dev/null || { echo "--ask needs a terminal"; exit 1; }
    read -rsp "Paste the value for $name (it will not be shown), then press Enter: " value < /dev/tty
    echo > /dev/tty
    [[ -n $value ]] || { echo "nothing entered; $ENVF not changed"; exit 1; }
    # printf is a shell builtin, so the value goes through a pipe and never appears in a process list
    exec < <(printf '%s=%s\n' "$name" "$value")
    unset value
fi

python3 -I - "$mode" "$ENVF" "$EXAMPLE" 3<&0 <<'PY'
import os, re, sys, tempfile

mode, path, example = sys.argv[1], os.path.realpath(sys.argv[2]), sys.argv[3]
known = re.findall(r"^([A-Z][A-Z0-9_]*)=", open(example, encoding="utf-8").read(), re.M)
SECRET = re.compile(r"KEY$|TOKEN$")

with open(path, "rb") as f:
    old, info = f.read().decode("utf-8").splitlines(keepends=True), os.fstat(f.fileno())

if mode == "show":
    have = {}
    for row in old:
        m = re.match(r"([A-Z][A-Z0-9_]*)=(.*)", row.strip())
        if m:
            have[m[1]] = m[2].strip().strip('"')
    for name in known:
        value = have.get(name, "")
        print(f"{name}={'(set, hidden)' if value and SECRET.search(name) else value}")
    sys.exit(0)

wanted, problems = {}, []
for number, row in enumerate(os.fdopen(3, encoding="utf-8", errors="replace").read().splitlines(), 1):
    row = row.strip()
    if not row or row.startswith("#"):
        continue
    name, eq, value = row.partition("=")
    name, value = name.strip(), value.strip()
    if len(value) > 1 and value[0] == value[-1] == '"':
        value = value[1:-1]
    shown = name if re.fullmatch(r"[A-Za-z0-9_]{1,40}", name) else f"line {number}"
    if not eq or name not in known:
        problems.append(f"{shown}: not a setting this version knows")
    elif re.search(r'["\\\x00-\x1f\x7f]', value):
        problems.append(f"{name}: quotes, backslashes and control characters are not allowed in a value")
    else:
        # systemd reads spaces, apostrophes and the like safely only inside double quotes
        plain = re.fullmatch(r"[A-Za-z0-9_.,:/@+=-]*", value)
        wanted[name] = f"{name}={value}\n" if plain else f'{name}="{value}"\n'
if problems:
    sys.exit("nothing saved:\n  " + "\n  ".join(problems))
if not wanted:
    sys.exit("no settings given; nothing saved")

new, placed = [], set()
for row in old:
    name = row.split("=", 1)[0] if re.match(r"[A-Z][A-Z0-9_]*=", row) else None
    if name not in wanted:
        new.append(row)
    elif name not in placed:        # a repeated line would be read by systemd as the later value
        new.append(wanted[name])
        placed.add(name)
if new and not new[-1].endswith("\n"):
    new[-1] += "\n"
new += [line for name, line in wanted.items() if name not in placed]

fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".voice-bridge.env.")
try:
    with os.fdopen(fd, "wb") as f:
        f.write("".join(new).encode("utf-8"))
        f.flush()
        os.fsync(f.fileno())
    os.chown(tmp, info.st_uid, info.st_gid)
    os.chmod(tmp, info.st_mode & 0o7777)
    os.replace(tmp, path)
except BaseException:
    os.unlink(tmp)
    raise
print("saved: " + ", ".join(wanted) + "  (values not shown)")
PY
[[ $mode == show ]] || echo "Restart to apply:  sudo systemctl restart voice-bridge"

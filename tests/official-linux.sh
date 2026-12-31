#!/usr/bin/env bash
# tests/official.py against the newest official TailRemote on Linux, as the build does on Ubuntu 24.04 (it installs
# packages): in Sway without a screen. TAILREMOTE_DEB: a package to try instead of the newest one.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -n "${OWN_BUS:-}" ] || OWN_BUS=1 exec dbus-run-session -- bash tests/official-linux.sh
REPO=https://github.com/LewisOrton/tailremote
W=$(mktemp -d)
sudo=(); [ "$(id -u)" = 0 ] || sudo=(sudo)
deb="${TAILREMOTE_DEB:-}"
if [ -z "$deb" ]; then
  # Not every release has a Linux package (2.6.1 is for macOS): the newest one that does.
  name=
  for tag in $(git ls-remote --tags --refs "$REPO" 'v*' | sed 's#.*/##' | grep -xE 'v[0-9]+\.[0-9]+\.[0-9]+' | sort -Vr | head -8); do
    from="$REPO/releases/download/$tag"
    curl -fsSL -o "$W/sums" "$from/SHA256SUMS.txt" || continue
    name=$(awk '$2 ~ /_amd64\.deb$/ {print $2}' "$W/sums")
    [ -z "$name" ] || break
  done
  [ -n "$name" ] || { echo "no release with a Linux package found"; exit 1; }
  deb="$W/$name"
  curl -fsSL -o "$deb" "$from/$name"
  (cd "$W" && grep " $name\$" sums | sha256sum -c --quiet)
fi
"${sudo[@]}" apt-get update -qq
"${sudo[@]}" apt-get install -y -qq sway libx264-164 "$(realpath "$deb")" >/dev/null
tailremote --version
(cd pc && go build -o "$W/helper" .)

chrome="${CHROME:-$(command -v google-chrome || command -v chromium)}"
ip="${IP:-$(hostname -I | awk '{print $1}')}"
mkdir -m 700 "$W/run"
export XDG_RUNTIME_DIR="$W/run" XDG_CONFIG_HOME="$W/config" XDG_SESSION_TYPE=wayland
export WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 WLR_RENDERER=pixman
unset DISPLAY WAYLAND_DISPLAY
echo "output HEADLESS-1 resolution 1280x800" > "$W/sway.conf"
trap 'kill $(jobs -p) 2>/dev/null || true' EXIT
sway -c "$W/sway.conf" > "$W/sway.log" 2>&1 &
for _ in $(seq 40); do ls "$W"/run/wayland-? >/dev/null 2>&1 && break; sleep 0.25; done
WAYLAND_DISPLAY=$(basename "$(ls -d "$W"/run/wayland-? | head -1)")
SWAYSOCK=$(ls "$W"/run/sway-ipc* | head -1)
export WAYLAND_DISPLAY SWAYSOCK
tailremote up --no-serve --allow-local > "$W/host.log" 2>&1 &
for _ in $(seq 40); do tailremote direct on --port 7444 > "$W/direct" 2>&1 && break; sleep 0.25; done
"$W/helper" > "$W/helper.log" 2>&1 &
sleep 2
rc=0
timeout 200 python3 tests/official.py "http://$ip:7444/t/$(tailremote direct token)" linux "$chrome" helper || rc=1
timeout 200 python3 tests/service.py "http://$ip:7444/t/$(tailremote direct token)" "$chrome" || rc=1
[ $rc = 0 ] || tail -n 15 "$W"/host.log "$W"/helper.log
exit $rc

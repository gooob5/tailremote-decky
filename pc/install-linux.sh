#!/usr/bin/env bash
# Installs the TailRemote Deck Helper on a Linux PC, beside the official TailRemote (https://tailremote.com).
# With it, the Steam Deck plugin can start and close this PC's Steam games and send controllers.
#
#   curl -fsSL https://github.com/gooob5/tailremote-decky/releases/latest/download/install-linux.sh | bash
#
# As your normal user. Run it again to update.   ... | bash -s -- --uninstall   removes it.
#   --yes            don't ask (sudo may still ask for your password)
#   --no-root        only the helper: skip the two steps that need sudo
#
# Env: TAILREMOTE_DECKY_BASE  download address override (testing)
set -euo pipefail
main() {
  BASE="${TAILREMOTE_DECKY_BASE:-https://github.com/gooob5/tailremote-decky/releases/latest/download}"
  BIN="$HOME/.local/bin/tailremote-deck-helper"
  UNIT="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/tailremote-deck-helper.service"
  VHCI=/sys/devices/platform/vhci_hcd.0
  # The same files as TailRemote's Steam Deck build writes, so either finds the other's.
  RULE=/etc/udev/rules.d/70-tailremote-vhci.rules
  UINPUT=/etc/udev/rules.d/70-tailremote-uinput.rules
  LOAD=/etc/modules-load.d/tailremote-vhci.conf
  PORT=7446
  YES=0 ROOT=1 REMOVE=0
  say()  { printf '\033[1m==>\033[0m %s\n' "$*"; }
  die()  { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }
  ask() {
    local a
    [ "$YES" = 0 ] || return 0
    { : </dev/tty; } 2>/dev/null || return 1
    printf '%s [Y/n] ' "$1" >/dev/tty
    read -r a </dev/tty || return 1
    case "$a" in ''|y|Y|yes|Yes) return 0 ;; *) return 1 ;; esac
  }
  for a in "$@"; do
    case "$a" in
      --yes|-y) YES=1 ;;
      --no-root) ROOT=0 ;;
      --uninstall) REMOVE=1 ;;
      *) die "unknown option: $a" ;;
    esac
  done
  [ "$(id -u)" -ne 0 ] || die "run this as your normal user, not with sudo."

  if [ "$REMOVE" = 1 ]; then
    systemctl --user disable --now tailremote-deck-helper.service 2>/dev/null || true
    rm -f "$UNIT" "$BIN"
    systemctl --user daemon-reload || true
    say "Removed."
    for f in "$RULE" "$UINPUT" "$LOAD"; do
      if [ -e "$f" ]; then echo "Left in place, as other TailRemote builds use it too: $f"; fi
    done
    return 0
  fi

  for c in curl sha256sum systemctl; do command -v "$c" >/dev/null || die "missing '$c'"; done
  if command -v tailremote >/dev/null; then
    if [[ "$(tailremote help 2>&1 || true)" == *steam-setup* ]]; then
      die "this PC's TailRemote has Steam support built in; it doesn't need the helper."
    fi
  else
    say "TailRemote isn't installed yet. The helper works beside it: get it from https://tailremote.com"
  fi
  if [ ! -x /usr/bin/tailscale ] && [ ! -x /usr/local/bin/tailscale ] && [ -x /snap/bin/tailscale ]; then
    say "Your Tailscale is the snap version, which TailRemote can't use. Replace it with https://tailscale.com/download, or use TailRemote's Direct Network at home."
  fi
  case "$(uname -m)" in
    x86_64) ARCH=amd64 ;;
    aarch64|arm64) ARCH=arm64 ;;
    *) die "no build for $(uname -m)." ;;
  esac
  FILE="tailremote-deck-helper-linux-$ARCH"

  TMP="$(mktemp -d)"
  trap 'rm -rf "${TMP:?}"' EXIT
  say "Downloading the helper"
  curl -fsSL -o "$TMP/$FILE" "$BASE/$FILE" || die "download failed: $BASE/$FILE"
  curl -fsSL -o "$TMP/SHA256SUMS.txt" "$BASE/SHA256SUMS.txt" || die "download failed: $BASE/SHA256SUMS.txt"
  (cd "$TMP" && grep -E " \*?$FILE\$" SHA256SUMS.txt | sha256sum -c --quiet -) || die "the download is damaged; try again."

  mkdir -p "$(dirname "$BIN")" "$(dirname "$UNIT")"
  install -m 755 "$TMP/$FILE" "$BIN.new"
  mv -f "$BIN.new" "$BIN"
  cat > "$UNIT" <<U
[Unit]
Description=TailRemote Deck Helper (Steam games and controllers for the Steam Deck plugin)
Documentation=https://github.com/gooob5/tailremote-decky
After=graphical-session.target
PartOf=graphical-session.target

[Service]
ExecStart="$BIN"
Restart=on-failure
RestartSec=3
# Steam and its games, if the helper started them, outlive it.
KillMode=process

[Install]
WantedBy=graphical-session.target hyprland-session.target
U

  if [ "$ROOT" = 1 ]; then controllers; firewall; fi

  systemctl --user daemon-reload
  systemctl --user enable tailremote-deck-helper.service >/dev/null 2>&1 || true
  systemctl --user restart tailremote-deck-helper.service || die "it didn't start: journalctl --user -u tailremote-deck-helper"
  sleep 1
  systemctl --user is-active --quiet tailremote-deck-helper.service || die "it didn't stay running: journalctl --user -u tailremote-deck-helper"
  say "The helper is running, and starts with your desktop. What it found:"
  "$BIN" --check
  say "Done. On the Deck: TailRemote's menu > Your PC > Look again."
}

controllers() {
  local who need_v=0 need_u=0
  who="$(id -un)"
  case "$who" in *[!A-Za-z0-9._-]*|-*|'') echo "Controllers: unsupported user name '$who'."; return 0 ;; esac
  { [ -w "$VHCI/attach" ] && [ -w "$VHCI/detach" ]; } || need_v=1
  [ -w /dev/uinput ] || need_u=1
  if [ "$need_v$need_u" = 00 ]; then say "Controllers: already set up."; return 0; fi
  cat <<TXT

Controllers (needs sudo once)
  Games on this PC see the real Steam Deck controller, with trackpads, gyro, back buttons and rumble,
  and other controllers connected to the Deck. This loads the kernel's virtual USB module (vhci-hcd)
  at start-up and lets your user ($who) create virtual controllers. Programs you run could then create
  virtual input and USB devices too. Without it, only the pointer, keyboard and touchscreen work.
TXT
  ask "Set up controllers?" || { echo "Skipped. Run this installer again to add it."; return 0; }
  # shellcheck disable=SC2016
  sudo sh -ec '
    who=$1 rule=$2 load=$3 vhci=$4 uinput=$5 want_uinput=$6 want_vhci=$7
    if [ "$want_uinput" = 1 ]; then
      modprobe uinput || true
      printf "%s\n" "# Written by the TailRemote Deck Helper" \
        "KERNEL==\"uinput\", SUBSYSTEM==\"misc\", TAG+=\"uaccess\", OPTIONS+=\"static_node=uinput\"" > "$uinput"
      chmod 644 "$uinput"
    fi
    if [ "$want_vhci" = 1 ]; then
      if modprobe vhci-hcd; then
        echo vhci-hcd > "$load"
        printf "%s\n" "# Written by the TailRemote Deck Helper" \
          "ACTION==\"add|bind\", SUBSYSTEM==\"platform\", KERNEL==\"vhci_hcd.0\", RUN+=\"/bin/sh -c '\''chown $who /sys%p/attach /sys%p/detach; chmod 0600 /sys%p/attach /sys%p/detach'\''\"" > "$rule"
        chmod 644 "$load" "$rule"
        chown "$who" "$vhci/attach" "$vhci/detach"
        chmod 0600 "$vhci/attach" "$vhci/detach"
      else
        echo "This kernel has no vhci-hcd module, so the Deck will arrive as an Xbox controller." >&2
        echo "On Ubuntu, for trackpads and gyro: sudo apt install linux-modules-extra-$(uname -r), then run this again." >&2
      fi
    fi
    udevadm control --reload
    if [ "$want_uinput" = 1 ]; then udevadm trigger --name-match=uinput; udevadm settle -t 5 || true; fi
  ' sh "$who" "$RULE" "$LOAD" "$VHCI" "$UINPUT" "$need_u" "$need_v" || { echo "Controllers were not set up. Run this installer again to retry." >&2; return 0; }
  [ -w /dev/uinput ] || echo "Restart the PC to finish the controller step."
}

# Tailscale's traffic passes ufw and firewalld by Tailscale's own rules. The home network's (Direct Network) doesn't.
firewall() {
  local kind=""
  if grep -qs '^ENABLED=yes' /etc/ufw/ufw.conf; then kind=ufw
  elif command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then kind=firewalld
  else return 0; fi
  cat <<TXT

Firewall ($kind is on; needs sudo)
  Only for a Deck that connects over your home network without Tailscale (TailRemote's Direct Network).
  This lets devices with private addresses reach the helper on port $PORT. It answers those only with
  TailRemote's own code.
TXT
  ask "Allow it?" || { echo "Skipped. Over Tailscale nothing more is needed."; return 0; }
  if [ "$kind" = ufw ]; then
    for n in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16; do
      sudo ufw allow proto tcp from "$n" to any port "$PORT" comment 'TailRemote Deck Helper' >/dev/null || { echo "ufw refused." >&2; return 0; }
    done
  else
    for n in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16; do
      for p in --permanent ""; do
        sudo firewall-cmd -q $p --add-rich-rule="rule family=ipv4 source address=$n port port=$PORT protocol=tcp accept" || { echo "firewalld refused." >&2; return 0; }
      done
    done
  fi
  echo "Allowed."
}
main "$@"

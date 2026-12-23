#!/usr/bin/env bash
# Installs the TailRemote plugin on a Steam Deck (SteamOS, Bazzite and others with Decky Loader).
#
#   curl -fsSL https://github.com/gooob5/tailremote-decky/releases/latest/download/install-deck.sh | bash
#
# In a Desktop Mode terminal, as your normal user. If Decky Loader or Tailscale is missing, it offers to run
# their own installers first. Run it again to update.
#
# Env: TAILREMOTE_DECKY_BASE  download address override (testing)
set -euo pipefail
main() {
  BASE="${TAILREMOTE_DECKY_BASE:-https://github.com/gooob5/tailremote-decky/releases/latest/download}"
  PLUGINS="$HOME/homebrew/plugins"
  say()  { printf '\033[1m==>\033[0m %s\n' "$*"; }
  die()  { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }
  ask() {
    local a
    { : </dev/tty; } 2>/dev/null || return 1
    printf '%s [Y/n] ' "$1" >/dev/tty
    read -r a </dev/tty || return 1
    case "$a" in ''|y|Y|yes|Yes) return 0 ;; *) return 1 ;; esac
  }
  [ "$(id -u)" -ne 0 ] || die "run this as your normal user, not with sudo."
  for c in curl sha256sum python3 sudo; do command -v "$c" >/dev/null || die "missing '$c'"; done
  if passwd -S 2>/dev/null | awk '{exit !($2 == "NP")}'; then
    die "your user has no password yet, and installing plugins needs one: run 'passwd', choose one, then run this again."
  fi

  if [ ! -d "$PLUGINS" ]; then
    say "Decky Loader isn't installed. TailRemote is a plugin for it (https://decky.xyz)."
    ask "Run Decky Loader's own installer now?" || die "install Decky Loader first, then run this again."
    curl -fsSL https://github.com/SteamDeckHomebrew/decky-installer/releases/latest/download/install_release.sh | sh
    [ -d "$PLUGINS" ] || die "Decky Loader's installer didn't finish; run this again when it has."
  fi

  TMP="$(mktemp -d)"
  trap 'rm -rf "${TMP:?}"' EXIT
  say "Downloading the plugin"
  curl -fsSL -o "$TMP/TailRemote.zip" "$BASE/TailRemote.zip" || die "download failed: $BASE/TailRemote.zip"
  curl -fsSL -o "$TMP/SHA256SUMS.txt" "$BASE/SHA256SUMS.txt" || die "download failed: $BASE/SHA256SUMS.txt"
  (cd "$TMP" && grep -E ' \*?TailRemote\.zip$' SHA256SUMS.txt | sha256sum -c --quiet -) || die "the download is damaged; try again."
  python3 -I -m zipfile -e "$TMP/TailRemote.zip" "$TMP/new"
  [ -f "$TMP/new/TailRemote/plugin.json" ] || die "the download isn't the plugin."
  chmod -R u=rwX,go=rX "$TMP/new"
  say "Installing it (sudo may ask for your password)"
  sudo cp -rT --no-preserve=ownership "$TMP/new/TailRemote" "$PLUGINS/TailRemote"
  sudo systemctl restart plugin_loader.service || say "Restart the Deck to load the plugin."

  if ! command -v tailscale >/dev/null && [ ! -x /opt/tailscale/tailscale ]; then
    say "Tailscale isn't installed. It connects the Deck and your PC (https://tailscale.com)."
    if ask "Install it with Tailscale's script for the Steam Deck (github.com/tailscale-dev/deck-tailscale)?"; then
      curl -fsSL -o "$TMP/ts.tar.gz" https://github.com/tailscale-dev/deck-tailscale/archive/refs/heads/main.tar.gz
      mkdir "$TMP/ts"
      tar -xzf "$TMP/ts.tar.gz" -C "$TMP/ts" --strip-components=1
      (cd "$TMP/ts" && sudo bash tailscale.sh) </dev/tty || say "Tailscale's script didn't finish; see its page for help."
      export PATH="$PATH:/opt/tailscale"
    fi
  fi
  TS="$(command -v tailscale || true)"; [ -n "$TS" ] || [ ! -x /opt/tailscale/tailscale ] || TS=/opt/tailscale/tailscale
  if [ -n "$TS" ] && ! "$TS" status >/dev/null 2>&1; then
    say "Sign in to Tailscale with the same account as on your PC: scan the code or open the link"
    sudo "$TS" up --qr --operator="$USER" </dev/null || say "Sign in later with: sudo tailscale up --qr"
  fi

  say "Done. In Gaming Mode: ... button > Decky (plug icon) > TailRemote > Set up TailRemote."
}
main "$@"

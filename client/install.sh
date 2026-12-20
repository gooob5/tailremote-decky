#!/bin/sh
# Installs the TailRemote launcher on the Steam Deck and adds the "TailRemote" non-Steam shortcut.
set -e
D="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$HOME/.local/bin" "$HOME/.local/share/tailremote"
install -m 755 "$D/tailremote" "$HOME/.local/bin/tailremote"
cp -r "$D/picker.py" "$D/picker.html" "$D/backhook.py" "$D/add_shortcut.py" "$D/make_art.py" "$D/art" "$HOME/.local/share/tailremote/"
python3 "$HOME/.local/share/tailremote/add_shortcut.py"
echo "Done. Restart Steam to see the TailRemote shortcut."

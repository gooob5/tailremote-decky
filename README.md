# TailRemote for Steam Deck

A [Decky Loader](https://decky.xyz) plugin that puts [TailRemote](https://github.com/gooob5/tailremote) behind Steam's own **Stream** button: your PC's games on your Steam Deck, at home or away.

- Games installed on your PC get Steam's Stream button, as with Remote Play. Games installed on the Deck keep Play as the first choice.
- The Deck finds your PC by itself. A sleeping PC is woken when it's on the same network and has Wake-on-LAN on.
- Games see the Steam Deck's real controller, with trackpads, gyro and back buttons, and any other controller connected to the Deck.
- The PC's launch questions (launch options, licence agreements, cloud conflicts) are answered on the Deck, and Exit closes the game on the PC.

## What you need

| | |
| --- | --- |
| **PC** | Ubuntu 24.04 or 26.04, or a system based on them, with Steam |
| **Deck** | Any Steam Deck, LCD or OLED, with SteamOS, Bazzite or similar |
| **Network** | A free [Tailscale](https://tailscale.com) account, the same one on both |

TailRemote on **macOS and Windows** can only show its desktop on the Deck. It can't start games or pass the Deck's controller on.

Tested on one Deck (Bazzite) with one PC (Ubuntu 26.04, GNOME). Reports from other set-ups are welcome under Issues.

## Install

### 1. The PC

1. Install [Tailscale](https://tailscale.com/download) and sign in. Turn on **HTTPS Certificates** once for your account, on the [DNS page](https://login.tailscale.com/admin/dns) of its admin console.
2. In a terminal:

   ```sh
   curl -fsSL https://github.com/gooob5/tailremote/releases/latest/download/install-ubuntu.sh | bash
   ```

   Say yes to its two Steam Deck steps, then restart Steam.

### 2. The Deck

In Desktop Mode, open Konsole:

```sh
curl -fsSL https://github.com/gooob5/tailremote-decky/releases/latest/download/install-deck.sh | bash
```

If Decky Loader or Tailscale is missing, it offers to run their own installers. It uses sudo, so your user needs a password: set one with `passwd`.

Without a terminal, if you already have both: Decky's settings > General > Developer mode, then Developer > Install Plugin from URL, with

```
https://github.com/gooob5/tailremote-decky/releases/latest/download/TailRemote.zip
```

### 3. Set up

In Gaming Mode, press **...**, open Decky, then TailRemote, and press **Set up TailRemote**. This adds TailRemote to your library and, if it's missing, installs Google Chrome from Flathub, which shows the stream.

That's all. **Your PC** in the same menu shows the PC it found. With several, choose one there.

## Play

Open a game your PC has and press **Stream**. For a game that's also installed on the Deck, choose the PC with the arrow beside Play.

The TailRemote menu also opens the PC's desktop or Big Picture, limits the stream's quality, sets the volume and shows the stream's numbers.

To update, run the same line again or install from the same address.

## If something's wrong

| | |
| --- | --- |
| No PC found | Run `tailremote status` on the PC: it must say Running and show an address. Both must be signed in to the same Tailscale account. |
| "Desktop only" beside the PC | It runs TailRemote for macOS or Windows, or has no Steam. |
| No trackpads or gyro | Run `tailremote steam-setup` on the PC. |
| No Stream button | Steam must run on the PC with the same Steam account, with Remote Play turned on in its settings. |
| A bad stream | Turn on **Record streams** in the TailRemote menu and stream again. On the PC, `tailremote recordings show` says what went wrong. Recordings stay on the PC. |

The plugin's log is in `~/homebrew/logs/TailRemote`.

## Privacy

The stream goes directly between your two machines through Tailscale. The plugin sends nothing anywhere else; it loads game pictures from Steam's servers. To find your PC it asks each machine in your Tailscale network whether TailRemote runs there, and never chooses one that somebody else shares with you.

## Build

```sh
npm ci && npm run build && ./package.sh   # out/TailRemote.zip
python3 tests/test_backend.py
```

## Licence

AGPL-3.0-only, see `LICENSE`. Much of the code was written with an AI assistant (Claude), so the plugin can't be in Decky's own store, which doesn't accept that.

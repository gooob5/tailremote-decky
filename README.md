# TailRemote for Steam Deck

A [Decky Loader](https://decky.xyz) plugin that puts [TailRemote](https://tailremote.com) behind Steam's own **Stream** button: your PC's games on your Steam Deck, at home or away. It's a community plugin, not part of TailRemote.

- Games installed on your PC get Steam's Stream button, as with Remote Play. Games installed on the Deck keep Play as the first choice.
- The Deck finds your PC by itself. A sleeping PC is woken when it's on the same network and has Wake-on-LAN on.
- Games get the Deck's controls and any other controller connected to it. On Linux PCs they see a real Steam Deck, with trackpads, gyro and back buttons.
- Exit closes the game on the PC.

TailRemote also has [apps of its own](https://tailremote.com/apps), including one for the Steam Deck. This plugin is for playing from Steam's own pages in Gaming Mode.

## What you need

A Steam Deck (LCD or OLED; SteamOS, Bazzite or similar) and a PC with Steam:

| PC | Desktop | Steam games | The Deck's controls |
| --- | --- | --- | --- |
| **Ubuntu, Debian, Arch** (Wayland) | Yes | Yes | As a Steam Deck, or an Xbox controller |
| **Windows 10, 11** | Yes | Yes | As an Xbox controller |
| **macOS** | Yes | No | Pointer and touchscreen only |

The two connect over [Tailscale](https://tailscale.com) (free; the same account on both), which also works away from home. Or, without it, over your home network with TailRemote's **Direct Network**.

Tested on one Deck (Bazzite) with one PC (Ubuntu 26.04). On Windows, the helper is only tested by an automatic installation, not yet by a person playing. Reports are welcome under Issues.

## Install

### 1. The PC

1. Install [TailRemote](https://tailremote.com) and turn it on. For Tailscale, sign in there too.
2. For games and controllers, install this plugin's helper beside it. It runs in the background and starts with your desktop.

   **Linux**, in a terminal:

   ```sh
   curl -fsSL https://github.com/gooob5/tailremote-decky/releases/latest/download/install-linux.sh | bash
   ```

   **Windows**, in PowerShell:

   ```powershell
   irm https://github.com/gooob5/tailremote-decky/releases/latest/download/install-windows.ps1 | iex
   ```

   It explains what it needs an administrator for. On Windows, that's a firewall rule and the [ViGEmBus](https://github.com/nefarius/ViGEmBus) controller driver, which is signed but no longer developed.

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

That's all. **Your PC** in the same menu shows the PC it found. With several, choose one there. A PC found over Direct Network asks once for the code that TailRemote shows on it.

## Play

Open a game your PC has and press **Stream**. For a game that's also installed on the Deck, choose the PC with the arrow beside Play.

The TailRemote menu also opens the PC's desktop or Big Picture, limits the stream's quality, sets the volume and shows the stream's numbers. It can give the Deck an extra screen of its own size on the PC (for desktop work: games open on the main one) or, on Windows and macOS, change the PC's screen to the Deck's size while you stream.

Hold **View + Menu** to end a stream.

To update, run the same line again or install from the same address.

## If something's wrong

| | |
| --- | --- |
| No PC found | TailRemote must be running on the PC. Both must be signed in to the same Tailscale account, or be on the same network with Direct Network on. |
| No PC found, and the PC runs Ubuntu | TailRemote can't use the snap version of Tailscale (`snap list` shows it). Install Tailscale from [its own page](https://tailscale.com/download/linux) instead. |
| The game or Big Picture isn't in the picture | The PC has several screens, and it opened on another. While streaming, choose it in the plugin's menu under **Stream**. |
| "Desktop only" beside the PC | The helper isn't installed or can't be reached: run its line again. |
| No controls in games | Run the helper's line again and say yes to controllers. |
| No Stream button | Steam must run on the PC with the same Steam account, with Remote Play turned on in its settings. |
| The 30 FPS limit does nothing | The official TailRemote on Linux never goes below 60. |

The plugin's log is in `~/homebrew/logs/TailRemote`. The helper's: `journalctl --user -u tailremote-deck-helper` on Linux, `%LOCALAPPDATA%\Programs\TailRemote Deck Helper\helper.log` on Windows.

To remove the helper: `curl -fsSL https://github.com/gooob5/tailremote-decky/releases/latest/download/install-linux.sh | bash -s -- --uninstall`, or in PowerShell `$env:TAILREMOTE_HELPER = 'uninstall'` and then its line.

## Ubuntu: the other way

[This modified TailRemote](https://github.com/gooob5/tailremote) has the helper's work built in, for Ubuntu 24.04 and 26.04 and systems based on them. It also answers Steam's launch questions on the Deck, can stream at 30 FPS, and can record a stream's numbers to find out what went wrong. Use either it or the official one, not both.

## Privacy and safety

The stream goes directly between your two machines. The plugin sends nothing anywhere else; it loads game pictures from Steam's servers. It never chooses a PC that somebody else shares with you.

The helper listens on port 7446. Over Tailscale it answers only machines signed in as the PC's owner; over the home network, only with TailRemote's own code. It can start and close Steam games, open Big Picture and act as a controller, nothing else.

## Build

```sh
pc/build.sh                               # the helper, needs Go
npm ci && npm run build && ./package.sh   # out/TailRemote.zip
python3 tests/test_backend.py
(cd pc && go test ./...)
```

## Licence

AGPL-3.0-only, see `LICENSE`. Much of the code was written with an AI assistant (Claude), so the plugin can't be in Decky's own store, which doesn't accept that.

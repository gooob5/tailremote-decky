# TailRemote for Steam Deck

A [Decky Loader](https://decky.xyz) plugin that puts [TailRemote](https://tailremote.com) behind Steam's own **Stream** button: your PC's games on your Steam Deck, at home or away. It's a community plugin, not part of TailRemote.

- Games installed on your PC get Steam's Stream button, as with Remote Play. Games installed on the Deck keep Play as the first choice.
- The Deck finds your PC by itself. A sleeping PC is woken when it's on the same network and has Wake-on-LAN on.
- Games get the Deck's controls and any other controller connected to it. On Linux PCs they see a real Steam Deck, with trackpads, gyro and back buttons.
- Exit closes the game on the PC. A game that was already running there when you joined stays open.

TailRemote also has [apps of its own](https://tailremote.com/apps), including one for the Steam Deck. This plugin is for playing from Steam's own pages in Gaming Mode.

## What you need

A Steam Deck (LCD or OLED; SteamOS, Bazzite or similar) and a PC with Steam:

| PC | Desktop | Steam games | The Deck's controls |
| --- | --- | --- | --- |
| **Ubuntu, Debian, Arch** (Wayland) | Yes | Yes | As a Steam Deck, or an Xbox controller |
| **Windows 10, 11** | Yes | Yes | As an Xbox controller |
| **macOS** | Yes | No | Pointer and touchscreen only |

The two connect over [Tailscale](https://tailscale.com) (free; the same account on both), which also works away from home. Or, without it, over your home network with TailRemote's **Direct Network**.

Tested on one Deck (Bazzite) with one PC (Ubuntu 26.04) and TailRemote 2.4.0, with six Steam games and one app without Steam. On Windows, the helper is only tested by an automatic installation, not yet by a person playing. Reports are welcome under Issues.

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

The TailRemote menu also opens the PC's desktop or Big Picture, limits the stream's quality, sets the volume and shows the stream's numbers. It can give the Deck an extra screen of its own size on the PC (for desktop work: games open on the main one) or change the PC's screen to the Deck's size while you stream (on Linux with GNOME, where the PC's other screens are off for that time). A game in a window fills the Deck by itself, without the desktop around it.

Hold **View + Menu** to end a stream.

To update, run the same line again or install from the same address.

## With Moonlight instead

If your PC runs [Sunshine](https://github.com/LizardByte/Sunshine), the same **Stream** button can use [Moonlight](https://moonlight-stream.org). It's a choice in the TailRemote menu, and you can change back at any time. **The helper is still needed on the PC**: it starts and closes the games.

1. Open the TailRemote menu and choose **Moonlight** under **Streaming with**.
2. Press **Install Moonlight** if it's shown. It comes from Flathub.
3. Press **Pair**. Enter the PIN on Sunshine's own page on the PC; the menu shows the address.

What the plugin sets for the Deck, unless you choose otherwise under **Picture**:

| | |
| --- | --- |
| Picture | 1280x800, at 90 FPS on an OLED Deck and 60 on an LCD one |
| Bandwidth | 30 Mb/s (40 at 90 FPS) at home, more for larger pictures, and 15 away from home |
| Address | The PC's own on your home network when the Deck is there, which spares the detour through Tailscale's encryption. Else Tailscale's, with packets that fit into its own |
| Delay | V-Sync and frame pacing off. If the picture is uneven, turn on **Even picture** |

These are starting points, not measured on a Deck yet. Different from TailRemote:

- You see the PC's screen while a game starts, instead of a launch screen.
- Controllers go through Moonlight and Sunshine, as an Xbox or similar controller, not as a whole Steam Deck. Sunshine's settings decide which.
- **The PC's screen**, **Only the game's window**, recordings and the volume above 100% are TailRemote's only.
- Sunshine needs its **Desktop** entry, which is there from the start.
- To end a stream, use the Deck's own Exit. View + Menu + L1 + R1 disconnects and leaves the game running.

## If something's wrong

| | |
| --- | --- |
| No PC found | TailRemote must be running on the PC. Both must be signed in to the same Tailscale account, or be on the same network with Direct Network on. |
| No PC found, and the PC runs Ubuntu | TailRemote can't use the snap version of Tailscale (`snap list` shows it). Install Tailscale from [its own page](https://tailscale.com/download/linux) instead. |
| The game or Big Picture isn't in the picture | The PC has several screens, and it opened on another. On Linux PCs the helper brings it to the streamed screen by itself. Otherwise choose its screen in the plugin's menu while streaming. |
| A "Remote Desktop" question from GNOME lies over the game (Linux PCs) | Without a list of screens, it comes from Steam on the PC: Steam Input asks to control the mouse, when a controller connects or the first time a trackpad or the gyro moves the pointer. The game gets no controls until it's answered. Whether to allow it is your choice, on the PC. |
| "Desktop only" beside the PC | The helper isn't installed or can't be reached: run its line again. |
| No controls in games | Run the helper's line again and say yes to controllers. |
| No Stream button | Steam must run on the PC with the same Steam account, with Remote Play turned on in its settings. |
| The 30 FPS limit does nothing (Linux PCs) | There the game itself is limited, by MangoHud: see **Frame rate limit** below. The stream's own number can still say 60, as TailRemote sends each picture twice. |
| The stream isn't smooth though the PC is (GNOME PCs with several screens) | A second screen that's on makes GNOME deliver the pictures unevenly. Choose **Match this Deck** under **The PC's screen**: the others are off while you stream. Or switch them off in the PC's settings. |
| A stutter of about 3 seconds every 5 minutes | The Deck looks for other Wi-Fi networks then, when yours has more than one access point (a mesh, or 2.4 and 5 GHz). To stop it, tie the network to one access point: in Desktop Mode, the network's settings, Wi-Fi, BSSID. The Deck then no longer changes to a nearer one by itself. |
| The picture beside the game is missing | **Only the game's window**, under **Advanced** in the plugin's menu, shows the window alone; turn it off to see the whole screen. |

The plugin's log is in `~/homebrew/logs/TailRemote`. The helper's: `journalctl --user -u tailremote-deck-helper` on Linux, `%LOCALAPPDATA%\Programs\TailRemote Deck Helper\helper.log` on Windows.

To remove the helper: `curl -fsSL https://github.com/gooob5/tailremote-decky/releases/latest/download/install-linux.sh | bash -s -- --uninstall`, or in PowerShell `$env:TAILREMOTE_HELPER = 'uninstall'` and then its line.

## Extras

All optional, and off until you turn them on.

**Steam's questions on the Deck.** Launch options, licence agreements and cloud conflicts are asked and answered on the Deck, instead of showing the PC's screen. This needs Steam's debugging port on the PC, the one Decky Loader uses on the Deck: create an empty file named `.cef-enable-remote-debugging` in the PC's Steam folder (on Linux `~/.steam/steam/`) and restart Steam. Any program running on the PC can then control Steam.

**Game settings for the Deck** (Linux PCs). Some games can start with other settings when the Deck starts them, such as quality and frame rate, and get the PC's own back when they end. The picture size, window mode and upscaling stay as they are on the PC, because the whole screen is streamed. What you change in the game while streaming is kept for the next stream. After the helper has run once:

```sh
mkdir -p ~/.config/tailremote && touch ~/.config/tailremote/profiles-on
python3 ~/.local/share/tailremote-deck-helper/trprofile.py list   # the games, once one was started
```

Your own go in `~/.config/tailremote/profiles.json`, in the form of the `profiles.json` beside that tool.

During a stream the **Steam** and **...** buttons open the Deck's own menus, and the PC gets no controls while one is open.

**Recordings** (Linux PCs with Python's numpy and Pillow). **Record streams**, under **Advanced** in the plugin's menu, keeps each game stream on the PC: frame rate, network, controls, load and logs. It also records the PC's screen and sound (GNOME with GStreamer and ffmpeg), and saves a screenshot of each moment you press **Mark a problem**. That picture is what the PC showed, not what reached the Deck. Afterwards, `python3 ~/.local/share/tailremote-deck-helper/trrec.py show` says what went wrong and when.

**The Deck's microphone** (Linux PCs with PipeWire). Turn on **This Deck's microphone**, under **Advanced** in the plugin's menu, and the PC has a microphone named Steam Deck Microphone while you stream. It's the default one for that time, so games and voice chat use it; your own comes back afterwards. If your sound mixer (such as OpenXLR) has this microphone in its mix and the mixer's own output is the default, that stays the default. Use headphones, or others hear the game from the Deck's speakers.

**Frame rate limit** (Linux PCs with MangoHud). TailRemote sends what the PC draws, so the limit slows the game down. Put these two lines into `~/.config/environment.d/90-tailremote-mangohud.conf` on the PC (with your own home folder), create the empty file `~/.config/tailremote/mangohud.conf`, and sign in again. OpenGL games also need `mangohud %command%` as their launch option in Steam.

```sh
MANGOHUD=1
MANGOHUD_CONFIGFILE=/home/you/.config/tailremote/mangohud.conf
```

**Full speed** (Linux PCs with power modes). While the Deck streams, the PC is in its performance mode, and then in yours again. A laptop on its battery keeps its own.

**A quiet screen** (GNOME). While the Deck streams, the PC's screen doesn't go dark or lock by itself, and notification banners stay off the picture. They're still in the notification list, and banners come back when you leave.

**Apps without Steam** (Linux PCs). A line `<number> <absolute path> [arguments]` in `~/.config/tailremote/native-apps` lets the helper start an app itself.

## Privacy and safety

The stream goes directly between your two machines. The plugin sends nothing anywhere else; it loads game pictures from Steam's servers. It never chooses a PC that somebody else shares with you.

The helper listens on port 7446. Over Tailscale it answers only machines signed in as the PC's owner; over the home network, only with TailRemote's own code. It can start and close games, answer Steam's launch questions, open Big Picture, act as a controller, and do the extras above when they're on.

## Build

```sh
pc/build.sh                               # the helper, needs Go
npm ci && npm run build && ./package.sh   # out/TailRemote.zip
python3 tests/test_backend.py
python3 tests/test_moon.py
(cd pc && go test ./...)
```

## Licence

AGPL-3.0-only, see `LICENSE`. Much of the code was written with an AI assistant (Claude), so the plugin can't be in Decky's own store, which doesn't accept that.

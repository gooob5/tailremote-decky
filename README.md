# TailRemote for Steam Deck

A [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin that streams games from your PC to your Steam Deck with [TailRemote](https://github.com/gooob5/tailremote), through Steam's own Remote Play buttons.

- Games installed on your PC get Steam's **Stream** button, the same as Remote Play. Games installed on the Deck keep **Play** as the first choice; streaming stays the second option.
- Steam's launch questions on the PC (launch options, EULAs, cloud conflicts) are answered on the Deck.
- The Steam Deck controller is passed through to the PC, and the stream runs at the Deck's resolution and refresh rate.
- Exit game on the Deck closes the game on the PC.

## Requirements

- A Linux PC running the TailRemote host (`deck-fixes` branch of gooob5/tailremote), reachable over [Tailscale](https://tailscale.com).
- Steam Deck with Decky Loader, on the same tailnet.

## Install

1. Install the plugin with Decky Loader.
2. Run `client/install.sh` on the Deck once. It installs the launcher and adds a non-Steam shortcut named **TailRemote**.
3. Open the TailRemote panel in the Quick Access menu and enter your PC's Tailscale name.

## Build

```
npm install
npm run build
```

## License

AGPL-3.0-only. See `LICENSE`.

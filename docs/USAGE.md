# Using Vita Remote

A walkthrough for first-time users. It assumes the plugin is installed on the Vita and the Vita has rebooted once (README, Quick start steps 1 and 2). No token is needed unless you made a `token.txt`. IP addresses here are examples: use your Vita's.

## Connect

1. On the Vita: make sure Vita Remote is on (Settings > Network > Vita Remote, or the file `ux0:data/pvremote/enabled` exists) and the Vita is awake and on Wi-Fi.
2. On your computer: double-click **Vita Remote**. A window (Terminal on macOS, a console on Windows/Linux) shows the address, for example `http://127.0.0.1:8080/`, and your browser opens it. If 8080 is in use, another port is picked: use the address shown.
3. In the page header, type the Vita's IP (Settings > Network > Wi-Fi Settings > the network > Connection Status, or the address VitaShell shows when you press SELECT).
4. Leave **Token** empty. Only fill it if you created a `token.txt` on the Vita (spaces and line breaks around it are ignored).
5. Press **Connect**. The status pill turns green and the screen appears.

The app remembers the IP for next time (in `config.json`: `~/.vita-remote/` on macOS/Linux, `%APPDATA%\vita-remote\` on Windows). It never saves the token: paste it again (if you use one) after restarting the app, or start it from a terminal with `--token-file path/to/token.txt`.

The page is only reachable from your own computer (it listens on 127.0.0.1).

## Live view and controls

- **Screen:** the live picture. Click = tap, drag = swipe, shift-click = queue several touch points. **FPS** and **Stream size** in the header trade smoothness for Wi-Fi load (lower them on a weak connection).
- **Buttons:** the on-screen pad (D-pad, face buttons, L/R/L2/R2, Start/Select, PS). Keyboard shortcuts: press **?**.
- **Sticks, rear touch, gamepad:** on the **Input** tab. A gamepad plugged into your computer can drive the Vita (experimental).
- **Copy / Save PNG** under the screen take a screenshot. **Record** saves a video (needs `ffmpeg` on your computer).

## Tabs

| Tab | What you do there |
|---|---|
| **Dashboard** | Battery, storage, Wi-Fi signal, device facts, live graphs. |
| **Install & run** | Pick or drop a `.vpk` to install it (experimental), launch an installed app by title id, close it. |
| **Files** | Browse `ux0:` and `ur0:`; upload, download, rename, copy, move, delete, edit text files (saves a backup). Uses the plugin's FTP, which switches itself off after 15 idle minutes. Be careful in `ur0:tai/`: a broken `config.txt` stops the Vita from booting plugins. |
| **Logs** | Live log of an app (`ux0:data/<TITLEID>/*.log`) or the plugin's own log. Filter and pause. |
| **Crashes** | New crash dumps show a red banner. List and parse dumps; with your app's `.elf` (start the app with `--symbols-dir`) you get function names. |
| **Perf** | fps, CPU load, threads, clocks, latency (button press to screen), network ping and speed test. |
| **Macros** | Record and replay input, screen checks against reference images. |
| **Tests & Saves** | Run test scripts, monitor runs, back up and restore save data. |
| **Input** | Analog sticks, rear touch, gamepad passthrough. |
| **System** | Brightness, stay awake, FTP on/off, taiHEN plugin list, restart, `doctor` health check. |

## Turning it off

Vita Remote gives remote control of the console to anyone on your network (unless you set a `token.txt`), so switch it off when you are done:

- **On the Vita:** Settings > Network > Vita Remote > off (optional Settings module). It stops within a few seconds; turning it back on needs a restart.
- **Without the Settings module:** delete `ux0:data/pvremote/enabled` (VitaShell or the Files tab) and restart.
- **Emergency:** create `ur0:data/pvremote/disable`; both modules then do nothing at boot.
- **On your computer:** close the Vita Remote window (or press Ctrl+C in it). That only stops the app; the plugin on the Vita stays on until you switch it off there.

## Command line

The same binary is a full CLI: `vita-remote --help`, `vita-remote info --ip 192.168.1.50 --token-file token.txt`, `vita-remote doctor ...`. All commands: [COMMANDS.md](COMMANDS.md). Developer workflows: [GUIDE.md](GUIDE.md).

# Vita Remote

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) ![Version 2.1.0](https://img.shields.io/badge/version-2.1.0-informational) ![PS Vita fw 3.60-3.74](https://img.shields.io/badge/PS%20Vita-3.60--3.74-lightgrey)

See and control your homebrew-enabled PS Vita from your computer over Wi-Fi while you develop: live screen, buttons and touch, install and launch your own VPKs, read logs, catch crashes, check fps and Wi-Fi quality. All from a browser tab.

Vita Remote has two parts:

- **The plugin**: small taiHEN modules on the Vita (HENkaku/Enso). They work device-wide, so your app needs no SDK or code changes.
- **The app**: a desktop program for macOS, Windows and Linux. It starts a local web page (only reachable from your own computer) where you connect to the Vita.

> **Unofficial homebrew tool.** Not affiliated with or endorsed by Sony. Made for homebrew development and testing on your own console. Read the [Disclaimer](#disclaimer) before you install it.

![Vita Remote web UI (screenshot placeholder)](docs/screenshot.png)
<!-- TODO: add docs/screenshot.png (web UI connected to a Vita, no personal data on screen) -->

## Features

**Verified on hardware** (one console, real fw 3.65 Enso, which HENkaku reports as 3.73):

- Live screen view, screenshots, video recording, input-to-screen latency
- Buttons, touch, multi-touch, swipes, analog sticks
- Launch and close apps, app list, crash dumps (list and parse)
- File manager over the plugin's FTP: upload, download, rename, copy, move, delete, edit with backup
- Device info: battery, storage, Wi-Fi signal, CPU/GPU clocks, fps, threads, loaded modules, `doctor` health check
- Stay awake, brightness, bug-report bundles, perf monitor, network ping
- Settings > Network on/off row, and live "off" (the plugin shuts itself down)
- Optional on-screen "REMOTE CONTROL ON" banner

**Experimental** (tested only against simulated devices, never on a real Vita):

- Installing and uninstalling VPKs, drag-and-drop install in the web UI, `watch` hot redeploy
- Shutdown, `plugins enable/disable`
- Test runner and CI mode on a real app, image matching (`find-image`) on a real app
- Gamepad passthrough, input recording inside a game, large-file transfer speed

Details per feature: [CHANGELOG.md](CHANGELOG.md).

## Requirements

- A PS Vita or PS TV with **HENkaku or h-encore/Enso on firmware 3.60 to 3.74**, with **taiHEN** (included with HENkaku/Enso) and **VitaShell**.
- The Vita and your computer on the **same local network**. The Vita's Wi-Fi is 2.4 GHz only.
- macOS 11+, Windows 10+ or a 64-bit Linux (glibc 2.35+) for the app. Running from source needs Python 3.8+ and nothing else.

## Quick start

### 1. Install the plugin on the Vita

Download `vita-remote-plugin-<version>.zip` from [Releases](../../releases) and unzip it. Back up your Vita's `ur0:tai/config.txt` first (VitaShell can copy it).

**Option A, installer (recommended).** On the Vita, start VitaShell and press **SELECT** (FTP, port 1337). Note the IP address it shows. Then on your computer:

```sh
vita-remote install-fresh 192.168.1.50 --dry-run     # shows what it will do, changes nothing
vita-remote install-fresh 192.168.1.50               # uploads the modules, backs up and edits config.txt
```

Use your Vita's IP instead of `192.168.1.50` (IP addresses in these docs are examples). `vita-remote` is the app binary: `VitaRemote.exe` on Windows, `./vita-remote-linux-x86_64` on Linux, `"/Applications/Vita Remote.app/Contents/MacOS/Vita Remote"` on macOS, or `python3 client/vita_remote.py` from a source checkout. The installer backs up `config.txt` on the Vita and on your computer before it changes it.

**Option B, by hand.** Copy the files with VitaShell's FTP as described in [dist/INSTALL.md](dist/INSTALL.md) and add the lines from `config-snippet.txt` to `ur0:tai/config.txt`.

### 2. Reboot and get the token

Reboot the Vita. The first start can take a few minutes. Then, in VitaShell FTP, download `ux0:data/pvremote/token.txt`. It is the password for your Vita: keep it private.

To switch Vita Remote on or off later, use **Settings > Network > Vita Remote** on the Vita (needs the optional Settings module, see [dist/INSTALL.md](dist/INSTALL.md)), or create/delete `ux0:data/pvremote/enabled`.

### 3. Start the app and connect

Download the app for your computer from [Releases](../../releases):

| System | File | First launch |
|---|---|---|
| macOS | `Vita-Remote-<ver>-macOS.dmg` | Drag **Vita Remote** to Applications. The app is not signed or notarized: right-click it, choose **Open**, then **Open** again. Or run `xattr -dr com.apple.quarantine "/Applications/Vita Remote.app"`. |
| Windows | `Vita-Remote-<ver>-Windows.zip` | Unzip, double-click `VitaRemote.exe`. SmartScreen warns about an unknown publisher: **More info > Run anyway**. |
| Linux | `Vita-Remote-<ver>-Linux-x86_64.tar.gz` | `tar xzf ...`, then `./vita-remote-linux-x86_64`. |

Double-click the app. A window shows the address (for example `http://127.0.0.1:8080/`, or another port if 8080 is taken) and your browser opens it. Enter the Vita's IP, paste the contents of `token.txt` into **Token**, press **Connect**. The app remembers the IP (never the token). Keep the window open while you work; close it or press **Ctrl+C** to quit.

Next: [docs/USAGE.md](docs/USAGE.md) walks through every tab. Problems: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

### Verify your download

Each release has `SHA256SUMS.txt`. Compare before you run anything:

```sh
shasum -a 256 -c SHA256SUMS.txt --ignore-missing          # macOS / Linux
```
```powershell
Get-FileHash .\Vita-Remote-2.1.0-Windows.zip -Algorithm SHA256   # Windows: compare with SHA256SUMS.txt
```

## Optional: NoLockScreen

After every reboot the Vita sits on the lock screen, and apps cannot be launched remotely from it. Vita Remote has an `unlock` helper, but the simplest fix is the third-party plugin **NoLockScreen** by TheFloW, which skips the lock screen.

- Source and release: [TheOfficialFloW/VitaTweaks](https://github.com/TheOfficialFloW/VitaTweaks) (GPL-3.0), release tag [NoLockScreen](https://github.com/TheOfficialFloW/VitaTweaks/releases/tag/NoLockScreen). Info page: [GameBrew](https://www.gamebrew.org/wiki/NoLockScreen_Vita).
- Vita Remote does **not** bundle it. Download it from the author.
- **Install:** copy `nolockscreen.suprx` to `ur0:tai/`, then add `ur0:tai/nolockscreen.suprx` under `*main` in `ur0:tai/config.txt` (or `ux0:tai/config.txt` if that file exists). Reboot.
- **Warnings:** it disables the lock screen, including any passcode protection. It was built for fw 3.60 and 3.67. It worked on one 3.65 console for the maintainer; other firmware versions are unverified.
- **Remove:** delete the `nolockscreen.suprx` line from `config.txt`, reboot, then delete the file.

## Disclaimer

- **Unofficial.** Vita Remote is an independent project. It is not affiliated with, endorsed by or sponsored by Sony Interactive Entertainment. "PlayStation" and "PS Vita" are trademarks of their owners.
- **For homebrew development and testing on your own console.** It is not for piracy and does not help bypass DRM or copy protection. Do not use it for that.
- **Use at your own risk.** Kernel and shell plugins can crash the Vita, cause boot loops or lose data. Back up `ur0:tai/config.txt` and your saves first.
- **Recovery:** hold **L** while powering on to skip all plugins. Then start VitaShell, press SELECT for FTP (port 1337) and restore `config.txt` from the backup, or remove the `plusvita_remote` lines. Creating `ur0:data/pvremote/disable` also makes the plugin do nothing.
- **Network exposure.** While it is on, anyone on the same network who has the token can see the screen, press buttons, install apps and read or change files. Traffic is cleartext TCP (no TLS). Use it only on networks you trust, and **turn it OFF when you are not developing** (Settings toggle or delete `ux0:data/pvremote/enabled`; off means nothing runs). The token file is a secret: do not share, commit or paste it.
- **The installer edits `config.txt`.** `install-fresh` makes a backup on the Vita (`config.txt.bak-<time>`) and on your computer first.
- **Firmware note.** HENkaku reports 3.73 to apps even on consoles that really run 3.65 (Enso). `vita-remote doctor` and the Device panel show the real version.
- **Unsigned apps.** The desktop apps are not code-signed. macOS Gatekeeper and Windows SmartScreen will warn. Download only from this repository's Releases page and check `SHA256SUMS.txt`.
- **No warranty.** MIT License: the software is provided "as is", without warranty of any kind, express or implied. The authors are not liable for any claim, damages or other liability arising from its use. Full text in [LICENSE](LICENSE).

## Building from source

- App: `packaging/build-macos.sh`, `packaging/build-linux.sh`, `packaging/build-windows.ps1` (PyInstaller, output in `release-out/`). Releases are built by [.github/workflows/release.yml](.github/workflows/release.yml) on every `v*` tag.
- Without packaging: `python3 client/vita_remote.py selftest`, then `python3 client/vr_launch.py --open` (or `pip install .` for `vita-remote` and `vita-remote-ui`).
- Plugin: VitaSDK + CMake, see [docs/REFERENCE.md](docs/REFERENCE.md#build). Host tests: `plugin/test/run.sh`.

## Documentation

| Doc | What |
|---|---|
| [docs/USAGE.md](docs/USAGE.md) | Beginner walkthrough of the app |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Lock screen, slow boot, plugin down, Wi-Fi, recovery |
| [dist/INSTALL.md](dist/INSTALL.md) | Manual install, enable/disable, logs, recovery, optional modules |
| [docs/COMMANDS.md](docs/COMMANDS.md) | Every CLI command |
| [docs/GUIDE.md](docs/GUIDE.md) | Developer workflows: tests, CI, perf, bug reports |
| [docs/CI.md](docs/CI.md) | Unattended pipeline |
| [docs/REFERENCE.md](docs/REFERENCE.md) | Layout, build, protocol, web UI internals |
| [dist/REVIEW.md](dist/REVIEW.md) | Design reviews and known risks |
| [HANDOFF.md](HANDOFF.md) | Notes for contributors |

## Credits and license

Vita Remote is MIT licensed, copyright Vita Remote contributors ([LICENSE](LICENSE)). Third-party material and references are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md):

- `dist/head.bin` from [VitaShell](https://github.com/TheOfficialFloW/VitaShell) (Copyright (C) 2015-2018 TheFloW, GPL-3.0-or-later), data only, see `dist/head.bin.NOTICE.txt`.
- Settings page technique ported from [Wi-Fi Turbo](https://github.com/juanjsebgarcia/vita-turbo-wifi) (MIT).
- Overlay hook approach informed by PSVshell, PSVshellPlus and LOLIcon (reference only).
- Built with [VitaSDK](https://vitasdk.org) and [taiHEN](https://github.com/yifanlu/taiHEN); runs on HENkaku/Enso.

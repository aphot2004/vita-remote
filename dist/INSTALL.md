# Vita Remote plugin (2.1 release, plugin reports version 2.0): install, enable, logs, recovery

The core is verified on one console (real fw 3.65 Enso); sections marked UNTESTED were not run on hardware when written (see CHANGELOG.md for current status). Install it when you can reach the console with FTP (VitaShell) and have time to recover. IP addresses below are examples.

## Files to upload

| Local file | Put it at |
|---|---|
| `plusvita_remote_kernel.skprx` | `ur0:tai/plusvita_remote_kernel.skprx` |
| `plusvita_remote.suprx` | `ur0:tai/plusvita_remote.suprx` |
| `plusvita_remote_overlay.skprx` (optional banner, see below; not in the default config) | `ur0:tai/plusvita_remote_overlay.skprx` |
| `head.bin` (optional, VitaShell data, GPL-3.0, see `head.bin.NOTICE.txt`) | `ux0:data/pvremote/head.bin` |

Then add the lines in `config-snippet.txt` to the taiHEN config. That is `ur0:tai/config.txt`, or `ux0:tai/config.txt` if that file exists, because taiHEN then reads only the ux0 file. Keep the existing lines, including henkaku and Wi-Fi Turbo. Put our kernel line at the end of `*KERNEL`. Put our user line under `*main`. Do not list the `.suprx` under `*ALL` or under a game title id; the user module stays idle outside SceShell anyway.

Reboot. Loading the config needs a full reboot, not a refresh.

## Enable / disable (default: OFF)

- **Enable:** create an empty file `ux0:data/pvremote/enabled`, then reboot. Without this file the user module does nothing except write `boot.log`.
- **Disable:** delete `ux0:data/pvremote/enabled`, then reboot.
- **Safe mode (recommended switch): create `ur0:data/pvremote/disable`.** ur0 is always mounted, even when the kernel module loads before ux0, so both modules see it. `ux0:data/pvremote/disable` also works for the user module and for kernel touch hooking, but the kernel may load before ux0 is mounted and miss it at boot. In safe mode both modules return right away and arm nothing. Safe mode wins over `enabled`.

By default there is no password (open mode): anyone on the network can connect. To require one, create `ux0:data/pvremote/token.txt` holding 16-64 characters of `[0-9A-Za-z_-]` and reboot. The plugin never logs or sends the token.

## Use from the Mac

```sh
python3 client/vita_remote.py selftest                         # offline check
export VITA_IP=192.168.x.y VITA_TOKEN_FILE=~/vita-token.txt
python3 client/vita_remote.py info
python3 client/vita_remote.py shot screen.png
python3 client/vita_remote.py btn cross 150
python3 client/vita_remote.py touch 480 272 200
python3 client/vita_remote.py log 100
python3 client/vita_remote.py install ux0:data/app.vpk         # upload the VPK by FTP first
```

The server starts about 5 s after the shell boots and needs Wi-Fi to be up. Only one client can connect at a time.

## Logs

| File | What |
|---|---|
| `ux0:data/pvremote/boot.log` (kernel falls back to `ur0:data/pvremote/boot.log`) | One line per init stage of both modules. Each line is opened, written and closed, so it survives a crash. The last line shows how far loading got. `[K]` = kernel, `[U]` = user. Truncated at boot when larger than 32 KiB. |
| `ux0:data/pvremote/kernel.log` (fallback `ur0:`) | All kernel and user log lines from the RAM ring. The kernel writes it only when flushed: at the end of kernel start, when the user module starts or resolves the network, when the ring is 3/4 full, and before power and after install events. The file is truncated after 256 KiB. Use `log n` for the newest lines. |
| `log [n]` command | The last n lines of the RAM ring (16 KiB), with no file access. |

## Recovery

1. **Console hangs or crashes at boot:** hold **L** while booting so HENkaku/taiHEN skips plugins. Then, over FTP, create `ur0:data/pvremote/disable`, or remove our two lines from the config. Deleting `ux0:data/pvremote/enabled` stops only the user module. Read `boot.log` and send it to the developer.
2. **Shell works but something misbehaves:** delete `ux0:data/pvremote/enabled` and reboot. The kernel module stays loaded but inert: it has no hooks unless a `touch` command was sent.
3. **Full removal:** remove both config lines, delete both files from `ur0:tai/`, delete `ux0:data/pvremote/`, and reboot.

## Built-in FTP server (off by default)

```sh
python3 client/vita_remote.py ftp on            # -> ok ftp port=2121 user=pv unsafe=0 idle_min=15
python3 client/vita_remote.py ftp status        # state, port, client, unsafe, idle_min, idle_left_s
python3 client/vita_remote.py ftp off
```

- **Full trust.** Anyone with the token can read and write ux0: and ur0: (including ur0:tai) while FTP is on. Turn it off when you are done.
- **Login:** user `pv`. You must log in within 30 s of connecting, or the server closes the connection. The password is the token, or the contents of `ux0:data/pvremote/ftp.token` if that file exists (16–64 chars of `[0-9A-Za-z_-]`). There is no anonymous login. Use passive mode (PASV/EPSV); active PORT is refused. Example: `curl -u pv:$TOKEN ftp://VITA_IP:2121/ux0:/data/`.
- **Port:** 2121 by default, or the number in `ux0:data/pvremote/ftp.port`, or `ftp on <port>` (1024–65535). If the port is taken, the next ports up to +10 are tried, and the reply shows the port actually bound. It never touches 1337 (VitaShell, vitacompanion) or any port another server holds.
- **Auto-off:** the server turns itself off after 15 minutes with no connection. Change this with `ftp on idle=<minutes>`; `idle=0` means never. The server also stops on `ftp off` and on reboot.
- **Visible devices:** ux0: ur0: uma0: imc0: grw0: (those present). System partitions (os0 sa0 vs0 pd0 tm0 vd0 ud0) are invisible. `ftp on unsafe` makes them visible **and writable**, and is logged. Writing to system partitions can brick the console; only use it if you know exactly why.

## Stay awake

`awake auto` is the default. While an authenticated remote client or FTP session is connected, and for 5 minutes after the last one leaves, the plugin calls `sceKernelPowerTick(DISABLE_AUTO_SUSPEND)` every 10 s.
- **Charging does not change this.** A charging Vita stays awake while you work.
- **The screen still behaves normally.** It dims, turns off, or shows the lock screen as usual, but the console does not auto-suspend, so Wi-Fi and the plugin stay reachable.
- **Grace period.** Change it with `awake grace <seconds>` (0–3600). The CLI client connects once per command, so this grace is what keeps the Vita awake between commands.
- **Modes.** `awake on` holds until `awake off`; `awake off` never holds.
- **Ticking always stops when:**
  - you press the power button. If our ticking was what blocked the sleep, we request the suspend ourselves 3 s later.
  - in auto mode, 30 minutes pass with no command or transfer.
- **Status.** `info` shows `awake=on|off|off(no thread)`. `awake status` shows the mode, grace, thread and power state (`power=ac|battery battery=… charging=…`).

## Launch

`launch <TITLEID>` first closes the running app, the same way `killapp` does, so the "application will close" prompt does not appear.
1. It waits until the old app is really gone: at least 2.5 s, at most 5 s.
2. It launches.
3. It watches for up to 10 s for any sign the app started: the app on screen, any change of screen owner, or a change in the list of running apps. The list catches an app starting behind the lock screen.
4. Only if nothing at all changed does it retry once. If that also changes nothing, it replies `err launch not started`.

The whole command can take up to about 25 s. It never closes the app if that app is the target. Use `launch <TITLEID> keep` to skip both the close and the check.

## Notes from review

- `btn` returns only after the hold and an explicit release, so it blocks for up to 5 s.
- Button release and touch expiry are bounded in three ways: the kernel's own deadline, the server's release, and the firmware's emulation expiry. None of the three has been verified on hardware yet. After a test press, confirm with a screenshot that nothing is still held.
- `install` answers `promoter busy` if SceShell already has ScePromoterUtil loaded. The plugin deliberately never drives someone else's promoter instance.

## Power commands

`restart` and `reboot` both call `scePowerRequestColdReset`. The public user-mode ScePower API has no `scePowerRequestRestart`, so a soft reset is not available. `shutdown` calls `scePowerRequestStandby`. Each one replies `ok`, flushes the log, waits 500 ms and then acts. All three are refused while an install is running.

## On-screen banner (optional kernel module, UNTESTED ON HARDWARE)

`plusvita_remote_overlay.skprx` draws a two-line banner in the top-left corner over any app (preview: `overlay-preview.png`):
`REMOTE CONTROL ON` / `anyone on this network can access this Vita`. It shows only while `ux0:data/pvremote/enabled`
exists and the shell plugin is alive (its `status.txt` changed in the last ~16 s), and hides within ~2 s when
`ux0:data/pvremote/overlay.off`, `ur0:data/pvremote/disable` or `ux0:data/pvremote/disable` exists.

1. Copy it to `ur0:tai/plusvita_remote_overlay.skprx` over FTP.
2. Add `ur0:tai/plusvita_remote_overlay.skprx` at the END of `*KERNEL` in the config (commented line in `config-snippet.txt`). Full reboot.
3. Toggle: `vita_remote.py overlay off|on|status` (creates/deletes `overlay.off`; `status` also says whether the config loads the module).

Limits: drawn only on 960x544 A8B8G8R8 frames (games rendering at 720x408 or other formats get no banner); it is part of
the framebuffer, so **`shot`/`stream` capture it** (top-left 353x36 px) - run `overlay off` for clean captures.
Removal/recovery: delete the config line over FTP and reboot. If the console black-screens or boot-loops: hold **L** while
powering on (skips plugins), then remove the line with VitaShell (or create `ur0:data/pvremote/disable`, which the module
checks at start and every 2 s).

## Settings page toggle (optional, UNTESTED ON HARDWARE)

`plusvita_remote_settings.suprx` adds a "Vita Remote" row to Settings > Network. It creates or deletes `ux0:data/pvremote/enabled`; the change applies at the next restart. It loads only into the Settings app, separate from the shell and kernel modules.

The Vita Remote page also shows (untested on hardware; the enable row is verified on fw 3.73):
- Info rows read from `ux0:data/pvremote/status.txt` (written by the shell plugin every 5 s and on change): `Address: <ip>:5555` (hint: `python3 vita_remote.py ui --ip <ip>`), `FTP: <ip>:<port> user pv`, version/uptime/client/awake/battery/install, last `psp2core-*` dump. "unavailable" when the file is missing (plugin disabled or not running). It is refreshed when the page opens; a stale file from a crashed plugin can show old values.
- FTP server (on/off), Stay awake (Auto/Always/Never), Restart console (`Restart now`, refused while an install runs). Each appends one whitelisted line to `ux0:data/pvremote/cmd.txt`; the plugin runs it within ~1 s (deferred while a client is connected). Nothing is written while the status is unavailable, and leftover commands are deleted unrun at boot.
- No delete rows (crash dumps are cleared over FTP/VitaShell).

1. Copy it to `ur0:tai/plusvita_remote_settings.suprx` over FTP.
2. Uncomment the `*NPXS10015` lines in `config-snippet.txt` and add them to `ur0:tai/config.txt` (or `ux0:tai/config.txt` if that file exists).
3. Restart. Open Settings > Network.

An earlier attempt crashed Settings (C2-12828-1). If it happens again, recover:
- Remove the `*NPXS10015` / `plusvita_remote_settings.suprx` lines from the config over FTP, then restart.
- No FTP: hold **L** while powering on to skip plugins, then edit the config with VitaShell.
- Unrelated Settings crash after removal: also check other `*NPXS10015` plugins (Wi-Fi Turbo's page loads there too).

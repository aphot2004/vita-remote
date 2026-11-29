# Troubleshooting

IP addresses are examples. `vita-remote` means the app binary or `python3 client/vita_remote.py`.

## The app

| Problem | Fix |
|---|---|
| macOS: "cannot be opened because the developer cannot be verified" / "damaged" | The app is unsigned. Right-click > **Open** > **Open**, or `xattr -dr com.apple.quarantine "/Applications/Vita Remote.app"`. Check the download against `SHA256SUMS.txt` first. |
| Windows: SmartScreen "Windows protected your PC" | **More info > Run anyway**. Check `SHA256SUMS.txt` first. |
| Antivirus quarantines `VitaRemote.exe` | Packaged Python apps (PyInstaller) are sometimes flagged by heuristics. Verify the checksum, then allow the file, or run from source (`python client/vr_launch.py --open`). |
| Browser did not open | Copy the address printed in the app window (for example `http://127.0.0.1:8080/`) into your browser. |
| Port 8080 already in use | The app picks another free port automatically and prints it. To force one: start it from a terminal with `--port 8090`. |
| "Connect failed: Connection refused" or timeout | The Vita is asleep (sleep drops Wi-Fi), the plugin is off or not up yet, or the IP changed (DHCP). Wake the Vita, check the IP, wait for the plugin (below). |
| "auth failed" | The Vita has a `token.txt`: paste its whole content into Token, or delete `ux0:data/pvremote/token.txt` over VitaShell FTP and reboot to go back to open mode. |

## The Vita

| Problem | Fix |
|---|---|
| Lock screen after a restart | Remote launch does not work from the lock screen. Press PS on the Vita, use `vita-remote unlock` (learn it once with `unlock learn` while locked; not verified on hardware), or install [NoLockScreen](../README.md#optional-nolockscreen). |
| Slow boot | After a reboot the plugin can take **about 6 minutes** to come up (Wi-Fi, lock screen). `vita-remote wait-ready` waits up to 10 minutes. Do not reboot again meanwhile. |
| Plugin down / never answers | In VitaShell (SELECT = FTP, port 1337) read `ux0:data/pvremote/boot.log` and `kernel.log`. Check that `ux0:data/pvremote/enabled` exists, that `ur0:data/pvremote/disable` does not, and that the `plusvita_remote` lines are in the taiHEN config (`ur0:tai/config.txt`, or `ux0:tai/config.txt` if it exists). `vita-remote doctor` lists failing checks with fixes. |
| Wi-Fi drops, laggy stream | The Vita is 2.4 GHz only. Move closer to the router, try another channel, lower FPS / Stream size. `vita-remote netping` and the Perf tab show loss and jitter. The Vita drops Wi-Fi when it sleeps: use **Stay awake**. |
| Vita does not boot / crashes at boot | Hold **L** while powering on: taiHEN skips all plugins. Start VitaShell, press SELECT (FTP on port 1337), and restore `config.txt` from the backup (`ur0:tai/config.txt.bak-<time>`, or the copy in `~/.vita-remote/backups` / `%APPDATA%\vita-remote\backups`), or delete the `plusvita_remote` lines. |
| Want it off right now | Settings > Network > Vita Remote > off, or delete `ux0:data/pvremote/enabled` and restart, or create `ur0:data/pvremote/disable`. |
| Firmware shows 3.73 but my Vita is 3.65 | Normal: HENkaku reports 3.73 to apps. `doctor` and the Device panel show the real version. |
| Lost `token.txt` | VitaShell FTP (port 1337), download `ux0:data/pvremote/token.txt` again, or delete it and reboot: no token file means open mode (no password). |

More developer-level fixes: [GUIDE.md](GUIDE.md#troubleshooting).

# Third-party notices

Vita Remote's own code (plugin and client) is MIT licensed, see `LICENSE`. This file lists third-party material that ships with it or that it builds on.

## Shipped with Vita Remote

### VitaShell `head.bin` (GPL-3.0-or-later)
`dist/head.bin` is a data file, not code, and it is not linked into the plugin. It ships in the plugin bundle unchanged. Notice, copied from `dist/head.bin.NOTICE.txt`:

```
head.bin is a copy of resources/head.bin from VitaShell
(https://github.com/TheOfficialFloW/VitaShell, Copyright (C) 2015-2018 TheFloW),
licensed GPL-3.0-or-later. It is a data template only; it is NOT linked into
the plugin. Upload it to ux0:data/pvremote/head.bin only if you want to install
VPKs that do not contain sce_sys/package/head.bin themselves (most homebrew
VPKs do not). The plugin fills in TITLE_ID/CONTENT_ID and the digests itself.
```

Full GPL-3.0 text: https://www.gnu.org/licenses/gpl-3.0.txt. Source: https://github.com/TheOfficialFloW/VitaShell.

### font8x8 (public domain)
`plugin/overlay/font8x8.h` holds glyphs from https://github.com/dhepper/font8x8 (Daniel Hepper, based on Marcel Sondaar's IBM-PC font), public domain.

### zlib (zlib license)
The user plugin links zlib from the VitaSDK toolchain to unpack VPKs. zlib, Copyright (C) 1995-2024 Jean-loup Gailly and Mark Adler, https://zlib.net. License: https://zlib.net/zlib_license.html.

### VitaSDK and taiHEN (build toolchain and stub libraries)
The plugins are built with VitaSDK (https://vitasdk.org) and link its stub libraries and the taiHEN stubs (https://github.com/yifanlu/taiHEN, MIT). They run under HENkaku/Enso and taiHEN, which you install separately.

### Python runtime (packaged apps only)
The macOS, Windows and Linux apps are built with PyInstaller (https://pyinstaller.org, GPL-2.0 with a bootloader exception that allows distributing the built apps) and bundle the CPython runtime (PSF License, https://docs.python.org/3/license.html). The client itself uses only the Python standard library.

## References only (no code copied)

- **Wi-Fi Turbo** (MIT, https://github.com/juanjsebgarcia/vita-turbo-wifi): the Settings page technique in `plugin/settings/settings.c` (hooking `system_settings_core`, splicing a `<setting_list>`, string ids resolved through `scePafToplevelGetText`) is a port of Wi-Fi Turbo's approach. Attribution kept in that file's header.
- **PSVshell** (Electry), **PSVshellPlus** and **LOLIcon**: precedent for the overlay module's `SceDisplayForDriver` frame-buffer hook approach (`plugin/overlay/ovl_main.c`).
- **NoLockScreen** (TheOfficialFloW/VitaTweaks, GPL-3.0): optional, not bundled; see the README.

"PlayStation", "PS Vita" and related names are trademarks of Sony Interactive Entertainment. Vita Remote is not affiliated with or endorsed by Sony.

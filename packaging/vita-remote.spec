# PyInstaller spec for the Vita Remote app (all OSes). Run from the repo root:
#   pyinstaller --noconfirm --distpath release-out/app --workpath release-out/build packaging/vita-remote.spec
# macOS -> "Vita Remote.app" (windowed, onedir); Windows -> VitaRemote.exe, Linux -> vita-remote-linux-x86_64
# (onefile, console window shows the URL). Double-click = web UI; `<app> selftest|info|install-fresh ...` = CLI.
import glob, os, sys

ROOT = os.path.abspath(os.path.join(SPECPATH, os.pardir))
VERSION = os.environ.get("VR_VERSION", "2.2.0")
CLIENT = os.path.join(ROOT, "client")
mods = sorted(os.path.splitext(os.path.basename(p))[0] for p in glob.glob(os.path.join(CLIENT, "*.py")))
DIST = os.path.join(ROOT, "dist")
datas = [(p, "dist") for p in glob.glob(os.path.join(DIST, "*.s?prx"))
         + [os.path.join(DIST, n) for n in ("head.bin", "head.bin.NOTICE.txt", "config-snippet.txt", "INSTALL.md")]]
datas += [(p, "examples") for p in glob.glob(os.path.join(ROOT, "examples", "*"))]
datas += [(os.path.join(ROOT, n), ".") for n in ("LICENSE", "THIRD_PARTY_NOTICES.md")]

a = Analysis([os.path.join(CLIENT, "vr_launch.py")], pathex=[CLIENT], hiddenimports=mods, datas=datas,
             excludes=["tkinter", "unittest", "pydoc_data"], noarchive=False)
pyz = PYZ(a.pure)
name = {"win32": "VitaRemote", "darwin": "Vita Remote"}.get(sys.platform, "vita-remote-linux-x86_64")

if sys.platform == "darwin":
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=name, console=False, upx=False)
    coll = COLLECT(exe, a.binaries, a.datas, name=name, upx=False)
    app = BUNDLE(coll, name=name + ".app", bundle_identifier="io.github.vita-remote.app", version=VERSION,
                 info_plist={"CFBundleShortVersionString": VERSION, "CFBundleVersion": VERSION,
                             "LSMinimumSystemVersion": "11.0", "NSHighResolutionCapable": True})
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name=name, console=True, upx=False)

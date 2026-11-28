#!/usr/bin/env python3
"""`init <dir>`: scaffold a VitaSDK app project wired to this client (stdlib, any OS).

  init <dir> [--name NAME] [--tid ABCD12345] [--force]

Writes (existing files are kept and listed as skipped, --force overwrites): CMakeLists.txt, src/main.c (printf +
log lines to ux0:data/<TID>.log, which `applog` and `log -f --app` read), sce_sys/NOTES.txt, tests/smoke.json,
tests/perf.json, Makefile and justfile (build run watch test ci log crash), .vscode/tasks.json + launch.json,
.github/workflows/hil.yml (hardware-in-the-loop on a self-hosted runner, calls `ci`), .gitignore, README.md
(CLion/CMake notes). The generated build has NOT been compiled here (no VitaSDK in the test environment).
"""
import json, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

VR_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vita_remote.py")


class InitError(Exception):
    pass


CMAKE = """cmake_minimum_required(VERSION 3.10)
if(NOT DEFINED CMAKE_TOOLCHAIN_FILE)
  if(DEFINED ENV{VITASDK})
    set(CMAKE_TOOLCHAIN_FILE "$ENV{VITASDK}/share/vita.toolchain.cmake" CACHE PATH "toolchain file")
  else()
    message(FATAL_ERROR "Set VITASDK or pass -DCMAKE_TOOLCHAIN_FILE=<vitasdk>/share/vita.toolchain.cmake")
  endif()
endif()
project(@NAME@ C)
include("$ENV{VITASDK}/share/vita.cmake" REQUIRED)

set(VITA_APP_NAME "@NAME@")
set(VITA_TITLEID  "@TID@")
set(VITA_VERSION  "01.00")
set(CMAKE_C_FLAGS "${CMAKE_C_FLAGS} -Wl,-q -Wall -O2 -std=gnu11")

# cmake -DCRASH_TEST=ON: TRIANGLE+SQUARE calls through a NULL pointer, to try `crash --symbols build`
option(CRASH_TEST "crash on TRIANGLE+SQUARE" OFF)

# the .elf keeps the symbols: `vita_remote.py crash --symbols build` finds it here
add_executable(${PROJECT_NAME}.elf src/main.c)
if(CRASH_TEST)
  target_compile_definitions(${PROJECT_NAME}.elf PRIVATE CRASH_TEST=1)
endif()
target_link_libraries(${PROJECT_NAME}.elf SceLibKernel_stub SceIofilemgr_stub SceCtrl_stub)

vita_create_self(${PROJECT_NAME}.self ${PROJECT_NAME}.elf)
vita_create_vpk(${PROJECT_NAME}.vpk ${VITA_TITLEID} ${PROJECT_NAME}.self
  VERSION ${VITA_VERSION}
  NAME ${VITA_APP_NAME}
  # FILE sce_sys/icon0.png sce_sys/icon0.png   # see sce_sys/NOTES.txt
)
"""

MAIN_C = """/* @NAME@: smallest useful Vita app for the vita-remote loop (no vita2d, no graphics).
 * Every log line goes to stdout and to ux0:data/@TID@.log, which `vita_remote.py applog @TID@` and
 * `vita_remote.py log -f --app @TID@` read (format: "[ms since start] LEVEL text"). */
#include <psp2/ctrl.h>
#include <psp2/io/fcntl.h>
#include <psp2/kernel/processmgr.h>
#include <psp2/kernel/threadmgr.h>
#include <stdarg.h>
#include <stdio.h>

#define TITLE_ID "@TID@"
#define LOG_PATH "ux0:data/" TITLE_ID ".log"

static void logf_(const char *lvl, const char *fmt, ...)
{
	char msg[256], line[320];
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(msg, sizeof msg, fmt, ap);
	va_end(ap);
	int n = snprintf(line, sizeof line, "[%u] %s %s\\n", (unsigned)(sceKernelGetProcessTimeWide() / 1000), lvl, msg);
	if (n <= 0)
		return;
	if (n >= (int)sizeof line)
		n = sizeof line - 1;
	fputs(line, stdout);
	SceUID fd = sceIoOpen(LOG_PATH, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_APPEND, 0777);
	if (fd >= 0) {
		sceIoWrite(fd, line, n);
		sceIoClose(fd);
	}
}

int main(void)
{
	SceCtrlData pad;
	unsigned last = 0, ticks = 0;

	sceCtrlSetSamplingMode(SCE_CTRL_MODE_DIGITAL);
	logf_("INFO", "boot ok (%s)", TITLE_ID);
	for (;;) {
		sceCtrlPeekBufferPositive(0, &pad, 1);
		if (pad.buttons != last) {
			logf_("INFO", "buttons 0x%08x", pad.buttons);
			last = pad.buttons;
#ifdef CRASH_TEST
			if ((pad.buttons & (SCE_CTRL_TRIANGLE | SCE_CTRL_SQUARE)) == (SCE_CTRL_TRIANGLE | SCE_CTRL_SQUARE)) {
				logf_("ERROR", "crash test: calling NULL");
				((void (*)(void))0)();
			}
#endif
			if ((pad.buttons & (SCE_CTRL_START | SCE_CTRL_SELECT)) == (SCE_CTRL_START | SCE_CTRL_SELECT))
				break;
		}
		if (++ticks % 300 == 0)
			logf_("INFO", "tick %u", ticks / 300);
		sceKernelDelayThread(16000);
	}
	logf_("INFO", "bye");
	sceKernelExitProcess(0);
	return 0;
}
"""

SCE_SYS = """sce_sys: LiveArea assets (all optional for a homebrew test build, the VPK builds without them).

  sce_sys/icon0.png                        128x128 PNG, the bubble icon
  sce_sys/pic0.png                         960x544 PNG, background shown on the start screen (optional)
  sce_sys/livearea/contents/bg0.png        840x500 PNG
  sce_sys/livearea/contents/template.xml   LiveArea layout (see the VitaSDK samples)

To include them, uncomment the FILE lines in CMakeLists.txt, e.g.
  FILE sce_sys/icon0.png sce_sys/icon0.png
  FILE sce_sys/livearea/contents/bg0.png sce_sys/livearea/contents/bg0.png
  FILE sce_sys/livearea/contents/template.xml sce_sys/livearea/contents/template.xml
Title ID: 9 characters A-Z0-9 (4 letters + 5 digits by convention); keep @TID@ unique among your installed apps.
"""

SMOKE = {"name": "smoke", "steps": [
    {"do": "unlock"},
    {"do": "launch", "title": "@TID@"},
    {"do": "wait", "secs": 3},
    {"do": "assert_log_contains", "text": "boot ok", "source": "app:@TID@"},
    {"do": "assert_no_crash"},
    {"do": "assert_fps", "min": 1, "secs": 2}]}
PERF = {"secs": 5, "min_fps": 1, "max_frame_ms": 500, "max_cpu": 95}

MAKEFILE = """# Hardware-in-the-loop helpers: every target calls vita_remote.py.
# Needs VITA_IP and VITA_TOKEN_FILE (or VITA_TOKEN) in the environment. PY / VR can be overridden:
#   make run PY=python VR=path/to/vita_remote.py
PY ?= python3
VR ?= "@VR@"
NAME = @NAME@
TID = @TID@
VPK = build/$(NAME).vpk

.PHONY: build run watch test ci log crash clean

build:
@T@cmake -S . -B build
@T@cmake --build build

run: build
@T@$(PY) $(VR) run $(VPK) $(TID)

watch:
@T@$(PY) $(VR) watch build/ $(TID)

test:
@T@$(PY) $(VR) test tests/smoke.json --out build/test-report

ci: build
@T@$(PY) $(VR) ci $(VPK) $(TID) --suite tests --perf tests/perf.json --symbols build --out build/ci --bundle-on-fail

log:
@T@$(PY) $(VR) log -f --app $(TID)

crash:
@T@$(PY) $(VR) crash --symbols build

clean:
@T@cmake -E remove_directory build
"""

JUSTFILE = """# just <target>. Needs VITA_IP and VITA_TOKEN_FILE (or VITA_TOKEN) in the environment.
py := "python3"
vr := "@VR@"
name := "@NAME@"
tid := "@TID@"

build:
    cmake -S . -B build
    cmake --build build

run: build
    {{py}} "{{vr}}" run build/{{name}}.vpk {{tid}}

watch:
    {{py}} "{{vr}}" watch build/ {{tid}}

test:
    {{py}} "{{vr}}" test tests/smoke.json --out build/test-report

ci: build
    {{py}} "{{vr}}" ci build/{{name}}.vpk {{tid}} --suite tests --perf tests/perf.json --symbols build --out build/ci --bundle-on-fail

log:
    {{py}} "{{vr}}" log -f --app {{tid}}

crash:
    {{py}} "{{vr}}" crash --symbols build

clean:
    cmake -E remove_directory build
"""

WORKFLOW = """# Hardware-in-the-loop CI on a self-hosted runner that sits next to a Vita (Wi-Fi, same LAN).
# Runner setup: VitaSDK installed (VITASDK set), python3, a checkout of vita-remote, and repository
#   variables/secrets: VITA_IP (variable), VITA_TOKEN (secret, the contents of ux0:data/pvremote/token.txt),
#   VITA_REMOTE_PY (variable, absolute path of vita_remote.py on the runner).
# One device = one job at a time (concurrency group). Exit codes of `ci`: 0 pass, 1 test/golden/perf failure,
# 2 crash, 3 infrastructure (see docs/CI.md in vita-remote).
name: vita-hil
on:
  workflow_dispatch:
  push:
    branches: [main]
  pull_request:
concurrency:
  group: vita-device
  cancel-in-progress: false
jobs:
  hil:
    runs-on: [self-hosted, vita]
    timeout-minutes: 30
    env:
      VITA_IP: ${{ vars.VITA_IP }}
      VITA_TOKEN: ${{ secrets.VITA_TOKEN }}
    steps:
      - uses: actions/checkout@v4
      - name: Build
        run: |
          cmake -S . -B build
          cmake --build build
      - name: Test on the Vita
        run: python3 "${{ vars.VITA_REMOTE_PY }}" ci build/@NAME@.vpk @TID@ --suite tests --perf tests/perf.json --symbols build --out ci-out --junit ci-out/junit.xml --bundle-on-fail
      - name: Upload results
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: vita-ci
          path: ci-out
"""

GITIGNORE = """build/
ci-out/
vita-ci-*/
vita-test-*/
vita-bundle-*.zip
*.vpk
*.self
*.elf
.cache/
compile_commands.json
"""

README = """# @NAME@

VitaSDK app, title id `@TID@`, wired to vita-remote (`@VR@`).

    export VITA_IP=<vita ip> VITA_TOKEN_FILE=<path to token.txt>     (Windows: set ...)
    make run        build, install over Wi-Fi, launch, tail the log, crash summary
    make watch      redeploy on every new build/*.vpk
    make test       tests/smoke.json (JUnit + HTML in build/test-report)
    make ci         the unattended pipeline: install, launch, tests/, perf thresholds, crash check
    make log        live `log -f` of ux0:data/@TID@.log
    make crash      symbolized report of the newest dump (needs build/@NAME@.elf)

`just <target>` does the same with the justfile. No make on Windows: run the commands in the Makefile directly.

## VS Code
`.vscode/tasks.json` has the same targets (Terminal > Run Task; "build" is the default build task) and
`.vscode/launch.json` a "Vita: build + run" entry (F5, needs the Python extension). There is no on-device debugger:
after a crash use the task "crash report".

## CLion / CMake
Open the folder as a CMake project. Settings > Build > CMake: CMake options
`-DCMAKE_TOOLCHAIN_FILE=$VITASDK/share/vita.toolchain.cmake`, environment `VITASDK=<your vitasdk>`.
For "Run": add a Shell Script (or Python) run configuration that runs `make run` (or
`python3 @VR@ run build/@NAME@.vpk @TID@`) with `VITA_IP` and `VITA_TOKEN_FILE` set, and make it depend on the
CMake build target `@NAME@.vpk`.

## Crash tooling
Configure with `-DCRASH_TEST=ON` and press TRIANGLE+SQUARE to crash on purpose, then `make crash`.
`python3 @VR@ crash-history` lists every crash seen with counts.

## CI
`.github/workflows/hil.yml` is an example for a self-hosted runner next to the Vita. Edit the variables it lists.
"""

TEXT = {"CMakeLists.txt": CMAKE, "src/main.c": MAIN_C, "sce_sys/NOTES.txt": SCE_SYS, "Makefile": MAKEFILE, "justfile": JUSTFILE,
        ".github/workflows/hil.yml": WORKFLOW, ".gitignore": GITIGNORE, "README.md": README}


def vscode(name, tid, vr):
    task = lambda label, args, **kw: dict({"label": label, "type": "process", "command": "python3", "args": [vr] + args,
                                           "problemMatcher": []}, **kw)
    tasks = [{"label": "configure", "type": "process", "command": "cmake", "args": ["-S", ".", "-B", "build"], "problemMatcher": []},
             {"label": "build", "type": "process", "command": "cmake", "args": ["--build", "build"], "dependsOn": ["configure"],
              "group": {"kind": "build", "isDefault": True}, "problemMatcher": ["$gcc"]},
             task("run", ["run", f"build/{name}.vpk", tid], dependsOn=["build"]),
             task("watch", ["watch", "build/", tid], isBackground=True),
             task("test", ["test", "tests/smoke.json", "--out", "build/test-report"]),
             task("ci", ["ci", f"build/{name}.vpk", tid, "--suite", "tests", "--perf", "tests/perf.json", "--symbols", "build",
                         "--out", "build/ci", "--bundle-on-fail"], dependsOn=["build"]),
             task("log follow", ["log", "-f", "--app", tid], isBackground=True),
             task("crash report", ["crash", "--symbols", "build"]),
             task("crash history", ["crash-history"])]
    launch = {"version": "0.2.0", "configurations": [
        {"name": "Vita: build + run", "type": "python", "request": "launch", "program": vr, "console": "integratedTerminal",
         "args": ["run", f"build/{name}.vpk", tid], "preLaunchTask": "build"}]}
    return {".vscode/tasks.json": json.dumps({"version": "2.0.0", "tasks": tasks}, indent=2) + "\n",
            ".vscode/launch.json": json.dumps(launch, indent=2) + "\n"}


def render(name, tid, vr=VR_PY):
    vr = vr.replace("\\", "/")
    files = {k: v.replace("@T@", "\t").replace("@NAME@", name).replace("@TID@", tid).replace("@VR@", vr) for k, v in TEXT.items()}
    sub = lambda o: json.loads(json.dumps(o).replace("@TID@", tid))
    files["tests/smoke.json"] = json.dumps(sub(SMOKE), indent=2) + "\n"
    files["tests/perf.json"] = json.dumps(PERF, indent=2) + "\n"
    files.update(vscode(name, tid, vr))
    return files


def default_names(path):
    base = re.sub(r"[^A-Za-z0-9_-]", "_", os.path.basename(os.path.abspath(path))).strip("_-") or "vita_app"
    letters = re.sub(r"[^A-Z]", "", base.upper())[:4].ljust(4, "X")
    return base, letters + "00001"


def init(rest, out=print):
    pos, opt, it = [], {"--name": None, "--tid": None}, iter(rest)
    force = False
    for a in it:
        if a in opt:
            opt[a] = next(it, None)
        elif a == "--force":
            force = True
        elif a.startswith("--"):
            raise InitError(f"unknown option {a}")
        else:
            pos.append(a)
    if len(pos) != 1:
        raise InitError("usage: init <dir> [--name NAME] [--tid ABCD12345] [--force]")
    name, tid = default_names(pos[0])
    name, tid = opt["--name"] or name, opt["--tid"] or tid
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", name):
        raise InitError("--name: letters, digits, _ - (max 40)")
    if not re.fullmatch(r"[A-Z0-9]{9}", tid):
        raise InitError("--tid: 9 characters A-Z0-9")
    made, skipped = [], []
    for rel, text in render(name, tid).items():
        p = os.path.join(pos[0], *rel.split("/"))
        if os.path.exists(p) and not force:
            skipped.append(rel)
            continue
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        made.append(rel)
    out(f"project {name} ({tid}) in {pos[0]}: {len(made)} files written" + (f", {len(skipped)} kept: {', '.join(skipped)}" if skipped else ""))
    out(f"next: cd {pos[0]}; export VITA_IP=... VITA_TOKEN_FILE=...; make run   (or just run)   -- VITASDK must be set; not compiled here")
    return made, skipped


def main(rest, out=print):
    try:
        init(rest, out)
    except InitError as e:
        out(str(e))
        return 64
    except OSError as e:
        out(f"init failed: {e}")
        return 2
    return 0


def selftest():
    import tempfile
    import vr_ci, vr_test
    with tempfile.TemporaryDirectory() as d:
        msgs = []
        proj = os.path.join(d, "My Game")
        made, skipped = init([proj, "--tid", "MYGM00001"], msgs.append)
        assert not skipped and {"CMakeLists.txt", "src/main.c", "Makefile", "justfile", ".vscode/tasks.json", ".vscode/launch.json",
                                ".github/workflows/hil.yml", ".gitignore", "README.md", "sce_sys/NOTES.txt", "tests/smoke.json",
                                "tests/perf.json"} == set(made), made
        rd = lambda r: open(os.path.join(proj, *r.split("/")), encoding="utf-8").read()
        assert "project(My_Game C)" in rd("CMakeLists.txt") and 'VITA_TITLEID  "MYGM00001"' in rd("CMakeLists.txt")
        assert '#define LOG_PATH "ux0:data/" TITLE_ID ".log"' in rd("src/main.c") and "@" not in rd("src/main.c")
        assert "boot ok" in rd("src/main.c") and "\\n" in rd("src/main.c")
        tasks = json.loads(rd(".vscode/tasks.json"))["tasks"]
        assert {t["label"] for t in tasks} >= {"build", "run", "watch", "test", "ci", "crash report"} and json.loads(rd(".vscode/launch.json"))
        assert all(t["args"][0].endswith("vita_remote.py") for t in tasks if t["command"] == "python3")
        mk = rd("Makefile")
        assert "\n\tcmake -S . -B build\n" in mk and not any(l.startswith("    ") for l in mk.splitlines())
        assert "\n\t$(PY) $(VR) ci $(VPK) $(TID) --suite tests" in mk and 'VR ?= "' in mk
        wf = rd(".github/workflows/hil.yml")
        assert "runs-on: [self-hosted, vita]" in wf and " ci build/My_Game.vpk MYGM00001 " in wf and "${{ secrets.VITA_TOKEN }}" in wf
        assert vr_ci.load_perf(os.path.join(proj, "tests", "perf.json"))["min_fps"] == 1
        name, steps, _ = vr_test.load_steps(os.path.join(proj, "tests", "smoke.json"))
        assert name == "smoke" and steps[1] == {"do": "launch", "title": "MYGM00001"} and steps[3]["source"] == "app:MYGM00001"
        for st in steps:                                               # every step kind exists in the runner
            assert hasattr(vr_test.Runner, "s_" + st["do"]), st
        # every client command the templates call exists in the client source
        src = "".join(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), f), encoding="utf-8").read()
                      for f in os.listdir(os.path.dirname(os.path.abspath(__file__))) if f.endswith(".py") and f != "vr_init.py")
        for text in (mk, rd("justfile"), rd("README.md"), rd(".github/workflows/hil.yml")):
            for cmd in set(re.findall(r"(?:\$\(VR\)|\"\{\{vr\}\}\"|vita_remote\.py\"?) (?:--\S+ \S+ )*([a-z][a-z-]+)", text)):
                assert f'"{cmd}"' in src or f"'{cmd}'" in src, cmd
        for c in ("run", "watch", "test", "ci", "log", "crash", "crash-history"):
            assert f'"{c}"' in src, c
        # re-run keeps edits; --force overwrites
        with open(os.path.join(proj, "src", "main.c"), "w") as f:
            f.write("mine")
        made, skipped = init([proj, "--tid", "MYGM00001"], msgs.append)
        assert not made and "src/main.c" in skipped and rd("src/main.c") == "mine"
        made, _ = init([proj, "--tid", "MYGM00001", "--force"], msgs.append)
        assert "src/main.c" in made and rd("src/main.c") != "mine"
        assert default_names("/x/ab")[1] == "ABXX00001" and default_names("/x/space shooter")[1] == "SPAC00001"
        for bad in (["a", "b"], [], [proj, "--tid", "abc"], [proj, "--name", "bad name"], [proj, "--nope"]):
            try:
                init(bad)
                raise AssertionError(bad)
            except InitError:
                pass
    print("vr_init selftest OK: scaffold (cmake, main.c, make/just, vscode, workflow, tests), commands verified against source, keep/force")


if __name__ == "__main__":
    selftest() if sys.argv[1:2] == ["selftest"] else print(__doc__)

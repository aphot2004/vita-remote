# vita-remote 2.0 — review report

Scope: static review only. Nothing here has run on a Vita. "Verified" below means checked in source, in the built ELF, or by host tests, never on hardware.

## 1. Design choices that remove risk

- **No hooks at boot.** Kernel `module_start` does three things: creates mutexes, checks safe mode, and resolves four exports. It installs no hook.
- **Screenshots need no display hook.** They use `ksceDisplayGetProcFrameBufInternal(-1, 0, index)`, which returns the current LCD framebuffer and its owner pid. Pixels are read with `ksceKernelCopyFromUserProc`, which returns an error on an unmapped address instead of faulting. Nothing is mapped, written or DACR-opened. We never touch Wi-Fi Turbo's `ksceDisplaySetFrameBufInternal` hook.
- **Buttons need no hook.** They use `ksceCtrlSetButtonEmulation`, SceCtrl's own emulation facility. Its documented sample-count expiry is not trusted on its own: the kernel keeps a 32-bit deadline and clears the emulation on the next syscall after it passes (`input_tick`), and the server sends an explicit release (`pvrButtons(0,0)`) after every hold. Real-hardware verification that nothing sticks is still required.
- **Touch uses two hooks**, on `sceTouchPeek` and `sceTouchRead`. They are installed only when the first `touch` command arrives.
- **Kernel exports outside turbo's proven import set are resolved at runtime.** That covers SceDisplay, SceCtrl, CopyFromUserProc and Sysroot (`module_get_export_func`). A missing NID disables one feature and returns `PVR_ERR_RESOLVE`; it does not stop the module from loading.
- **User module: nothing from SceNet, SceSysmodule, ScePromoterUtil or SceDriverUser is a link-time dependency.** All of it is resolved at runtime and checked for NULL before use.

## 2. Final ELF imports (from `vita-elf-create -v`)

### Kernel `plusvita_remote_kernel.skprx`: 20 imports, all STRONG

| Library (NID) | Functions | Why it is safe |
|---|---|---|
| taihenForKernel (0xCFE3E8C0) | taiHookFunctionExportForKernel, taiHookReleaseForKernel | taiHEN loads the plugin, so it is always present. |
| taihenModuleUtils (0x3EFE2349) | module_get_export_func | taiHEN library. Turbo imports the same library (`module_get_offset`). |
| SceSysmemForDriver (0x6F25E18A) | ksceKernelCopyFromUser, ksceKernelCopyToUser | Turbo uses both on 3.60–3.74. Not in the db/363 override list. |
| SceSysclibForDriver (0x7EE45391) | memset, snprintf, vsnprintf, __aeabi_uldivmod | Turbo uses this library (and 64-bit division) on 3.60–3.74. |
| SceThreadmgrForDriver (0xE2C40624) | Create/Delete/Lock/UnlockMutex, GetSystemTimeWide | Used by turbo. Not overridden in db/363. |
| SceIofilemgrForDriver (0x40FD29C7) | ksceIoOpen/Close/Write/Lseek/Mkdir/Getstat | Used by turbo, except Getstat, which is in the same driver library and not overridden in db/363. |

If any of these NIDs were missing on some firmware, the `.skprx` load would fail. The user module would then fail to load too, because it imports SceVitaRemote STRONG. That is a fail-closed outcome; it does not crash.

### Kernel runtime-resolved (NIDs from vita-headers db/360)

All are resolved exactly once, in `screen_init` / `input_init` (thread context). The shot, button and touch paths never retry a lookup and never log; a missing export is just a NULL pointer, which gives an error code.

| Module / library / function | NID | Used for | If missing |
|---|---|---|---|
| SceDisplay / SceDisplayForDriver 0x9FED47AC / ksceDisplayGetProcFrameBufInternal | 0x3BC165EF | shot, fbinfo | `PVR_ERR_RESOLVE` |
| SceSysmem / SceSysmemForDriver 0x6F25E18A / ksceKernelCopyFromUserProc | 0x605275F8 | shot pixel reads | `PVR_ERR_RESOLVE` |
| SceSysmem / **SceSysrootForKernel 0x3691DA45** / ksceKernelSysrootGetProcessTitleId | 0xEC3124A3 | title id in fbinfo/info | empty title. This is a ForKernel NID from db/360 only and may differ on 3.63+; it fails closed. |
| SceCtrl / SceCtrlForDriver 0x7823A5D1 / ksceCtrlSetButtonEmulation | 0x1E750326 | btn | `PVR_ERR_RESOLVE` |
| SceTouch / SceTouch (syscall lib) 0x3E4F4A81 / sceTouchPeek, sceTouchRead | 0xFF082DF0, 0x169A1D58 | touch (hooked) | `PVR_ERR_HOOK`; both hooks released |

### User `plusvita_remote.suprx`: link-time imports

| Library | Mode | Functions | Why it is safe |
|---|---|---|---|
| taihen (0x203D1A28) | STRONG | taiGetModuleInfo, taiGetModuleExportFunc | Provided by taiHEN in every process. |
| SceVitaRemote (0x046B8D96) | STRONG | pvr* (9) | Our kernel module. If it is absent, taiHEN refuses to load the user module. |
| SceLibKernel (0xCAE9ACE6), SceLibRng (0xF9AC7CF8) | weak | sceClib*, sceIo* wrappers, threads, RNG | Provided by libkernel, the first module of every process. `module_start` checks `imp_ok()` on the core ones and does nothing at all if any is unconnected. RNG is checked with `imp_ok` before use. |
| SceIofilemgr, SceThreadmgr, SceSysmem, SceModulemgr, SceProcessmgr, ScePower, SceAppMgr | weak | file I/O, delay/delete thread, memblocks, sw version, power tick, battery, cold reset, standby, DestroyOtherApp | Syscall libraries exported by kernel modules that are loaded before any user process exists, so they resolve at load. Every optional one is checked with `imp_ok()` before each call. |
| SceAppMgrUser (0xA6605D6F) | weak (fallback only) | sceAppMgrLaunchAppByUri | Resolved at runtime first from SceDriverUser. The weak stub is used only if `imp_ok()` confirms the loader connected it. |
| SceSysmodule (0x03FCF19D) | weak (fallback only) | Load/UnloadModuleInternal | Same pattern: runtime lookup first, then the weak stub only if `imp_ok()` confirms it. |

**Not imported at all:** SceNet (8 functions), ScePromoterUtil (4 functions). Both are resolved with `taiGetModuleExportFunc` by module name, library NID and function NID. SceNet is retried every 2 s until it resolves, and the table is published only when all 8 are present. ScePromoter is resolved only after it is loaded.

Also verified in the ELF:
- `nm -u` lists only `_start`, which is unused because `-nostartfiles` and taiHEN calls `module_start`.
- No malloc, free, sbrk or SceLibc symbols.
- newlib's `memcpy` and `memset` are thunks to `sceClibMemcpy` and `sceClibMemset`.
- zlib's allocator is replaced by a bump arena (`zcalloc`/`zcfree` in `unzip.c`).

## 3. Kernel entry points (SceVitaRemote syscalls)

All of them run in the caller's thread context, which is a syscall. Every pointer is a user pointer and is only accessed through `ksceKernelCopy{From,To}User[Proc]`. That family returns `<0` on a bad address. All take 4 or fewer arguments, so everything is passed in registers.

| Entry | Failure modes considered | Handling |
|---|---|---|
| `pvrPing` | none | Returns a constant. |
| `pvrStatus` | safe mode | Returns status bits only. |
| `pvrLogWrite(line,len)` | NULL, len ≤ 0, huge len, bad pointer, embedded newlines or NULs, deep syscall stacks | len is clamped to 200. Copy-in goes to a kernel stack buffer. `\n`, `\r` and NUL are replaced by spaces, so each call is one ring line. It appends to RAM only, with **no file I/O**. It returns 1 when the unflushed part of the ring exceeds 3/4; the user module then calls `pvrLogFlush`. |
| `pvrLogRead(out,cap,n)` | NULL, cap ≤ 0 or huge, n ≤ 0, wraparound, bad pointer | cap is clamped to 16 KiB. At most two copy-out segments. A copy error returns `PVR_ERR_COPY`. The mutex is always released. |
| `pvrLogFlush` | ux0 not mounted, write errors | The **only** syscall that writes files. Kernel files are otherwise written only at the end of `module_start` and in `module_stop`. Best-effort: tries ux0, then ur0. After 64 failures it stops retrying until the next explicit flush. The file is truncated past 256 KiB. |
| `pvrFbInfo(idx,out)` | idx not 0/1, export missing, no framebuffer, pid ≤ 0, kernel-owned buffer (pid 0x10005), paddr 0, NULL out | All return `PVR_ERR_NOFB` or another error code. Auto `shot` then falls back to the other index. Title id failure gives an empty title. |
| `pvrShotBand(idx,y0,n,out)` | bad y0/n, export missing, unknown pixel format, implausible width/height/pitch, misaligned base, address wrap, owner exits or frees the buffer mid-read, concurrent callers | Bounds check. Only A8B8G8R8 and A2B10G10R10 are accepted; anything else returns `PVR_ERR_FORMAT`. Limits: w ≤ 1920, h ≤ 1088, w ≤ pitch ≤ 4096, base 4-byte aligned, base+pitch·h·4 must not wrap. Each source row is one `CopyFromUserProc` of at most 7680 bytes into a static buffer, so per-call work with interrupts off is bounded. Output is one band of at most 16 rows (23 KB). The mutex wait has a 2 s timeout. Sample indices are always below w and h. |
| `pvrButtons(mask,ms)` | ms < 0 or > 5000, unknown bits, export missing, emulation expiry not honoured by firmware, concurrent callers | The mask is limited to 0x1FFFF. samples = ms·60/1000 + 1, so at most 301. `ms == 0` or `mask == 0` releases (buttons 0, 1 sample). Arm and clear both run under a mutex, with a 32-bit deadline. Every feature syscall calls `input_tick`, which clears expired holds and re-checks under the lock, so it cannot clear a newer press. The PS bit is only passed in kernelButtons. |
| `pvrTouch(x,y,ms)` | out-of-range values, hooks fail to install, safe-mode file appears later | Range check. Before hooking, the disable file is checked again (ux0 and ur0). Hooks are installed all-or-nothing. State is two 32-bit words: deadline (0 = off) and x|y<<16. They are written as deadline = 0, barrier, xy, barrier, deadline. The hooks only read them, so expiry cannot clobber a newly armed touch. `ms == 0` releases immediately. |

`module_start`: the first line goes to boot.log, then safe mode is checked. In safe mode every feature syscall returns `PVR_ERR_SAFE`, except ping, status and log.

`module_stop`: clears button emulation, releases the touch hooks, flushes the log.

## 4. Hooks (only two, both lazy)

Hooks on `sceTouchPeek` and `sceTouchRead`, through `taiHookFunctionExportForKernel(KERNEL_PID, "SceTouch", 0x3E4F4A81, nid)`:

- **Always continue first.** `TAI_CONTINUE` runs before anything else. The original return value is returned unchanged, even when the patch fails.
- **No allocation, no logging, no mutex, no blocking.** The hook does volatile reads, one `ksceKernelGetSystemTimeWide`, and at most 64 `ksceKernelMemcpyKernelToUser` calls of 20 bytes each.
- **When it does nothing:**
  - ret ≤ 0
  - port ≠ 0 (front panel only)
  - NULL data
  - injection is off or has expired (the hook never writes state)
- **Short buffers.** It writes at most min(ret, nbufs, 64) buffers, and only reportNum plus report[0], at offsets 12..31 of each 144-byte SceTouchData. If the caller passes a kernel pointer, CopyToUser rejects it and nothing is written.
- **Recursion.** The hook calls nothing that can reach SceTouch again.
- **Chaining.** taiHEN chains hooks, so another plugin's touch hook still runs. We release only our own hook UIDs.
- **Coexistence with Wi-Fi Turbo.** It hooks SceDisplay and SceWlanBt; we hook neither. Our module name (`plusvita_remote_kernel`), library (`SceVitaRemote`), mutex names (`Pvr*`) and memblock name (`PvrInstall`) are all distinct from turbo's.

## 5. User module failure modes

- **Boot.** `module_start` does no networking:
  1. checks the core imports with `imp_ok`
  2. writes boot.log
  3. returns if `ux0:` **or** `ur0:data/pvremote/disable` exists
  4. returns if not inside SceShell
  5. returns if the `enabled` file is missing
  6. returns if `pvrPing` or the safe-mode status fails
  7. starts one thread at priority 0xA0 with a 16 KiB stack

  The thread sleeps 5 s, which follows turbo's lesson that early SceNet use can wedge the boot. It never calls `sceNetInit`.
- **Network.** Listener problems:
  - Socket, bind or listen errors are retried every 3 s.
  - An accept error recreates the listener (Wi-Fi drop, suspend).
  - Timeouts: 15 s before auth, 300 s idle, 30 s send.
  - Lines are limited to 255 characters, then `err line too long` and the connection closes.
  - One client at a time, backlog 1.
- **Auth.** Token handling:
  - The token is 16–64 characters of [0-9A-Za-z_-] from token.txt.
  - On first run it is generated with `sceKernelGetRandomNumber`. If the RNG is unavailable, the server refuses to start rather than use a weak token.
  - An invalid token.txt is never overwritten; the server just does not start.
  - Comparison has no early exit: the lengths and every byte are XORed together. 64-character tokens work.
  - A failed auth replies `err auth`, sleeps 1 s and closes.
  - The token is never logged.
- **Shot.** The first band is fetched before the `ppm` header, so an early failure becomes a clean `err`. A later failed band is sent as black to keep the stream length, and the failure is logged.
- **Power.** Reply, flush the log, wait 500 ms, then act. Refused while an install is running.

## 6. VPK install (`install`, `istatus`)

The sequence: validate the path → worker thread (priority 0xB0, 32 KiB stack) → remove `ux0:temp/pkg` → allocate one 256 KiB memblock → extract → head.bin → promote → free memblock → remove `ux0:temp/pkg`. The cleanup runs on every path, including failures and cancel from `module_stop`.

| Threat | Handling (host-tested in `plugin/test/run.sh` unless noted) |
|---|---|
| Path argument abuse | The path must start with `ux0:`, contain no `..`, no `//`, no backslash and no spaces or control characters, be at most 200 characters, end in `.vpk`, and not be inside `ux0:temp/pkg` (compared without case). (tested) |
| Second install while one runs | `err busy`. The previous worker thread is reaped before a new one starts. |
| Zip path traversal (`../x`, `/abs`, `a//b`, `.`, `\`, `:`, control characters) | **Pass 1** validates every central-directory name before any byte is written, and rejects the whole archive. (tested: evil.vpk and abs.vpk write nothing) |
| Zip bomb or lying sizes | Pass 1 sums the declared uncompressed sizes; the cap is 3 GiB. Pass 2 aborts as soon as inflate output exceeds the declared size of an entry, and requires exact size plus CRC at the end. (tested: bomb.vpk, crc.vpk) |
| ZIP64, multi-disk, encrypted, methods other than stored/deflate, more than 20000 entries | Rejected with a reason. |
| Truncated or non-zip file | The EOCD must sit exactly at the end. All offsets are bounds-checked against the central directory and the file size. (tested: notzip.vpk, trunc.vpk) |
| Memory | No heap. zlib uses a bump arena inside the memblock, reset for each entry. If the memblock allocation fails, the install fails with `err`. |
| Disk full, partial install | A write error aborts the install and removes `ux0:temp/pkg`. The promoter is only called after a fully verified extraction, so a partial tree is never promoted. If the promoter fails partway, the result code is logged. What the system leaves behind in that case is decided by ScePromoterUtil and is **unknown**. |
| Missing head.bin | Generated from `ux0:data/pvremote/head.bin` (the VitaShell template, GPL-3.0, shipped as a separate data file) using the documented VitaShell digest procedure. This is our own implementation; no VitaShell code was copied. Template offsets are bounds-checked. (tested against an independent Python model) |
| param.sfo | The parser bounds-checks every offset. TITLE_ID must be 9 characters of A-Z0-9. CONTENT_ID is optional. |
| Promoter | **Already loaded by someone else (e.g. SceShell)** → `err promote: promoter busy (already loaded in SceShell)`. We never call `Init`/`Exit` on an instance we did not load. Otherwise it is loaded with `sceSysmoduleLoadModuleInternal(0x80000024)`, resolved, used (`Init`, `PromotePkgWithRif(path, 1)`, `GetResult`, then `Exit` only after our own successful `Init`) and unloaded. |

Error codes as clients see them (printed as unsigned hex):

| Code | Name | Meaning |
|---|---|---|
| 0x81ffffff | ARG | bad argument |
| 0x81fffffe | SAFE | safe mode is on |
| 0x81fffffd | RESOLVE | a firmware export is missing |
| 0x81fffffc | FORMAT | unsupported framebuffer format |
| 0x81fffffb | NOFB | no framebuffer configured |
| 0x81fffffa | COPY | a memory copy failed |
| 0x81fffff9 | BUSY | busy |
| 0x81fffff8 | HOOK | touch hooks could not be installed |

Codes 0x80xxxxxx are Sony error codes passed through unchanged.

## 6b. Built-in FTP server (`user/ftp.c`, `user/ftppath.c`)

**Host-tested** by `plugin/test/run.sh`:
- unit tests of the splitter, sandbox and listing format
- the real `ftp.c` compiled on the Mac over BSD sockets, driven by Python ftplib

| Area | Failure modes considered | Handling |
|---|---|---|
| Port collisions | Port 2121 or the requested port is busy; another app (VitaShell, vitacompanion on 1337) starts its FTP later | We bind without SO_REUSEADDR, so an occupied port fails instead of being shared. On EADDRINUSE we try +1..+10; any other bind error stops the attempt. The reply reports the port actually bound. We only ever hold our own port, so later servers on 1337 are unaffected. The 1337 probe was removed (L3), along with its `sceNetConnect` import. (tested: a port occupied by Python makes us take +1) |
| Session accounting | Re-USER or a second PASS after login, disconnect | `awake_session` +1 only on the first successful PASS. A re-USER while logged in gives it back (-1), and disconnect gives back -1 only if still logged in, so the increments and decrements always pair (H1; tested: it leaked 1–2 sessions on the previous build, and now stays at 0). |
| Auth | Anonymous login, guessing, logging secrets, holding the slot without logging in | Unauthenticated connections are closed with `421` 30 s after connect (M2; tested with a 2 s test build), and only authenticated activity refreshes the idle auto-off timer. Note that `ftp on` with the token is **full trust**: ur0: stays writable on purpose so plugin files and ur0:tai can be edited (review item L2 skipped by request). User must be `pv`; the password is ftp.token if present, else the main token. Comparison has no early exit. A failure costs 1 s, and 3 failures close the connection. Every command except USER/PASS/QUIT/FEAT/SYST/NOOP/OPTS needs login. The PASS line buffer is zeroed after use, the password is never logged, and it is wiped from memory when the server stops. An invalid ftp.token refuses `ftp on` and never falls back silently. (tested) |
| Traversal and partitions | `..`, `/x/../../os0:`, `\`, stray `:`, unknown devices, over-long paths, system partitions | `ftp_resolve` rejects any `..` component instead of climbing, and only lets the first component be `dev:` from an allowlist. System devices are hidden unless `ftp on unsafe`, which is logged to boot.log. Writes need `writable` and at least one component below the device. Path limit 255; line limit 383. After an over-long line, everything up to the next newline is discarded, so its tail is never run as a command (L1; tested: a split long line ending in `DELE` does not delete). (unit- and e2e-tested) |
| PASV data hijack | Another host connects to the announced passive port before the client | The control peer's IPv4 is recorded at accept. A data connection from any other address is closed and logged, and we keep waiting for the real client until the 10 s deadline; the listener stays one-shot (H2; tested with a connection from the machine's LAN address; it failed on the previous build). Limit: this cannot tell apart two processes on the **same** client machine (same IP). |
| Partial transfers | Client disconnects, Wi-Fi drops, disk full, `ftp off` mid-transfer | One fixed 64 KiB buffer. Each send/recv waits in 1 s timeouts; 30 s without progress aborts. Upload interrupted → `426`, and the partial file is kept so the client can resume with `REST` + `STOR`. Write error → `452`. Every file and socket is closed on every path. (REST/APPE tested) |
| Thread teardown | `ftp off` while a client is connected or a transfer runs; module_stop | One FTP thread (16 KiB stack, priority 0xB8) owns every FTP socket. Listener and data listener use NBIO polling; control and data sockets use 1 s timeouts, and the thread checks `g_stop` every loop and every 64 KiB chunk. `ftp off` joins within 5 s. Only if that times out does the caller close the listener sockets as a last resort, mirroring `server_stop`, and wait 3 s more (M3). If it still has not stopped, it reports `err ftp still stopping`. (tested: off with a client attached joins in under 4 s and the port refuses connections afterwards) |
| Memory | SceShell headroom; allocation failure | The 64 KiB transfer buffer is a memblock allocated at `ftp on` and freed when the FTP thread exits (M4). If the allocation fails, `ftp on` returns `err ftp no memory for the 64 KiB buffer (0x…)` and binds nothing (tested). Static .bss is about 29 KB, plus the 16 KiB FTP stack while on. No per-transfer growth. Listings are streamed line by line with at most 20000 entries. |
| Main server isolation | FTP starving the protocol server | FTP has its own thread. The main server only runs `ftp on/off/status`; off waits at most about 8 s and status does not block. |
| Imports | New SceNet functions | Only `sceNetGetsockname` is resolved at runtime (`net_resolve_ftp`); it is not required by the main server's table. `sceIoRename` (libkernel) is guarded by `imp_ok`. `sceKernelGetProcessTimeWide` was added to the core `imp_ok` check in `module_start`. |

FTP-specific open risks (hardware needed):
- **Timeout error codes.** Vita's error code for an SO_RCVTIMEO expiry is assumed to be EAGAIN (0x80410123) or ETIMEDOUT (0x8041013C). If it differs, each control or data wait ends as an error: sessions drop instead of idling.
- **NBIO inheritance.** Whether accepted sockets inherit SO_NBIO is unknown, so we explicitly clear it on each accepted socket.
- **PASV address.** It is taken from `getsockname` on the control socket and has not been checked behind NAT.
- **Vita filesystem behaviour.** `sceIoDread` on ux0: behaves as on the Mac shim only by assumption. Rename across devices fails (reply 550).
- **Root device detection.** `grw0:` / `imc0:` detection uses `sceIoDopen("dev:")`; on some setups this could be slow or return a false positive.

## 6c. Stay awake (`user/awake.c`)

- **Mechanism.** Only `sceKernelPowerTick(SCE_KERNEL_POWER_TICK_DISABLE_AUTO_SUSPEND)`, every 10 s. It restarts the auto-suspend timer and nothing else. No OLED tick, so the screen dims and turns off normally. No `sceKernelPowerLock`, so there is nothing to undo of Wi-Fi Turbo's: it uses the same stateless tick. The tick is issued whether the screen is on, dimmed, off or on the lock screen, so the plugin's Wi-Fi link survives those states.
- **Policy, v2.2.** `auto` (default) ticks while an authenticated main client or FTP login exists, and for a grace period after the last one leaves.
  - The grace is 300 s by default, set with `awake grace <0-3600>`. The CLI client opens one connection per command, so the grace is what keeps a working session alive between commands.
  - `on` ticks until `awake off`, ignoring the inactivity cap. `off` never ticks.
  - Each session source has its own counter, written only by its own thread.
- **Charging no longer releases the hold.** On hardware (v2.1), a charging Vita on the lock screen auto-suspended about 1 min after the last command and dropped Wi-Fi, after logging `awake: released: charging`. That release had been copied from Wi-Fi Turbo, whose purpose differs. Charging is now informational only: `awake status` shows `power=ac|battery battery=<pct> charging=0|1`. Cost: while a client is connected, or during the grace, a charging Vita does not enter standby, so it can stop short of 100 % until the hold ends.
- **When ticking is released:**
  - **Power button.** In any mode, a ScePower callback sees `BUTTON_POWER_PRESS` and stops ticking. If we were ticking and no `SYSTEM_SUSPEND` arrives within 3 s, we call `scePowerRequestSuspend` once; turbo requests at 2 s and wins when active. `APP_RESUMING` before sleeping, or a resume, re-arms ticking. If the callback cannot be registered, we never tick.
  - **Inactivity cap (auto only).** After 30 min with no client command or transfer progress, ticking stops and this is logged. This guards against a leaked session count.
- **Thread.** 8 KiB stack, priority 0xBC. Create or start failures are logged and surfaced as `thread=failed(0x…)` and `awake=off(no thread)`. The thread waits in `sceKernelDelayThreadCB`.
- **Host-tested:**
  - 5 min grace edges, and `awake grace` set / range / 0
  - charging does not release, and `status` shows the power state
  - inactivity cap in auto, ignored in `on`
  - power press / screen back on / suspend / resume, in auto and in `on`
  - the thread ticks, then requests exactly one suspend after a press while ticking
  - join on stop
- **Risks.**
  - **Tick on 3.73.** Not verified that the tick alone keeps a charging, locked Vita awake.
  - **Music.** A power press during music while we are ticking puts the Vita to sleep; turbo would let the music play on.
  - **Idle `on` mode.** `awake on` keeps the console awake until `awake off`, a power press, or reboot, including on battery.

## 6d. `launch` closes the running app first (`user/launch.c`)

`launch <TITLEID>` closes the running app first, so the system does not show "The following application will close". It uses killapp's `sceAppMgrDestroyOtherApp`, which the lead verified on hardware.

**Hardware bug fixed.** On 3.73, `launch PLVTB0001` with VitaShell running returned `ok` and closed VitaShell, but the console ended on LiveArea. VitaShell's framebuffer disappears immediately while its teardown continues, and a launch sent during the teardown is silently dropped. The old code launched on the first framebuffer change.

**New sequence**
1. **Target already running.** If the target already owns a framebuffer, nothing is closed.
2. **Close and wait.** Close the running app, then wait, bounded at 5 s, until all of these hold:
   - no framebuffer slot shows the old app;
   - the owners have been unchanged for 1 s;
   - at least 2.5 s have passed since the close, if an app was running.

   If title ids are unavailable, this is a fixed 3 s wait instead.
3. **Launch and watch (v2.2: more tolerant).** For up to 10 s, any of these counts as started:
   - the target appears in **any** framebuffer slot;
   - **any** framebuffer owner changes from the snapshot taken just before the launch;
   - the running-app list changes (`sceAppMgrGetRunningAppIdListForShell`, resolved at runtime from SceDriverUser with a weak fallback behind `imp_ok`).

   An app starting behind the lock screen counts this way, even though the shell keeps the display. Only if nothing at all changed for the whole window is the launch sent once more. If nothing changes after that either, the reply is `err launch not started`.
4. **Cost.** At most about 25 s on the protocol thread; the client timeout is 30 s.
- **Lock-screen bug fixed (v2.2).** Right after boot on the lock screen, `launch VITASHELL` returned `err launch not started`, because the old check only accepted the target as a framebuffer owner. Now the running-app list proves the start.
- **`keep`.** `launch <TITLEID> keep` skips the close and the check.
- **Replies.** `ok` / `err launch 0x…` / `err launch not started`.

**Host test (`plugin/test/launch_test.c`).** Drives the real `launch.c` against a simulated system on a virtual clock. The simulation reproduces the race: the framebuffer vanishes at once, teardown lasts 2 s, and a launch during teardown is dropped. Cases:
- **Negative control:** a copy of the previous algorithm leaves the target not started.
- the race case starts with one launch
- a 7 s teardown is recovered by the retry
- only the shell running
- target already running → not closed
- `keep`
- first launch dropped → retry
- never starts → exactly 2 launches, then `not started`, within the time bound
- launch error code passed through
- blind title ids
- lock screen: the display never changes but the app list does → ok with one launch
- lock screen with the app list unavailable → `not started` (documented limit)

**Risks (hardware needed)**
- **Teardown longer than about 12.5 s.** 2.5 s minimum wait + 10 s watch, then the retry: such a teardown makes the retry drop too, and the reply is `err launch not started`; just run `launch` again.
- **Too-tolerant success.** A framebuffer-owner change caused by something other than the target (for example, the shell redrawing as a different owner) is accepted as started. The app may then not have started even though the reply is `ok`. This is the price of not misreporting starts behind the lock screen.
- **Lock screen without the app list.** If the running-app list is unavailable and the lock screen keeps the display, the old false `not started` can still happen.
- **Title lookup.** Detection relies on the framebuffer owner's title id: on the lead's 3.73 the shell shows as `main`, and `-` means empty.

## 7. Firmware assumptions

- **All NIDs come from vita-headers db/360.** db/363 overrides some ForKernel libraries (Sysmem, Modulemgr, ThreadMgr, Processmgr, Excpmgr, IntrMgr). We link none of those. The single ForKernel function we use, `ksceKernelSysrootGetProcessTitleId` (SceSysrootForKernel), is runtime-resolved and only feeds the cosmetic title id; it may be absent on 3.63+. Kernel exports outside turbo's proven set are resolved at runtime, so they fail closed per feature.
- **Struct layouts come from vita-headers:**
  - SceDisplayFrameBufInfo is 0x2C bytes.
  - SceTouchData is 144 bytes, with reportNum at +12.
  - SceTouchReport is 16 bytes.
  - SceNetSockaddrIn is 16 bytes.
- **SceCtrl sampling is 60 Hz.** The button duration is counted in samples, so a game that changes the sampling cycle shortens or lengthens the firmware-side hold. The kernel deadline and the server's explicit release bound it anyway.
- **Head 0 is the LCD.** PS TV (HDMI is head 1) is not handled.

## 8. Open risks (need hardware to settle)

1. **Framebuffer index 0 vs 1.** Which index shows the foreground game, and which shows the shell or LiveArea, is unknown. `shot` with no index prefers whichever slot's `vblankcount` changes over 50 ms, otherwise index 0. Run `fbinfo` once on hardware with a game running and once in LiveArea to settle this.
2. **`ksceKernelCopyFromUserProc` on CDRAM framebuffers.** We rely on it failing safely for unmapped or non-readable pages, as its contract says; that is not verified on device. If a framebuffer is mapped GPU-only, `shot` returns `err shot 0x81fffffa` (PVR_ERR_COPY) instead of an image. The function disables interrupts for each row copy of at most 7.6 KB.
3. **PS button.** It is emulated only as a kernel button. Whether SceShell reacts to emulated PS presses is unknown.
4. **Touch coverage.** Only `sceTouchPeek` and `sceTouchRead` are hooked. Apps and shell code that use `sceTouchPeek2`, `Read2` or the Region variants will not see injected touches. Whether SceShell itself uses Peek or Read is unknown.
5. **App management from SceShell.** `sceAppMgrDestroyOtherApp` and `sceAppMgrLaunchAppByUri(0xFFFFF, "psgm:play?titleid=…")` come from app-side usage (VitaShell). From inside SceShell they may return an error code. Errors are reported; nothing is retried.
6. **ScePromoterUtil inside SceShell.** VitaShell calls it from its own app process after loading ScePaf. We assume SceShell already has ScePaf, and do not load or unload it. If SceShell keeps ScePromoterUtil loaded permanently, `install` will always answer `promoter busy`; that is by design, because we refuse to Init/Exit someone else's instance. Otherwise we load our own instance, and the risk of disturbing a concurrent system install remains. Avoid installing during PS Store or update downloads.
7. **SceSysmodule location.** If SceSysmodule is a kernel-backed syscall library, the runtime lookup fails and the weak-stub fallback is used. If both fail, `install` returns `err promote: ScePromoterUtil unavailable`.
8. **`module_stop` while a thread is inside a touch hook.** This is a theoretical use-after-unload. *KERNEL plugins are not normally stopped.
9. **Local attack surface.** The syscalls are reachable by any homebrew that imports SceVitaRemote, which gives screen read and input injection to local code. This is acceptable for a developer plugin; it is noted here so it is not shipped to end users.
10. **Kernel boot.log location.** At *KERNEL load time ux0 may not be mounted yet. The kernel then writes `ur0:data/pvremote/boot.log`. The ring buffer flushes to ux0 when the user module calls `pvrLogFlush`: at the end of its `module_start`, when SceNet is resolved, on near-full and at power/install events. Check both boot.log locations after a failed boot. Both boot.log files are truncated at boot once they exceed 32 KiB. For the same reason, `ur0:data/pvremote/disable` is the reliable safe-mode switch for the kernel module.
11. **`imp_ok` stub pattern.** Rejects the unconnected-stub signature `E24FC008 E3A0F000` (turbo's on-device observation). Also rejects the raw placeholder (first word is a small flags value, not an always-executed ARM instruction). A connected stub must start with an `0xE…` ARM instruction. Other firmware stub forms are not verified.
12. **Button release.** The kernel deadline only fires when some SceVitaRemote syscall arrives after it. The server always sends one (the explicit release), and the firmware's own sample-count expiry is the backstop if the server thread died mid-hold. Whether that firmware expiry really works, and whether the emulation clears on hardware, is unverified.

## 8b. Fixes from the second review (FTP/awake), applied

All are covered by regression tests in `plugin/test`. H1 and H2 were shown to fail on the previous build and pass now.

- **H1.** FTP awake-session pairing.
- **H2.** PASV peer check.
- **H3.** Awake thread priority 0xBC, with creation errors logged and surfaced.
- **M1.** Power button, charging and 30 min cap release.
- **M2.** 30 s login timeout; idle timer counts only authenticated activity.
- **M3.** Forced listener close after a join timeout.
- **M4.** The 64 KiB buffer is a memblock while FTP is on.
- **L1.** Discard to newline after an over-long line.
- **L3.** 1337 probe and `sceNetConnect` removed.
- **L2 skipped by request.** ur0: stays writable; FTP login is full trust.

## 9. Fixes from the independent adversarial review (applied)

- **HIGH-1.** The title-id export is in SceSysrootForKernel (0x3691DA45), not SceSysrootForDriver. Exports are now resolved once at init; there is no lookup or `klog` on the shot path.
- **MED-1.** Framebuffers owned by the kernel (pid 0x10005) or with paddr 0 are rejected.
- **MED-2.** Kernel logging is RAM-only. Files are written only on `pvrLogFlush`, at the end of `module_start` and in `module_stop`, or when `pvrLogWrite` reports the ring 3/4 full.
- **MED-3.** The user module also honours `ur0:data/pvremote/disable`.
- **MED-4.** Button holds are cleared by a kernel deadline (`input_tick`) and by an explicit release from the server. The firmware expiry is no longer trusted alone.
- **MED-5.** We never Init/Exit a ScePromoterUtil we did not load; that case reports `promoter busy`.
- **LOW.** Five smaller fixes:
  - token compare is full-length and accepts 64-character tokens
  - the scratch-dir check ignores case and `//` is rejected
  - `imp_ok` rejects raw placeholders
  - boot.log is capped at 32 KiB
  - touch state is two atomic 32-bit words that the hooks never write

## 10. Hostile re-read: issues found and fixed before delivery

- **VPK inside the scratch directory.** A VPK under `ux0:temp/pkg/` would have been deleted before extraction. Such paths are now rejected.
- **Wrong failure stage.** `istatus` reported `cleanup` as the failing stage. It now records the actual stage before cleanup runs.
- **Inflate loop.** Rewritten in the standard refill/inflate form. Every pass consumes input or produces output, or ends with an error, so it cannot spin.
- **Launch import.** `sceAppMgrLaunchAppByUri` lives in SceAppMgrUser, a library of the user module SceDriverUser, not in a syscall library. It is now resolved at runtime first, with the weak-stub fallback only behind `imp_ok`.
- **Touch patch layout.** The packed struct is now pinned to 20 bytes with `_Static_assert`.
- **Old first attempt.** All of it was removed from `plugin/`: the per-app SceCtrl hooks, the Settings page and the `-nostdlib` + SceLibc weak stubs. It was moved to `/tmp/pvr_old`.

## 11. Hostile review, 2026-11-26 (multi-client server, new commands, Mac tooling)

Scope: `user/{server,unlock,sysinfo,metrics,status,popup,crash,apps,sys,perf,stream}.c`, `kernel/{threads,input,main}.c`, `settings/settings.c`, `client/{vr_ui,vr_tf,vr_tools,vr_sync,vr_dev,vr_test}.py`, `tools/deploy.sh`. Static review plus host tests; nothing deployed, device untouched. Crash/psp2dmp parser also fuzzed (ASAN+UBSAN, ~18k mutated dumps of the 3 fixtures, no finding; sub-buffers of its single memblock are not individually guarded by ASAN, so the bounds were also re-derived by hand).

### Findings and fixes (all have a regression check in `plugin/test/run.sh` or `client/vita_remote.py selftest`)

| # | Sev | Where | Finding | Fix |
|---|---|---|---|---|
| 1 | High (LAN DoS) | `server.c` serve/read_line | An unauthenticated client held one of the 3 slots for 15 s **per received byte** (up to LINE_MAX bytes, about an hour). Three trickling sockets locked every real client out with `err busy`. | Unauthenticated reads now have a 5 s per-recv timeout and an 8 s total deadline (`Conn.dl`, `AUTH_TIMEO_US`/`AUTH_DEADLINE_US`, overridable for tests). `server_e2e.py` trickles 1 byte/0.3 s and must be cut off; verified to fail without the fix. |
| 2 | High (token leak, local) | `vr_ui.py` `/connect` | With the token loaded from `--token-file`, any local process could `POST /connect {"ip": "<its own host>"}` (Host/Origin checks only stop browsers). The UI then sent `auth <token>` to that address. | A stored token is only used for loopback/RFC1918/link-local addresses (`lan_ip`). A token typed into the form is still accepted for any IP. Test: `ui.token` set, `/connect 8.8.8.8` -> 502, no session. |
| 3 | Medium | `vr_tf.py` files `cat` | The Tests & Files tab could read `ux0:data/pvremote/token.txt` back into the browser, against the "token never goes back to the browser" rule. | `cat` refuses any path with a component containing "token" (case-insensitive). |
| 4 | Medium | `vr_sync.py` `check` | The "protected" list (`ux0:data/pvremote`, `ur0:data/pvremote`) compared case-sensitively, but ux0 is FAT: `rm`/`push` to `ux0:data/PVRemote/...` bypassed it (token deletion/overwrite via UI or CLI). | Compared case-insensitively, trailing dots/spaces stripped. Tested (also through the UI `rm`). |
| 5 | Medium | `vr_sync.py` `listdir` | Names from the FTP listing were used unchecked as local path parts in `pull`/`savedata backup` and remote parts in `rm`. A hostile or buggy server sending `../../x` or `a/b` writes outside the destination. | Names containing `/`, `\`, NUL, `..` or empty are dropped. Test with a fake server returning such names. |
| 6 | Low | `vr_ui.py` `/plugins` | Plugin name regex allowed a leading `-`, so `--backup-dir`/`--force`-style names were parsed by the CLI option loop (no protected-plugin bypass was possible, but options leaked into the argument list). | Name must start with `[\w./:]`. Both forms tested -> 400. |
| 7 | Low | `vr_tools.py` `bundle` | `ftp.names()` entries (device-controlled) became zip member names; `manifest.json` was written without token redaction. | Names must match `SAFE_ENTRY` (no `/`, `\`, leading dot); manifest passes through `redact`. |
| 8 | Low | `unlock.c` | `g_busy` was a plain check-then-set shared by the client command and the boot auto-unlock thread (both use `g_ub`). | `__sync_lock_test_and_set` / `release` in both places. |
| 9 | Low | `ftppath.c` `ftp_resolve` | An argument longer than 256 chars was silently truncated and the (valid) prefix path acted on (a DELE of a long name could delete a shorter existing file). | Over-long argument is refused. Test added to `ftp_test.c`. |
| 10 | Low | `apps.c` `applog` | Line-count parser multiplied a negative "error" value per digit (signed overflow, UB). | Sticky error flag. Test: huge digit string and `1x` -> usage error. |
| 11 | Low | `vr_ui.py` POST, `vr_tf.py` monitor tail | Negative `Content-Length` made `read()` wait for EOF (thread stuck); the CSV tail could read a half-written line (flaky selftest `KeyError: batt_pct`, seen once). | Length clamped to >= 0 and parsed safely; tail uses whole lines only. |
| 12 | Low | `tools/common.sh` | `curl -u pv:<token>` put the token on the command line (visible in `ps` to other local users during every deploy). | Login goes through `curl -K -` (config on stdin). `deploy_test.sh` asserts no `-u pv:` remains and that the config form parses. |

### Checked, no bug found
- Kernel `threads.c`, `input.c`, `main.c`: `max`, `n` and `pid` are range-checked before use; user buffers are only written through `ksceKernelMemcpyKernelToUser` and read through `MemcpyUserToKernel` into fixed kernel arrays (<= 24 B for touch, <= 200 B log line); static buffers are under mutexes; the kernel process is refused; touch hook patches only after the original returned > 0 and clamps `nbufs` to 64; deadlines are single 32-bit words. No unbounded stack buffers.
- `crash.c`: ELF header fields bounded (`phoff` <= 0x1000, `es` 32..64, `pn` <= 128), note walk checks `ns`, `dp` and `ds` against the segment before use, module/thread name scans are bounded to 31 chars of `[A-Za-z0-9_@ ]`; dump names reject `/ : \ ..`; inflate arena fixed at 64 KiB.
- `sysinfo.c`: no serial/PSN/MAC/BSSID/SSID is requested (netctl calls ask only link, RSSI, channel, IP, gateway; the buffer is zeroed afterwards); module list prints names only, sanitized.
- `status.c`/`settings.c`/`pvstatus.h`: `cmd.txt` is renamed, size-capped at 128 B, matched whole-line against 6 literals; stale file removed on first tick; `status.txt` values are filtered to printable ASCII before they reach the Settings strings.
- Web UI: whitelist is `fullmatch` with `re.A`, no `\s`/`.` in argument classes, so no newline/extra-word injection; Host and Origin pinned to the loopback origin (DNS rebinding and cross-site POST both 403), POST needs `application/json` (forces a preflight that is never answered); no `innerHTML`/`eval` anywhere; reports served under `default-src 'none'`.
- Race review with the single `g_lock`: every dispatch and the stream capture hold it; stream frame buffer is only touched by the owner thread; kernel screen/input paths have their own mutexes; `g_clients`/awake counting is under the lock.

### Residual risks (not fixed)
1. The protocol (5555) and the FTP login are cleartext: the token is visible to anyone who can sniff the LAN. Use a trusted network.
2. A LAN host can still keep the 3 slots busy by reconnecting every 8 s (`err busy` for others). A real fix needs evicting unauthenticated slots when full; not done because it needs cross-thread socket teardown that cannot be tested on the host shim.
3. An authenticated client that stops reading during `shot`/`log` holds `g_lock` until the 30 s send timeout, stalling other clients. Same for `fps` (<= 10 s), `launch` (~25 s), `btn`/`stick` holds (<= 5 s).
4. The web UI trusts every local process: any user on the Mac can reach 127.0.0.1:8080 and drive the Vita with the stored token (it cannot read the token any more). A per-launch secret in the URL/cookie would fix it; not done (single-user dev machine assumed).
5. `status.c` lists crash dumps from the awake thread without `g_lock`, sharing `crash.c`'s static name table with a client `crashes`; a race can garble one listing line, never memory.
6. `uninstall <TID>` (any `ux0:app` title except `NPXS*`), `restart`, `ftp on` need only the token (the UI asks for confirm on the destructive ones). Anything holding the token is full trust by design.
7. Unverified on hardware, unchanged: whether the 5 s auth timeout is long enough for a Vita on weak Wi-Fi (a client that cannot deliver `auth <token>` in 5 s is dropped; raise `AUTH_TIMEO_US` if that shows up), `ksceKernelMemcpyKernelToUser` rejecting kernel-range destinations (relied on, as before).

## 12. Correctness and quality review, 2026-11-26 (whole recent codebase)

Scope: every user-module file that now runs threads (`server status unlock metrics perf popup sysinfo stream crash apps sys awake`), kernel `threads.c input.c main.c`, `settings.c`, and the whole client (`client/*.py`, web UI, docs). Static review, host tests, a VitaSDK rebuild. Nothing was deployed or sent to the device.

### Plugin fixes (each has a regression check in `plugin/test/run.sh`)
| # | Sev | Where | Finding | Fix |
|---|---|---|---|---|
| 1 | Medium (SceShell crash) | `server.c` `mtouch/rtouch/stick`, `metrics.c` `threads`/`perf` cpu | `pvrTouchMulti`, `pvrStick` and `pvrThreads` are syscalls added after the first kernel module. If a new user module runs with an older skprx, those stubs are unconnected and a call jumps to 0 inside SceShell. | Each call site checks `imp_ok(pvrX)` first. A missing syscall now gives "err kernel module too old ..." (`perf` shows cpu `n/a`). `server_e2e.py` plays `pvrStick` as unconnected and expects the error. |
| 2 | Medium (race) | `status.c` `run_cmds`, `last_crash` | Settings-page commands (`ftp on/off`, `awake`) ran on the awake thread with no lock. The guard was "no client connected", so a client authenticating at the same moment could run `ftp on` twice (two FTP threads, a leaked memblock). The crash scan shared `crash.c`'s static table with a client `crashes` (§11 residual 5). | New `server_trylock()`/`server_unlock()` (`sceKernelTryLockMutex`, same SceThreadmgr library as Lock/Unlock, `imp_ok`-guarded). The commands and the crash scan run only while holding the server lock, and the tick is skipped when the lock is busy. It never blocks, so the power-button callback stays prompt. A client that is connected but idle no longer delays Settings commands. Test: lock busy means the command is deferred and nothing is scanned; lock free means it runs. |
| 3 | Low (SceShell starvation) | `metrics.c` `fps_thread` (priority 0x60) | If `sceDisplayWaitVblankStart` returned at once without blocking (display off, odd firmware), the sampler would spin for up to 30 s above SceShell's UI threads. | When the wait did not block for at least 1 ms, the thread sleeps 4 ms. Accuracy is unchanged because the next vblank is still at least 12 ms away. Not host-testable (no vblank on the host). |
| 4 | Low (module_stop) | `server.c` `server_stop` | The mutex was deleted even when a client thread had not ended within 3 s and could still lock or unlock it. | The mutex is kept while any slot is still alive. |
| 5 | Low (dead check) | `settings.c` `module_start` | `!sceIoOpen` on a weak stub address is always false (compiler `-Waddress`), so the module did not actually fail closed. | `stub_ok()`, the same test as `imp_ok`. The build now has no warnings. |
| 6 | Perf | `stream.c` | At scale 1 each row was copied pixel by pixel. | Now one `sceClibMemcpy` per row. The e2e test streams at scale 1. |

### Client fixes (host only; regression checks in `vita_remote.py`/`vr_tools.py`/`vr_ui` selftests)
- Medium: `Client.blob/text` took the reply length straight from `int()`. A negative or non-numeric length made it wait for EOF or crash; it now accepts digits only (`readn`). `VitaFtp.__enter__` leaked its socket and left the plugin FTP on when login failed; it now closes and sends `ftp off`.
- Low: the socket leaked when auth failed. `vr_screen` raised IndexError or struct.error on a truncated delta, a 5-byte header or a short PNG/PPM; these are now `ScreenError`. `/ref wait` with `timeout: NaN` spun a UI thread forever. A wrong JSON type dropped the connection; it now returns 502. `vr_sync.listdir` accepted names containing `:` (on Windows that means a drive change or an alternate data stream) and crashed on a non-numeric size. `vr_deploy.install_fresh` leaked its FTP socket and let `error_perm` escape. Every text `open()` now has an `encoding` (token files `utf-8-sig`, so a Notepad BOM is stripped).
- Dedupe: one PPM parser and PNG writer (`ppm_to_png` reuses `vr_screen`), one region parser (`parse_region`), and one merged `c.ok` passthrough table (a duplicate `nstop` branch could never run). Faster PNG decode for filter-0 rows and a faster `diff`; the results were checked to be identical.
- Docs: `docs/COMMANDS.md` was checked against the `server.c` dispatch and every `*_cmd` table. Fixed: `perf` is host-only, `install [popup|nopopup]`, `reboot`/`shutdown` are host-only. README's HW list matches CHANGELOG.
- Checked, no bug found: no `innerHTML`/`eval`; every POST goes through the Host/Origin check, JSON-only, and the `fullmatch` whitelist; GET routes only read.

### Checked, no bug found (plugin)
- Kernel `threads.c`: NIDs verified against the VitaSDK stub objects (lib 0xE2C40624, IdList 0xEA7B8AEF, Info 0x283807E2). The count is clamped to `max` before indexing the static `g_ids[64]`, every user write goes through `MemcpyKernelToUser`, and pid and max are validated. `input.c` and `main.c` are unchanged since §11. **The rebuilt skprx is byte-identical to the one already in `dist/` (sha1 6eeb2c4b...).**
- Stacks: client threads have 16 KiB; the worst path is `crash` (about 3 KiB: so/ss 1 KiB, dirent, summarize). The awake thread has 12 KiB (status_tick + ftp_on + crash list). The other threads use 8-16 KiB with small locals; the big buffers are static or memblocks.
- Lock order: there is a single user lock (`g_lock`). The kernel mutexes (screen, input, threads) are leaves with timeouts. Nothing holding `g_lock` waits for a thread that takes it (FTP, perf, uninstall, popup and unlock-auto never lock it). No deadlock.
- Runtime-resolved imports (SceNet, NetCtl, NotificationUtil, PromoterUtil, AppMgr) are all NULL-checked, and every weak import is `imp_ok`-guarded. `module_start` only does file checks, `pvrPing` and thread creation.
- `stream.c`: frame buffers are touched only by the owner thread, and the capture runs under `g_lock`. The `unlock.c` thumbnail sampling stays inside the band (max x 472, rows up to 272).

### Residual risks (unchanged unless noted)
1. §11 residual 3 (a slow reader holds `g_lock` for up to 30 s) and residual 2 (unauthenticated slot churn) are unchanged. Residual 5 is **fixed** (#2).
2. ~~`module_stop` does not stop the perf, uninstall, popup or unlock-auto threads.~~ Fixed 2026-11-27 (section 17): `onoff_shutdown()` stops all of them, for `module_stop` and for a live off.
3. `install_status` text is read by the status and popup threads while the install thread writes it. A torn line is possible, but no out-of-bounds read beyond adjacent static data.
4. Whether `ksceKernelGetThreadIdList` accepts a kernel destination buffer is unverified on hardware. If it does not, `threads` and cpu return an error (fail closed). How the loader treats a missing NID in the non-weak SceVitaRemote import (#1 assumes an unconnected stub) is also unverified. If the loader refuses the module instead, the plugin is simply idle.

### Binaries
Rebuilt from a clean `/tmp/pvr-review` through the `/tmp/vita-remote` symlink with no warnings. `run.sh`, `vita_remote.py selftest`, `vr_tools selftest` and `vr_dev selftest` all pass. Copied to `dist/`: user `87cb1170...`, settings `a3671867...`; the kernel is unchanged at `6eeb2c4b...`. **Not deployed.**

## 13. New read-only kernel calls `pvrFwInfo` / `pvrModules`, 2026-11-26 (Host only, NOT run on hardware)
Pattern of `threads.c` (new `plugin/kernel/procinfo.c`): no hooks, nothing written to any process, all firmware functions
resolved at runtime (missing = feature off, module still loads), static buffers under a mutex, output only through
`ksceKernelMemcpyKernelToUser`, kernel pid refused. Kernel strong imports unchanged (checked with `vita-elf-create -v`).
- `pvrFwInfo`: HENkaku hooks `ksceKernelGetSystemSwVersion` (SceModulemgrForDriver 0x5182E212, henkaku `plugin/kernel.c`)
  and rewrites `version`, so it cannot give the real fw. We read `current_fw_version`/`factory_fw_version` (+4/+8) of
  SceKblParam via `ksceKernelSysrootGetKblParam` (SceSysrootForKernel 0x3691DA45 / 0x9DB56D1F; that library is not in
  vita-headers db/363, i.e. unchanged on 3.63+). Header size must be 0x100 or 0x200, else PVR_ERR_FORMAT; user side drops
  implausible words (`si_fw_ok`). Risk: two aligned word reads of a sysroot-owned kernel structure; NULL-checked.
- `pvrModules`: SceModulemgrForKernel NIDs DIFFER between 3.60 (0xC445FA63: list 0x97CF7B4E, info 0xD269F915) and 3.63+
  (0x92C9FFC2: 0xB72C75A4, 0xDAA90093); both pairs are tried, a pair must resolve from one library. Flags (0xFF, 1) as
  taiHEN uses. Ids into a 256-entry static, count clamped; at most 64 described. Module path never leaves the kernel.
  Risk: module list/info are ForKernel calls on another process; a pid that is not a process should fail in the list call
  (as `ksceKernelGetThreadIdList` does); a module unloaded mid-walk is skipped.
- `memmap` skipped: SceSysmem exports only by-address lookups (`ksceKernelFindProcMemBlockByAddr`, `GetMemBlockInfo`), no
  enumeration. Walking sysmem internals or probing the address space is neither read-only-safe nor fw-independent.
- Old kernel + new user module: `imp_ok()` guards both syscalls -> `err kernel module too old ...`, sysinfo `fw_kernel=n/a`.
- Unverified on hardware: that the KBL param words are the real 3.65 (not rewritten elsewhere), the 3.63+ modulemgr NIDs on
  this 3.65 kernel, flags (0xFF,1) returning the app's own + shared modules, segment order text=0/data=1.
Binaries rebuilt from a fresh `/tmp/vr_k_build` via `/tmp/vr_k`; `run.sh` and `vita_remote.py selftest` pass. Copied to
`dist/`: user `bb28f89e...`, kernel `e13f2c21...`, settings `3f40eec0...` (source unchanged, rebuilt). **Not deployed.**

## 14. `inputrec` physical-input recorder, 2026-11-26 (Host only, NOT run on hardware)
`plugin/user/inputrec.c` + pure `inputrec_util.h` (host test `plugin/test/inputrec_test.c`). User module only; kernel untouched;
no hooks; no new link-time imports (checked: no SceCtrl/SceTouch symbols in the ELF).
- Imports: `sceCtrlPeekBufferPositive` (SceCtrl lib 0xD197E3C7, NID 0xA9C3CED6) and `sceTouchPeek` (SceTouch 0x3E4F4A81,
  0xFF082DF0) via `resolve_or_weak(..., NULL)` at `start`, NULL-checked; no ctrl = `err`, no touch = touch off.
- Thread `PvrInputRec` prio 0xA0, stack 0x2000 (~250 B of locals), 16.7 ms sleep per poll, exits on stop flag, 10 min, or
  full store. Store = one 0x50000 USER_RW memblock (20 000 x 16 B), allocated on first `start`, reused, freed by `clear` or
  module_stop (only after the thread is joined; a thread that does not exit keeps its memory). No allocation in the loop.
- Concurrency: commands run under the server's command lock; the writer publishes the count after a barrier, so `dump`
  while running reads complete events only. `stop` reports `err` if the thread does not end in 200 ms.
- Risks / unverified: (1) **focus**: SceShell's process is not given a game's input; expect `intercepted=` = `samples` in
  games, real data only on SceShell screens. (2) SceShell may sample digital-only: sticks could read centred; we do not
  change the sampling mode (it would alter SceShell). (3) whether the kernel module's injected input shows up (likely yes
  for buttons, so a replay can be re-recorded). (4) the PS bit = INTERCEPTED is ambiguous and is dropped by the client.
  (5) 320 KB of SceShell memory while a recording is held; `clear` returns it. (6) touch coordinates assumed 1920x1088.
- Client (`vr_session.py`, stdlib): device strings (log lines) only ever reach the page through `textContent`; the JSON
  blob escapes `</`. The report is a local file with no network access. The session folder holds no token (meta keeps the
  `info` line only).
Binaries rebuilt in a fresh `/tmp/pvr-ir`; `run.sh` and `vita_remote.py selftest` pass. Copied to `dist/`: user
`b842fe800ddb...`, kernel `716655fdb8d2...` (kernel source not touched by this change), settings `a3671867d862...`. **Not deployed.**


## 15. On-screen banner `plusvita_remote_overlay.skprx`, 2026-11-26 (Host only, NOT run on hardware)
`plugin/overlay/ovl_main.c` (kernel glue) + pure `ovl_draw.h`/`font8x8.h` (font8x8_basic, public domain; host test
`plugin/test/overlay_test.c`, preview `dist/overlay-preview.png`). Separate module, NOT in the default config; main kernel
module untouched (same sha `716655fdb8d2...`).
- Precedent: PSVshell (Electry), PSVshellPlus (GrapheneCt), LOLIcon hook SceDisplayForDriver 0x9FED47AC /
  `ksceDisplaySetFrameBufInternal` 0x16466675 and draw into `pParam->base` before TAI_CONTINUE in the caller's context;
  PSVshell writes with `ksceKernelMemcpyKernelToUser`. Head filter from PSVshellPlus: `head == ksceDisplayGetPrimaryHead()`
  (0xC8E554C5, resolved at start; missing = module does nothing). PSVshell/LOLIcon use `head != 0`; Wi-Fi Turbo's HUD
  (installed on this device) uses head 0 + a DACR override - not copied (we use the fault-safe user-copy calls instead).
- Imports (checked with `vita-elf-create -v`): taiHEN hook/release, module_get_export_func, SysmemForDriver CopyFromUser
  0xBC996A7A / CopyToUser 0x6D88EF8A (same NIDs the main kernel module uses on device), ThreadmgrForDriver
  Create/Start/Delay/WaitEnd/Delete (PSVshell uses the same), IofilemgrForDriver Getstat.
- Boot: module_start checks `ur0:data/pvremote/disable`, resolves the head function, starts thread `PvrOverlay` (prio 0x3C,
  stack 0x3000, PSVshell's values). No hook at boot: the thread installs it the first time the remote is active
  (enabled file + status.txt mtime changing), never retries after a failure, module_stop joins (5 s) and releases.
- Hook: reads `g_show`; draws only index 0, primary head, A8B8G8R8, exactly 960x544, pitch 960..4096, aligned non-NULL
  base, no address wrap. Per box row (49 rows x 701 px): CopyFromUser -> blend/text -> CopyToUser; any error aborts the
  frame. Static row buffer behind a ldrex/strex try-lock (concurrent call skips). No alloc, no block, no logging.
- Risks / unverified: (1) whether the hook always runs in the fb owner's context (PSVshell assumes it; if a kernel path sets
  another process's fb, the user-copy goes to the current process's VA - the same exposure PSVshell has). (2) cost: ~137 KB
  read + write of CDRAM per frame (reads may be uncached; maybe ~1 ms/frame) - measure fps with it on/off. (3) frames resubmitted
  without redraw get blended again (box goes darker/opaque; text unaffected); after `overlay off` stale banner pixels remain
  until the app redraws. (4) PSP emu (Adrenaline) frames are not excluded (PSVshell skips them); 960x544 ones get the banner.
  (5) shots/streams include the banner; no exclusion. (6) primary head value and SceShell's index-1 overlay plane covering it.
  (7) the user module's status.txt cadence is the liveness signal; if status.c stops writing, the banner hides.
Binaries rebuilt in a fresh `/tmp/pvr2`; `run.sh` and `vita_remote.py selftest` pass. Copied to `dist/`: overlay
`15b8712c34fa...`, user `84dddeb5a93e...` (adds `overlay` command); kernel/settings unchanged. **Not deployed.**

## 16. FTP hang under the web file manager (fw 3.65, user f409cd7b), 2026-11-26 (Host only, NOT run on hardware)
Supersedes the §6b rows "Partial transfers" and "Thread teardown" (1 s socket timeouts, close-listeners-only last resort).
- **Symptom (hardware).** After `client/vr_fm.py` drove uploads: requests timed out, `ftp status` = `state=on client=1`,
  the listener stopped accepting, every `ftp off` = `err ftp still stopping`, klog every ~13 s `thread did not stop in 5 s;
  closing its listeners` / `thread still running after forced close`; only a cold restart cleared it.
- **Root cause.** (1) The FTP thread only checked `g_stop` between *blocking* sceNet calls on the control and data sockets
  and relied on SO_RCVTIMEO/SO_SNDTIMEO (1 s) to wake up; the only FTP sockets proven to poll on hardware were the NBIO
  listeners. The hardware symptom (thread alive >8 s after `g_stop`, still `client=1`) means a control/data recv/send never
  returned. Read-only use never exposed it because curl/ftplib quit at once (recv returns 0); vr_fm keeps ONE session open
  between ops, so the thread sat in a control recv (or a data recv/send after a stall/lost FIN) indefinitely.
  (2) `ftp_shutdown`'s last resort closed only the listener + PASV listener, never the control/data socket the thread was
  blocked in, so it could never wake it; repeated `ftp off` then closed the same stale fd numbers again (they could belong
  to another thread's socket by then). (3) One session at a time with backlog 1 and a 300 s idle limit: a leaked or stalled
  session locked every new connection out for 5 min (vr_fm reconnects queued behind it -> more timeouts -> more `ftp off`).
  (4) Client side: `VitaFtp.__exit__` left the control socket open when `quit()` failed (stalled server), keeping (1) alive.
  Reproduced on the host: `ftp_test` built from the OLD ftp.c with `FTP_SHIM_NO_TIMEO=1` (shim accepts but never fires
  socket timeouts) gives exactly `err ftp still stopping (transfer finishing); retry` after 8.0 s, twice, with
  `state=on client=1`, clearing only when the client closes its socket; `ftp on` then answers `already on`.
- **Fix (`plugin/user/ftp.c`).** Every FTP socket is NBIO (set explicitly on each accepted socket) and every recv/send
  also passes `SCE_NET_MSG_DONTWAIT`; all waits are 5 ms polls that check `g_stop`, so no sceNet call can block and
  nothing depends on SO_*TIMEO. Limits: no progress 15 s -> 426/abort, PASV accept 10 s -> 425, logged-in idle 120 s,
  login 30 s. Sockets (listener, PASV, control, data, a waiting client) are globals closed only by an atomic swap
  (`close_sock` = `__atomic_exchange_n`, inline ldrex/strex, no new import), so each is closed exactly once by whoever
  gets there first. `ftp_shutdown` joins for 3 s, then closes ALL FTP sockets and waits 0.5 s; if the thread is still in
  a slow sceIo call it is left with `g_stop` set, exits by itself after that call, `reap()` deletes it, `ftp off` answers
  `ok ftp off (sockets closed; a file operation is finishing)`, status shows `state=stopping`, and `ftp on` refuses until
  it has exited (never two threads on the shared globals). Session preemption: a session idle for 10 s yields (`421`) to
  a client waiting in the backlog (listen backlog 4). Directory listing loop also checks `g_stop`.
- **Client.** `vr_tools.VitaFtp.__exit__` closes the socket if QUIT fails. `vr_fm` probes a reused session with NOOP
  after >1 s idle and reconnects instead of failing the op (the server may have preempted/idled it). Upload chunks use
  `REST off` + `STOR` instead of `APPE`, so a retried chunk can never be appended twice (a stray tail is caught by the
  final SIZE check). `tools/fake_ftpd.py` gained REST.
- **Tests.** `plugin/test/ftp_e2e_fm.py` (in `run.sh`, run with `FTP_SHIM_NO_TIMEO=1`; test build: accept/stall 2 s,
  idle 6 s, preempt 1 s): file-manager sequence on one session (MKD, empty STOR, 3 MB in 1 MB REST+STOR and APPE chunks,
  idempotent re-sent chunk, SIZE, overwrite via DELE+RNFR/RNTO, RETR verify, MLSD/LIST/MDTM, RMD non-empty refused, MLSD
  of a missing dir then NOOP), PASV never connected (425, session usable) and PASV then vanish, RST mid-STOR and
  mid-RETR, half-sent command + new client (preempted with 421), stalled STOR (426), 3 parallel clients x 6
  connect-per-op cycles, `ftp off` < 4 s with: idle logged-in client, streaming STOR, stalled STOR, RETR to a client that
  stopped reading, waiting for the data connection, unauthenticated client; each also checks port refused, sessions=0,
  buffer freed. Then the real `vr_fm.FM` + `VitaFtp` against the real server: mkdir, chunked upload, overwrite, rename,
  read, preempted session reconnects transparently, recursive delete, close turns FTP off. Against the OLD ftp.c it
  fails (off returns `err ftp still stopping` after 8 s; `ftp on` then `already on`). `run.sh` and
  `vita_remote.py selftest` pass; the old `ftp_e2e.py` passes unchanged (3 repeated runs, no flakes).
- **Follow-up (hardware, fb6f96ce deployed): `ftp off` 0.06 s and curl list 0.17 s, but the web file manager was slow.**
  klog: `client connected` 147.1 s, `client logged in` 182.1 s (35 s for USER/PASS), disconnected 199.9 s; first
  list timed out (40 s), second took 14 s. On the host, vr_fm's exact sequence (ftp on, connect/220, USER, PASS, OPTS MLST,
  PASV, MLSD, MKD, list) takes 5-50 ms per command with Vita would-block codes (0x80410123, same check as server.c's
  DONTWAIT path). No command waits on a timer, and none would fit 35 s of login: the longest timers are preempt 10 s and
  stall 15 s, and neither applies before login. Likely cause (by elimination, not proven on hardware): CPU starvation.
  The FTP thread ran at 0xB8, below the protocol server's client and stream threads (0xA0). With the web UI open, a
  `stream`/`shot` loop at 0xA0 that is CPU-bound (`stream_tick` never sleeps when a frame takes longer than its period)
  keeps the lower-priority FTP thread off the CPU, so each reply is late by seconds. curl alone has no stream, so it is
  fast. The original "requests timed out" before the hang fits the same pattern. Fix: FTP thread priority 0x9C
  (`FTP_PRIO`, above 0xA0). The FTP thread is I/O-bound (5 ms naps, network waits), so the stream loses little.
  Regression: `ftp_e2e_fm.py` checks the thread priority is below 0xA0 (the shim records it) and times every ftplib
  command of vr_fm's first ops (<0.5 s each, <2 s total, with the 1-2 s test timers, so any timer wait fails). Neither
  check can reproduce scheduler starvation on the host. **Verify on hardware**: time an FM list with the UI's live view
  off, then on. If it is still slow with the view off, starvation is not the cause. user `b0c85c50a8ce...`.
- **Binaries (first fix).** Fresh build in `/tmp/pvr-ftpfix`; copied to `dist/`: user `fb6f96ce1593...` (kernel `716655fdb8d2...`,
  settings `a3671867d862...`, overlay `15b8712c34fa...` rebuilt bit-identical, not changed). **Not deployed.**
- **Residual risk (hardware).** (a) Assumes NBIO + DONTWAIT return EAGAIN (0x80410123) on the Vita for accepted
  sockets; NBIO is proven only on listeners, DONTWAIT on recv by server.c. If send ignored both it could still block,
  but then `ftp off` still closes the socket and answers ok. (b) A sceIo call that never returns (failing card) cannot be
  interrupted; FTP stays `stopping` until it does. (c) The last-resort close from the server thread could, in a tiny
  window, hit an fd the FTP thread is about to use if it was reused meanwhile; it runs only after a 3 s stuck sceIo call.
  (d) 5 ms polling caps a single upload/download at roughly the socket buffer per 5 ms (several MB/s, above Vita Wi-Fi);
  measure on hardware. (e) Preemption drops a vr_fm/CLI session idle > 10 s when another client connects; vr_fm
  reconnects, other clients see `421`. (f) module_stop does not wait beyond 3.5 s for a thread stuck in sceIo.

### 15b. Overlay v2: diagnostics + relaxed filter, 2026-11-26 (Host only; v1 `15b8712c` drew nothing on hardware)
HW result for v1: module loads, no boot issue, prerequisites true, but no banner and no trace (v1 logged nothing; it never
used klog, so kernel.log could not show it). Re-review of v1 logic:
- Liveness: v1 declared alive on the 2nd poll after any successful stat (no observed change needed), so a fresh
  status.txt could not have hidden it unless ux0 stat failed. Disable check used `ur0:data/pvremote/disable` (correct
  path). v2 requires an observed mtime OR size change (pure `ovl_alive_step`, host-tested) and logs mtime/size/since.
- Most suspect: v1's frame filter `index == 0 && head == ksceDisplayGetPrimaryHead()`. Precedents disagree on the head
  (PSVshell/LOLIcon draw when head != 0, PSVshellPlus head == primary, Wi-Fi Turbo head 0) and PSVshell also draws index 1
  (SceShell's plane) outside games. v2 draws ANY head/index whose frame passes `ovl_classify` (format/size/pitch/base;
  bounds checks unchanged) and counts heads/indices seen. Primary head is now diagnostic only.
- Owner context: hook records `ksceKernelGetProcessId()` of the caller; compare with `fbinfo` pid. A copy error is counted
  with its code instead of silently aborting.
- New log `ux0:data/pvremote/overlay.log` (falls back to `ur0:` before ux0 is mounted, e.g. the module_start line), written
  only by module_start and the poll thread, one line per 2 s, truncated at 256 KB: prerequisites, hook install result
  (tai code), counters calls/drawn/hidden/null/fmt/size/pitchbase/copy/busy, head and index histograms, last
  head/index/fmt/w/h/pitch/base/pid/copy error.
- New imports vs v1: ksceIoOpen/Write/Close/Mkdir, ksceKernelGetProcessId, GetSystemTimeWide, snprintf, memset,
  `__aeabi_uldivmod` - all already imported by the main kernel module or Wi-Fi Turbo's HUD (signed ldivmod avoided).
- New risk: drawing on index 1 / other heads. Index 1 is SceShell's overlay plane over games, so the banner will also show
  over games through it; any head that passes the 960x544 A8B8G8R8 gate is drawn.
Binary: overlay `a324a63d0204...` (dist/). User/kernel/settings not re-copied by this change. **Not deployed.**

### 15c. Overlay v3: write-only, one head, smaller box, 2026-11-26 (Host only; v2 halved home-screen fps on HW)
HW v2 log: hook fires twice per flip (head 0 and head 1 alternate, every call index 1), primary head 0, drawn ~= calls;
home screen 56 fps -> 30.0 fps (2 vblanks/frame). Cause: per flip 2 x (49 rows x 701 px) read-modify-write of video memory
(~2 x 137 KB read + 137 KB write; reading the framebuffer is the slow part).
- v3 draws only `ovl_head_ok(head, prim)` (primary head, or head 0 if unresolved); the other head counts as `otherhead`.
  Primary head is sampled by the thread every 2 s (no call from the hook).
- Write-only: the box is pre-rendered once at module_start into a static 353x36 buffer (opaque 0xFF181818 box, amber
  line 1 at 2x, white line 2 at 1x, 1 px shadow) and the hook does one ksceKernelCopyToUser per row (36 x 1412 B =
  50.8 KB per flip, static_assert <= 80 KB). No framebuffer reads, no shared mutable buffer, no lock.
- Cost probe: every 64th draw is timed with ksceKernelGetSystemTimeWide; log line adds `draw_us avg/max/n` (reset each poll)
  plus `base_h0/h1` (whether both heads carry the same buffer).
- No new imports vs v2 except dropping CopyFromUser; divides are shifts / uint64 (only `__aeabi_uldivmod`, proven).
- Residual: line 2 at 8 px is small; banner is opaque (covers 353x36 px of the app); if head 0 stops being the visible head
  on some screen, `otherhead` rises and `drawn` stays 0 - the log shows it.
Binary: overlay `3f5fa8a85962...` (dist/). User/kernel/settings not touched. **Not deployed.**


## 14a. `inputrec start` -> "sceCtrlPeekBufferPositive unresolved" on fw 3.65 (fix), 2026-11-27 (Host only, NOT run on hardware)
- Root cause: SceCtrl and SceTouch are **kernel** modules; their user libraries (SceCtrl 0xD197E3C7, SceTouch 0x3E4F4A81) are
  syscall exports. `taiGetModuleExportFunc` from user land searches the caller's process, and SceShell's module list
  (`modules` on the device, read-only) has no SceCtrl/SceTouch, so the lookup can never succeed. NIDs were right
  (checked vs vita-headers db/360: PeekBufferPositive 0xA9C3CED6, sceTouchPeek 0xFF082DF0). §14's "no link-time
  imports" choice was the bug; HANDOFF rule 1 is about late-loaded *user* modules (SceNet), not syscall libraries.
- Fix: link `SceCtrl_stub_weak` + `SceTouch_stub_weak` (plugin/CMakeLists.txt, same pattern as SceDisplay) and take the
  stubs only after `imp_ok()`. Verified on the ELF (`vita-elf-create -v`, objdump): fstubs SceCtrl/0xA9C3CED6 and
  SceTouch/0xFF082DF0 with the weak flag 0x8, identical layout to the proven SceDisplay stub. If the loader ever leaves
  the stub unconnected, `start` now says `err inputrec: SceCtrl stub lib 0xD197E3C7 nid 0xA9C3CED6 ... not connected
  by the loader (stub=<addr> w0=<first word>)` instead of the generic message.
- Focus limit (unchanged, documented in §14): SceShell only gets SceShell's input; with a game in front, samples carry
  SCE_CTRL_INTERCEPTED (`intercepted=` in status). PeekBufferPositive2/Ext2 read the same per-process state (they add
  port/ext-pad data, not other processes' focus) - not added; recording game input needs a kernel-side reader
  (ksceCtrlPeekBufferPositive in plusvita_remote_kernel), out of scope here.
- Unverified on hardware: that the weak stubs connect in SceShell on 3.65 (expected: syscall libs exist since boot);
  stick values in SceShell (sampling mode), touch coordinates.
Binary: `/tmp/pvr-ir2/plusvita_remote.suprx` sha1 `1d3b9557762f...` (fresh build; includes another agent's in-progress
`sys.c`, so NOT copied to dist/: rebuild the user module after merging). Kernel/overlay/settings untouched. **Not deployed.**

## 17. "Off means off" audit and fix, 2026-11-27 (Host only, NOT run on hardware)

Requirement: when the plugin is off in Settings, nothing may cost battery or CPU. Switch = `ux0:data/pvremote/enabled`
(Settings toggle), overridden by safe mode (`ur0:`/`ux0:data/pvremote/disable`). New: `ur0:data/pvremote/enabled`
mirrors it for the overlay kernel module (ux0 is not mounted when kernel modules load); the user module keeps the
mirror in sync on every boot and on a live off, Settings writes/removes it too (best effort).

| Component | OFF at boot, before | OFF at boot, after | Switched off while running, before | after (within ~4 s) |
|---|---|---|---|---|
| User module (SceShell) | resident, no threads | **unloaded** (`SCE_KERNEL_START_NO_RESIDENT`); writes `status.txt` `state=off`, removes the ur0 mirror | everything kept running until restart | parked: no thread running, module stays loaded (cannot unload itself) |
| `PvrServer` accept thread + listener :5555 | not started | not started | running | listener closed, thread joined |
| `PvrClient` x<=3 + their sockets | - | - | running | sockets closed, threads joined (3 s each; a long `launch` finishes its command, then exits) |
| `PvrAwake` (1 s tick, `scePowerTick` every 10 s while held, power callback) | not started | not started | running | stops everything below, unregisters the callback, exits; no more power tick |
| status writer (`status_tick`, every 5 s) | - | one final `state=off` write | running | one final `state=off` write; pending `cmd.txt` dropped |
| `PvrFtp` + FTP sockets | - | - | kept if on | `ftp_shutdown` |
| `PvrInstall` / `PvrPopup` | - | - | kept | `install_stop` (cancel, 5 s join; closes popup) |
| `PvrUninst` | - | - | kept (also not stopped by module_stop) | joined (5 s; uncancellable promoter call otherwise finishes alone) |
| `PvrPerf` (netping/speedtest) + changed clocks | - | - | kept (also not stopped by module_stop) | cancelled + joined; clocks restored to saved values |
| `PvrUnlock` (boot auto-unlock) | - | - | kept (not stopped by module_stop) | 1 s stop granularity, joined |
| `PvrFps` sampler / `PvrInputRec` | - | - | kept | `metrics_stop` / `inputrec_stop` |
| live-view stream buffer | - | - | kept | freed by its client thread on disconnect |
| Kernel module (`plusvita_remote_kernel.skprx`) | no thread, no hook (mutexes + resolved pointers only) | unchanged (binary identical) | touch hooks if `touch` was used | unchanged: touch hooks stay until reboot (pass-through when no injection is pending) |
| Overlay module | thread polling every 2 s + `overlay.log` line per poll; hook once shown | **no thread, no hook** (ur0 mirror absent) | banner hidden, thread + log every 2 s kept | thread logs once and exits; hook (if installed) parked: first instruction chains on |

Live-off detection: no new thread. The awake thread (already waking once a second) stats the enabled file and the two
disable files every 2 s; two OFF reads in a row trigger `onoff_shutdown(1)` (`user/onoff.c`). Order: server first (no
client command can start a worker afterwards), then FTP, install/popup, uninstall, perf, auto-unlock, fps, inputrec; the
awake thread stops itself. `module_stop` uses the same function. Back ON = next restart (a live re-enable would need a
watcher thread, i.e. idle cost; not done).

Remaining cost when off: zero threads in both plugin modules. Parked overlay hook (only if the banner was shown this
boot): one load + branch per frame flip. Kernel touch hooks (only if `touch` ran this boot): pass-through. Kernel
module: no thread. Memory: kernel modules stay resident; a user module parked by a live off stays loaded (~100 KB in
SceShell) until restart.

Risks / not verified on hardware:
- `SCE_KERNEL_START_NO_RESIDENT` from a `*main` plugin (vitasdk documents it for plugins; Settings module already uses it on its fail path, also unverified). If the loader misbehaves, revert `IDLE` in `user/main.c` to `SCE_KERNEL_START_SUCCESS`.
- Live off from the awake thread: `server_stop` closing client sockets from another thread (same mechanism module_stop always used, never exercised on hardware).
- A client command racing the toggle within the same ~4 s could start FTP after `ftp_shutdown` if its client thread outlives the 3 s join (needs a >3 s command at that moment). Restart clears it.
- First boot after updating an existing install (install-fresh now writes the mirror): no ur0 mirror yet, so the overlay is off for that boot; the user module writes the mirror, the banner shows from the next boot. Whether SceSettings may write `ur0:` is unverified (the user module covers it at the next boot).
- Overlay hook is parked, not released, on a live off: releasing while another core may be inside the hook risks a use-after-free in taiHEN's chain.

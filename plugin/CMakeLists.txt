# vita-remote: plusvita_remote_kernel.skprx (*KERNEL) + plusvita_remote.suprx (*main).
#   export VITASDK=$HOME/vitasdk PATH=$VITASDK/bin:$PATH
#   cmake -S ~/vr/plugin -B /tmp/pvr2 -G Ninja && cmake --build /tmp/pvr2
# Build from a path WITHOUT spaces (vita-elf-create breaks on them).
cmake_minimum_required(VERSION 3.10)
if(NOT DEFINED CMAKE_TOOLCHAIN_FILE)
  if(DEFINED ENV{VITASDK})
    set(CMAKE_TOOLCHAIN_FILE "$ENV{VITASDK}/share/vita.toolchain.cmake" CACHE PATH "VitaSDK toolchain")
  else()
    message(FATAL_ERROR "Set VITASDK")
  endif()
endif()
project(plusvita_remote C)
include("${VITASDK}/share/vita.cmake" REQUIRED)
set(CMAKE_C_STANDARD 99)
set(CMAKE_C_EXTENSIONS ON)
add_compile_options(-Wall -Wextra -Wno-unused-parameter -O2 -fno-builtin-printf)

# ---- kernel module ----------------------------------------------------------
# Strong imports are limited to libraries the turbo kernel plugin already
# proves on 3.60-3.74 (Sysclib/Threadmgr/Iofilemgr/Sysmem ForDriver, taiHEN).
# Everything else (SceDisplay, SceCtrl, CopyFromUserProc, Sysroot) is resolved
# at runtime with module_get_export_func and fails closed per feature.
add_executable(plusvita_remote_kernel
  kernel/main.c kernel/klog.c kernel/screen.c kernel/input.c kernel/threads.c kernel/procinfo.c)
target_link_libraries(plusvita_remote_kernel
  taihenForKernel_stub
  taihenModuleUtils_stub
  SceSysmemForDriver_stub
  SceSysclibForDriver_stub
  SceThreadmgrForDriver_stub
  SceIofilemgrForDriver_stub)
target_link_options(plusvita_remote_kernel PRIVATE -nostdlib -nostartfiles)
vita_create_self(plusvita_remote_kernel.skprx plusvita_remote_kernel
  CONFIG ${CMAKE_SOURCE_DIR}/kernel.yml UNSAFE)
vita_create_stubs(pvr-stubs plusvita_remote_kernel ${CMAKE_SOURCE_DIR}/kernel.yml KERNEL)

# ---- overlay kernel module (optional, NOT in the default config) --------------
# "REMOTE CONTROL ON" banner drawn into the LCD framebuffer (overlay/ovl_main.c). Separate module so
# it can be added/removed under *KERNEL independently. Same proven import set as the main kernel.
add_executable(plusvita_remote_overlay overlay/ovl_main.c)
target_link_libraries(plusvita_remote_overlay
  taihenForKernel_stub
  taihenModuleUtils_stub
  SceSysmemForDriver_stub
  SceSysclibForDriver_stub
  SceThreadmgrForDriver_stub
  SceIofilemgrForDriver_stub)
target_link_options(plusvita_remote_overlay PRIVATE -nostdlib -nostartfiles)
vita_create_self(plusvita_remote_overlay.skprx plusvita_remote_overlay
  CONFIG ${CMAKE_SOURCE_DIR}/overlay/overlay.yml UNSAFE)

# ---- user module (SceShell) ---------------------------------------------------
# Link recipe from turbo's proven user module: -nostartfiles, taiHEN + our own
# syscall stub STRONG, system libraries WEAK. Only syscall-backed or
# libkernel libraries are linked at all (present in every process before any
# plugin); SceNet, SceSysmodule and ScePromoterUtil are resolved at runtime
# with taiGetModuleExportFunc (user/imports.c); SceSysmodule also has a
# weak fallback that is only called after imp_ok() confirms the loader
# connected it.
add_executable(plusvita_remote
  user/main.c user/ulog.c user/imports.c user/server.c user/install.c user/unzip.c user/sha1.c
  user/ftp.c user/ftppath.c user/awake.c user/launch.c user/stream.c user/perf.c
  user/crash.c user/apps.c user/sys.c user/popup.c user/status.c user/metrics.c user/unlock.c user/sysinfo.c user/inputrec.c user/onoff.c)
add_dependencies(plusvita_remote pvr-stubs)
target_link_libraries(plusvita_remote
  taihen_stub
  ${CMAKE_BINARY_DIR}/libplusvita_remote_kernel_stub.a
  SceLibKernel_stub_weak        # sceClib*, sceIo*, threads, RNG (libkernel)
  SceIofilemgr_stub_weak
  SceKernelThreadMgr_stub_weak
  SceSysmem_stub_weak           # memblocks, free memory
  SceKernelModulemgr_stub_weak  # sceKernelGetSystemSwVersion
  SceProcessmgr_stub_weak       # sceKernelPowerTick
  ScePower_stub_weak            # battery, cold reset, standby
  SceAppMgr_stub_weak           # launch / kill
  SceRegistryMgr_stub_weak      # sceRegMgrGet/SetKeyInt (syscall-backed)
  SceAVConfig_stub_weak         # brightness
  SceDisplay_stub_weak          # sceDisplayWaitVblankStart (fps sampler; imp_ok, else polls)
  SceCtrl_stub_weak             # inputrec: sceCtrlPeekBufferPositive (syscall lib; imp_ok)
  SceTouch_stub_weak            # inputrec: sceTouchPeek (syscall lib; imp_ok)
  SceSysmodule_stub_weak        # fallback only, behind imp_ok() (user/imports.c)
  z                             # inflate only; allocator supplied by unzip.c
)
target_link_options(plusvita_remote PRIVATE -nostartfiles -Wl,-Tdata=0x81100000)
vita_create_self(plusvita_remote.suprx plusvita_remote
  CONFIG ${CMAKE_SOURCE_DIR}/user.yml UNSAFE)

# ---- Settings page module (Settings app only, *NPXS10015) ----------------------
# Separate target: a bug here can only affect the Settings app. Remove from config to disable.
add_executable(plusvita_remote_settings settings/settings.c)
target_link_libraries(plusvita_remote_settings taihen_stub SceIofilemgr_stub_weak SceProcessmgr_stub_weak)
target_link_options(plusvita_remote_settings PRIVATE -nostartfiles -Wl,-Tdata=0x81100000)
vita_create_self(plusvita_remote_settings.suprx plusvita_remote_settings
  CONFIG ${CMAKE_SOURCE_DIR}/settings/settings.yml UNSAFE)

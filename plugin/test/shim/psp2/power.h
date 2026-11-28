#ifndef SHIM_POWER_H
#define SHIM_POWER_H
#include <psp2/types.h>
#define SCE_POWER_CB_SYSTEM_SUSPEND     0x00010000
#define SCE_POWER_CB_SYSTEM_RESUMING    0x00020000
#define SCE_POWER_CB_SYSTEM_RESUME      0x00040000
#define SCE_POWER_CB_APP_RESUMING       0x00800000
#define SCE_POWER_CB_BUTTON_POWER_PRESS 0x80000000
int scePowerRegisterCallback(SceUID cb); int scePowerUnregisterCallback(SceUID cb);
int scePowerIsPowerOnline(void); int scePowerGetBatteryLifePercent(void);
int scePowerIsBatteryCharging(void); int scePowerRequestSuspend(void);
#endif

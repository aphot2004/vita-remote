#ifndef PVR_KMOD_H
#define PVR_KMOD_H
#include "../common.h"

/* Resolve a kernel export at runtime; *out stays NULL on failure. */
int pvr_resolve(const char *mod, unsigned int libnid, unsigned int funcnid, void **out);
int pvr_safe_mode(void);

void screen_init(void);
void screen_fini(void);
int  screen_status(void);
int  screen_fbinfo(int index, PvrFbInfo *uout);
int  screen_band(int index, int y0, int nrows, void *uout);

void input_init(void);
void input_fini(void);
int  input_status(void);
void input_tick(void);
int  input_buttons(unsigned int buttons, int hold_ms);
int  input_touch(int x, int y, int hold_ms);
int  input_touch_multi(const uint32_t *xy, int n, int rear, int hold_ms);
int  input_stick(uint32_t packed, int hold_ms);

void threads_init(void);
void threads_fini(void);
int  threads_list(int pid, PvrThread *uout, int max, int *utotal);

void procinfo_init(void);
void procinfo_fini(void);
int  procinfo_fw(uint32_t *uout);
int  procinfo_modules(int pid, PvrModule *uout, int max, int *utotal);
#endif

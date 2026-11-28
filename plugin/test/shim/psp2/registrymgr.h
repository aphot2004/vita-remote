#ifndef SHIM_REGMGR_H
#define SHIM_REGMGR_H
int sceRegMgrGetKeyInt(const char *c, const char *k, int *v);
int sceRegMgrSetKeyInt(const char *c, const char *k, int v);
#endif

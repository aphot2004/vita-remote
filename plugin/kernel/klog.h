#ifndef PVR_KLOG_H
#define PVR_KLOG_H
void klog_init(void);
void klog_fini(void);
void klog(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
int  klog_raw(char tag, const char *msg, int len);   /* 1 = flush soon */
void klog_flush(void);
int  klog_read_user(char *uout, int cap, int nlines);
void bootlog(const char *msg);
void bootlog_trim(void);
#endif

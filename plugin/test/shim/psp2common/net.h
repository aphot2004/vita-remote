/* Host shim: Vita socket constants. SOL_SOCKET/RCVTIMEO/SNDTIMEO/REUSEADDR have
 * the same values as BSD; NBIO and the timeout value type are translated in
 * ftp_test.c. SceNetSockaddrIn has the BSD sockaddr_in layout. */
#ifndef SHIM_NET_H
#define SHIM_NET_H
#define SCE_NET_SOL_SOCKET   0xFFFF
#define SCE_NET_SO_REUSEADDR 0x0004
#define SCE_NET_SO_SNDTIMEO  0x1005
#define SCE_NET_SO_RCVTIMEO  0x1006
#define SCE_NET_SO_NBIO      0x1100
#define SCE_NET_MSG_DONTWAIT 0x0080
#define SCE_NET_AF_INET      2
#define SCE_NET_SOCK_STREAM  1
#define SCE_NET_INADDR_ANY   0
typedef struct { unsigned int s_addr; } SceNetInAddr;
typedef struct SceNetSockaddrIn {
	unsigned char sin_len, sin_family;
	unsigned short sin_port;
	SceNetInAddr sin_addr;
	unsigned short sin_vport;
	char sin_zero[6];
} SceNetSockaddrIn;
#endif

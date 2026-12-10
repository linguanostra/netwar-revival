CROSS_CC ?= i686-w64-mingw32-gcc
CFLAGS := -O2 -Wall -Wextra -Werror
LDFLAGS := -shared -Wl,--enable-stdcall-fixup

all: wsock32.dll

wsock32.dll: wsock32_proxy.c wsock32.def
	$(CROSS_CC) $(CFLAGS) $(LDFLAGS) -o $@ wsock32_proxy.c wsock32.def -lws2_32 -luser32

clean:
	rm -f wsock32.dll

.PHONY: all clean

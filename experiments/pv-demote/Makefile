CC ?= gcc
CFLAGS ?= -O2 -g
CFLAGS += -std=gnu11 -Wall -Wextra -Werror
OUT = .local
STATIC_OUT ?= ../../.local/42b/out
all: $(OUT)/pvcopyd $(OUT)/guest-copy $(OUT)/trx3 $(OUT)/guest-check
$(OUT):
	mkdir -p $@
$(OUT)/pvcopyd: pvcopyd.c pvcp.h | $(OUT)
	$(CC) $(CFLAGS) $(LDFLAGS) -pthread -o $@ pvcopyd.c
$(OUT)/guest-copy: guest-copy.c pvcp.h | $(OUT)
	$(CC) $(CFLAGS) -static -o $@ guest-copy.c
$(OUT)/trx3: trx3.c balloon-stats.h | $(OUT)
	$(CC) $(CFLAGS) -static -o $@ trx3.c
$(OUT)/guest-check: guest-check.c guest-balloon-check.c balloon-stats.h | $(OUT)
	$(CC) $(CFLAGS) -static -o $@ guest-check.c guest-balloon-check.c
$(OUT)/guest-kswapd: guest-kswapd.c | $(OUT)
	$(CC) $(CFLAGS) -static -o $@ guest-kswapd.c
static: $(OUT)/guest-copy $(OUT)/trx3 $(OUT)/guest-check | $(OUT)
	$(CC) $(CFLAGS) -static -pthread -o $(OUT)/pvcopyd.new pvcopyd.c
	mv -f $(OUT)/pvcopyd.new $(OUT)/pvcopyd
	install -D -m 755 $(OUT)/pvcopyd $(STATIC_OUT)/pvcopyd.new
	mv -f $(STATIC_OUT)/pvcopyd.new $(STATIC_OUT)/pvcopyd
check: all
	$(CC) $(CFLAGS) -pthread -o $(OUT)/test-core test-core.c
	$(OUT)/test-core
	python3 -m unittest -v test_pv.py
.PHONY: all static check

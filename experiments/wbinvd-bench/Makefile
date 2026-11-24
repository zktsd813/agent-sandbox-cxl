ifneq ($(KERNELRELEASE),)
obj-m := wbinvd_bench.o
else
KDIR ?= /Serverless/Niagara-serverless/.work/kernel-l-page-build
CC := gcc
CFLAGS := -O2 -std=gnu11 -Wall -Wextra -Werror -pthread
.PHONY: all module clean
all: wbinvd-bench
wbinvd-bench: wbinvd-bench.c wbinvd_bench.h
	$(CC) $(CFLAGS) -static $< -o $@
module:
	$(MAKE) -C $(KDIR) M=$(CURDIR) modules
clean:
	rm -f wbinvd-bench *.o *.ko *.mod *.mod.c Module.symvers modules.order .*.cmd
endif

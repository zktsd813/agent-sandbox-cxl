CXXFLAGS ?= -O2 -g
CFLAGS ?= -O2 -g
CFLAGS += -std=gnu11 -Wall -Wextra -Werror
OUT ?= .local

all: fleet

$(OUT):
	mkdir -p $@

$(OUT)/pvcopy-core.o: pvcopy-core.c pvcopy-core.h pvcp.h Makefile | $(OUT)
	$(CC) $(CFLAGS) -DPVCOPY_FLEET -ffunction-sections -fdata-sections -c -o $@ $<

$(OUT)/pvcopyd-fleet: pvcopyd-fleet.cpp e2-clone-copy.h $(OUT)/pvcopy-core.o Makefile
	$(CXX) $(CXXFLAGS) -std=c++17 -Wall -Wextra -Werror -Wl,--gc-sections $(LDFLAGS) -static -pthread -o $@ $< $(OUT)/pvcopy-core.o

$(OUT)/test-core: test-core.c pvcopy-core.c pvcopy-core.h pvcp.h | $(OUT)
	$(CC) $(CFLAGS) -pthread -o $@ $<

fleet: $(OUT)/pvcopyd-fleet

check: fleet $(OUT)/test-core
	$(OUT)/test-core
	PVCP_NICE=0 PYTHONPATH=../../analysis PVCOPYD_FLEET="$(abspath $(OUT))/pvcopyd-fleet" python3 -m unittest -v test_fleet.py
	PVCP_NICE=0 PYTHONPATH=../../analysis PVCP_BUDGET_ACCOUNT=guest python3 test_budget.py "$(abspath $(OUT))/pvcopyd-fleet"

.PHONY: all fleet check

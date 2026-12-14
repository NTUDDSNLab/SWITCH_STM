# Unit tests for the switch cost profile (tinySTM/src/switch_cost.h, switch_cost.c).
#
#   make -C tests/swcost check
#
# SWC_TEST_CLOCK: the test sets the time, so the sums are exact.
ROOT := ../..
STM  := $(ROOT)/tinySTM
BUILD := build
CC ?= gcc
CFLAGS := -O2 -Wall -pthread
CPPFLAGS := -I$(STM)/src -I$(STM)/include -DSWITCH_STM -DSWITCH_STM_COST_PROFILE -DSWC_TEST_CLOCK

.PHONY: check clean
check: $(BUILD)/test_switch_cost
	$(BUILD)/test_switch_cost
	@if $(CC) $(CPPFLAGS) -DSCHEDULE_POLICY=2 -fsyntax-only $(STM)/src/switch_cost.c 2>/dev/null; \
	then echo "FAIL: SCHEDULE_POLICY=2 compiled"; exit 1; else echo "PASS SCHEDULE_POLICY < 4 is rejected"; fi

$(BUILD)/test_switch_cost: test_switch_cost.c $(STM)/src/switch_cost.c $(STM)/src/switch_cost.h
	mkdir -p $(BUILD)
	$(CC) $(CPPFLAGS) -DSCHEDULE_POLICY=5 $(CFLAGS) -o $@ test_switch_cost.c $(STM)/src/switch_cost.c

clean:
	rm -rf $(BUILD)

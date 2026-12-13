# Unit tests for the switch policies 4-8 (tests/switcher/test_switcher_decide.c).
#
#   make -C tests/switcher check
#
# The test is compiled once per (policy, cmax). It links the real policy code
# (tinySTM/src/switch_policy.c) and bypass bookkeeping (tinySTM/src/switch_table.c)
# against switcher_stubs.h, all in one coroutine_t layout (EPOCH_GC on, as libstm).

ROOT   := ../..
STM    := $(ROOT)/tinySTM
BUILD  := build
CC     ?= gcc
# --wrap=rand: the test counts rand() calls, i.e. the random waits a decision takes
CFLAGS := -O2 -Wall -pthread -Wl,--wrap=rand
CPPFLAGS := -I. -I$(STM)/include -I$(STM)/src -I$(STM)/libaco -I$(ROOT)/stamp-master/lib \
            -DSWITCH_STM -DSWITCH_STM_DEBUG_STATS -DEPOCH_GC

SRCS := test_switcher_decide.c $(STM)/src/switch_policy.c $(STM)/src/switch_table.c \
        $(STM)/libaco/aco.c $(STM)/libaco/acosw.S
DEPS := $(SRCS) switcher_stubs.h $(STM)/include/switch_table.h $(STM)/include/param.h \
        $(STM)/src/switcher.h

# name : extra defines
VARIANTS := p4_c5 p5_c5 p6_c5 p6_c1 p7_c5 p8_c5 p7_c2
DEF_p4_c5 := -DSCHEDULE_POLICY=4 -DMAX_COR_PER_THREAD=5
DEF_p5_c5 := -DSCHEDULE_POLICY=5 -DMAX_COR_PER_THREAD=5
DEF_p6_c5 := -DSCHEDULE_POLICY=6 -DMAX_COR_PER_THREAD=5 -DSWITCH_BYPASS_LIMIT=4
DEF_p6_c1 := -DSCHEDULE_POLICY=6 -DMAX_COR_PER_THREAD=1
DEF_p7_c5 := -DSCHEDULE_POLICY=7 -DMAX_COR_PER_THREAD=5
DEF_p8_c5 := -DSCHEDULE_POLICY=8 -DMAX_COR_PER_THREAD=5
DEF_p7_c2 := -DSCHEDULE_POLICY=7 -DMAX_COR_PER_THREAD=2

BINS := $(addprefix $(BUILD)/test_,$(VARIANTS))

.PHONY: all check clean
all: $(BINS)

$(BUILD)/test_%: $(DEPS)
	@mkdir -p $(BUILD)
	$(CC) $(CPPFLAGS) $(DEF_$*) $(CFLAGS) -o $@ $(SRCS)

check: $(BINS)
	@rc=0; for b in $(BINS); do echo "== $$b"; ./$$b || rc=1; done; \
	if [ $$rc -eq 0 ]; then echo "ALL PASS"; else echo "SOME FAILED"; fi; exit $$rc

clean:
	rm -rf $(BUILD)

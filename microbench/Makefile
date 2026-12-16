# Switching-overhead microbenchmarks M1-M3, M5 (spec E5).
#   make -C microbench            build everything into build/
#   make -C microbench check      quick-mode run (MB_QUICK=1: 5 repetitions) + check.py assertions
#   microbench/run_all.sh         full run -> results/revision/E5/<host>/mb.csv + meta.json
#
# libaco is compiled from the submodule the way tinySTM/Makefile does (same CFLAGS family: -O2,
# no NDEBUG, so aco's asserts stay on). m2 is built once per (policy, cmax) with the same recipe
# as tests/switcher/Makefile (-DSCHEDULE_POLICY=<n> -DMAX_COR_PER_THREAD=<m>, switch_policy.c and
# switch_table.c linked in); m5 once per cmax. Nothing here touches tinySTM/ or stamp-master/.
# m5's transaction part (m5_tx.c) includes libstm's stm_internal.h, so it is compiled with
# libstm's own DEFINES: the active 'DEFINES +=' lines of tinySTM/Makefile (read, never
# rewritten; the committed state is the suicide build) plus -DSWITCH_STM, as
# simulate_switch_stm builds libstm, and libstm's include and warning flags.

ROOT   := ..
STM    := $(ROOT)/tinySTM
BUILD  := build
CC     ?= gcc
CFLAGS := -O2 -Wall -pthread
CPPFLAGS := -I. -I$(ROOT)/tests/switcher -I$(STM)/include -I$(STM)/src -I$(STM)/libaco \
            -I$(ROOT)/stamp-master/lib -DSWITCH_STM -DEPOCH_GC

ACO := $(STM)/libaco/aco.c $(STM)/libaco/acosw.S
FULLCTX := $(STM)/src/full_ctx.S
POLICY_SRCS := $(STM)/src/switch_policy.c $(STM)/src/switch_table.c
COMMON := mb_common.h

STM_DEFINES := $(shell sed -n 's/^[ \t]*DEFINES[ \t]*+=[ \t]*//p' $(STM)/Makefile) -DSWITCH_STM
STM_CFLAGS  := -I$(STM)/src/atomic_ops $(STM_DEFINES) -fno-strict-aliasing -Wno-unused-function \
               -Wno-unused-label
M5_POLICY   := 5

POLICIES := 0 1 2 3 4 5 6
CMAXES   := 1 2 5 9 16
M5CMAXES := 1 2 5 9 16
M2BINS := $(foreach p,$(POLICIES),$(foreach c,$(CMAXES),$(BUILD)/m2_p$(p)_c$(c)))
M5BINS := $(foreach c,$(M5CMAXES),$(BUILD)/m5_c$(c))
BINS := $(BUILD)/m1_switch $(BUILD)/m3_check $(M2BINS) $(M5BINS)

.PHONY: all check clean
all: $(BINS)

$(BUILD)/m1_switch: m1_switch.c $(COMMON) $(ACO) $(FULLCTX) $(STM)/include/full_ctx.h
	@mkdir -p $(BUILD)
	$(CC) $(CPPFLAGS) $(CFLAGS) -o $@ m1_switch.c $(ACO) $(FULLCTX)

$(BUILD)/m3_check: m3_check.c $(COMMON)
	@mkdir -p $(BUILD)
	$(CC) $(CFLAGS) -I. -o $@ m3_check.c

$(BUILD)/m2_p%: m2_decide.c $(COMMON) $(ACO) $(POLICY_SRCS) $(ROOT)/tests/switcher/switcher_stubs.h \
                $(STM)/src/switcher.h $(STM)/include/switch_table.h $(STM)/include/param.h
	@mkdir -p $(BUILD)
	$(CC) $(CPPFLAGS) -DSCHEDULE_POLICY=$(firstword $(subst _c, ,$*)) \
	  -DMAX_COR_PER_THREAD=$(word 2,$(subst _c, ,$*)) $(CFLAGS) -o $@ m2_decide.c $(POLICY_SRCS) $(ACO)

# libstm's configuration (STM_DEFINES) for the tx part; -DSCHEDULE_POLICY=$(M5_POLICY) for the
# coroutine_t layout of policies 4-6 (the new default's); EPOCH_GC is in both, as in libstm.
$(BUILD)/m5_c%: m5_memory.c m5_tx.c m5_tx.h $(COMMON) $(ACO) $(STM)/src/switch_table.c \
                $(STM)/include/switch_table.h $(STM)/src/stm_internal.h $(STM)/Makefile
	@mkdir -p $(BUILD)
	$(CC) $(CPPFLAGS) -DMAX_COR_PER_THREAD=$* -DSCHEDULE_POLICY=$(M5_POLICY) $(CFLAGS) $(STM_CFLAGS) \
	  -DNDEBUG -c -o $@_tx.o m5_tx.c
	$(CC) $(CPPFLAGS) -DMAX_COR_PER_THREAD=$* -DSCHEDULE_POLICY=$(M5_POLICY) $(CFLAGS) -o $@ \
	  m5_memory.c $@_tx.o $(STM)/src/switch_table.c $(ACO)

check: all
	MB_QUICK=1 ./run_all.sh --out-dir $(BUILD)/check
	python3 check.py $(BUILD)/check/mb.csv

clean:
	rm -rf $(BUILD)

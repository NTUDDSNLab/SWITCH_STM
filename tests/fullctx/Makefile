# Unit test of full_ctx_yield (tinySTM/src/full_ctx.S): the layout of full_ctx_t, what a yield
# stores, and that every register comes back.
#
#   make -C tests/fullctx check
ROOT := ../..
STM  := $(ROOT)/tinySTM
BUILD := build
CC ?= gcc
CFLAGS := -O2 -Wall
CPPFLAGS := -I$(STM)/include -I$(STM)/libaco

.PHONY: check clean
check: $(BUILD)/test_full_ctx
	$(BUILD)/test_full_ctx

$(BUILD)/test_full_ctx: test_full_ctx.c $(STM)/src/full_ctx.S $(STM)/include/full_ctx.h
	mkdir -p $(BUILD)
	$(CC) $(CPPFLAGS) $(CFLAGS) -o $@ test_full_ctx.c $(STM)/src/full_ctx.S

clean:
	rm -rf $(BUILD)

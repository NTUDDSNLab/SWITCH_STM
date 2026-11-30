# Unit tests for the throughput time-series sampler (tinySTM/src/tput_sampler.c).
#
#   make -C tests/tput check
ROOT := ../..
STM  := $(ROOT)/tinySTM
BUILD := build
CC ?= gcc
CFLAGS := -O2 -Wall -pthread

.PHONY: check clean
check: $(BUILD)/test_tput
	$(BUILD)/test_tput

$(BUILD)/test_tput: test_tput.c $(STM)/src/tput_sampler.c $(STM)/src/tput_sampler.h
	mkdir -p $(BUILD)
	$(CC) $(CFLAGS) -I$(STM)/src -o $@ test_tput.c $(STM)/src/tput_sampler.c

clean:
	rm -rf $(BUILD)

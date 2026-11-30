# Unit tests for the log-linear latency histogram (tinySTM/src/lat_hist.c).
#
#   make -C tests/lat check
ROOT := ../..
STM  := $(ROOT)/tinySTM
BUILD := build
CC ?= gcc
CFLAGS := -O2 -Wall
LDLIBS := -lm

.PHONY: check clean
check: $(BUILD)/test_lat_hist
	$(BUILD)/test_lat_hist

$(BUILD)/test_lat_hist: test_lat_hist.c $(STM)/src/lat_hist.c $(STM)/src/lat_hist.h
	mkdir -p $(BUILD)
	$(CC) $(CFLAGS) -I$(STM)/src -o $@ test_lat_hist.c $(STM)/src/lat_hist.c $(LDLIBS)

clean:
	rm -rf $(BUILD)

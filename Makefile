# xemviewdata.library - Viewdata / Prestel emulator for the XEM interface
#
#   make            build xemviewdata.library (needs gcc-m68k-linux-gnu + binutils, python3)
#   make test       build and run the host unit tests for the Prestel engine
#   make check      run the compiled 68000 library on an emulated CPU (needs: pip install amitools machine68k)
#   make clean

CROSS  ?= m68k-linux-gnu-
CC      = $(CROSS)gcc
LD      = $(CROSS)ld
CFLAGS  = -m68000 -Os -fomit-frame-pointer -ffreestanding -fno-builtin -fno-pic -fno-pie \
          -fno-stack-protector -fno-asynchronous-unwind-tables -fno-unwind-tables \
          -fno-common -Wall -Wextra -Wno-unused-parameter -Isrc

OBJS = build/crt.o build/xemviewdata.o build/vd_core.o build/rt.o

all: xemviewdata.library

build:
	mkdir -p build

build/crt.o: src/crt.S | build
	$(CC) -m68000 -c -o $@ $<

build/%.o: src/%.c src/*.h | build
	$(CC) $(CFLAGS) -c -o $@ $<

build/xemviewdata.elf: $(OBJS) link.ld
	$(LD) -m m68kelf -static -nostdlib -q -T link.ld -o $@ $(OBJS)

xemviewdata.library: build/xemviewdata.elf tools/elf2hunk.py
	python3 tools/elf2hunk.py $< $@

test: test/host_test
	./test/host_test

test/host_test: test/host_test.c src/vd_core.c src/vd_core.h
	gcc -O1 -g -Wall -Wextra -fsanitize=address,undefined -o $@ test/host_test.c src/vd_core.c

check: xemviewdata.library test/host_dump
	python3 test/emu_test.py

test/host_dump: test/host_dump.c src/vd_core.c src/vd_core.h
	gcc -O1 -o $@ test/host_dump.c src/vd_core.c

clean:
	rm -rf build xemviewdata.library test/host_test test/host_dump test/_stream.bin test/showcase.ppm

.PHONY: all test check clean

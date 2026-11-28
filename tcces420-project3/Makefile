CC = gcc
CFLAGS = -std=c11 -O2 -Wall -Wextra -Iinclude -pthread
LDFLAGS = -pthread

SRC = src/main.c \
      src/utils.c \
      src/scheduler.c \
      src/cpu.c \
      src/io.c \
      src/submission.c

HEADERS = $(wildcard include/*.h)

build/main: $(SRC) $(HEADERS) | build
	$(CC) $(CFLAGS) $(SRC) -o $@ $(LDFLAGS)

build:
	mkdir -p build

run: build/main
	./build/main

clean:
	rm -rf build/

.PHONY: clean run
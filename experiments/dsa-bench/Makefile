CC = gcc
CFLAGS = -O2 -std=gnu11 -Wall -Wextra -Werror -static -pthread

all: dsa-bench

dsa-bench: dsa-bench.c
	$(CC) $(CFLAGS) $< -o $@

check: dsa-bench
	python3 test.py

clean:
	rm -f dsa-bench

.PHONY: all check clean

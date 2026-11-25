/* SPDX-License-Identifier: GPL-2.0 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>

#define CONTROL "/sys/kernel/mm/numa/pagecache_promotion"
#define RATE "/proc/sys/kernel/numa_balancing_promote_rate_limit_MBps"
#define BALANCING "/proc/sys/kernel/numa_balancing"
#define PAGE_SIZE 4096UL
#define CHUNK (64 * 1024UL)

static int enabled;
static int failures;

static void die(const char *what)
{
	perror(what);
	exit(1);
}

static void require(int condition, const char *what)
{
	if (!condition) {
		printf("FAIL %s\n", what);
		failures++;
	}
}

static void write_text(const char *path, const char *text)
{
	int fd = open(path, O_WRONLY);

	if (fd < 0 || write(fd, text, strlen(text)) != (ssize_t)strlen(text))
		die(path);
	close(fd);
}

static unsigned long long counter(const char *name)
{
	char key[128];
	unsigned long long value;
	FILE *file = fopen("/proc/vmstat", "r");

	if (!file)
		die("vmstat");
	while (fscanf(file, "%127s %llu", key, &value) == 2) {
		if (!strcmp(name, key)) {
			fclose(file);
			return value;
		}
	}
	fclose(file);
	fprintf(stderr, "missing counter %s\n", name);
	exit(1);
}

static unsigned char pattern(size_t offset)
{
	return (unsigned char)((offset * 131 + (offset >> 12) * 17 + 79) % 251);
}

static void write_pattern(int fd, size_t size, int sync)
{
	unsigned char buffer[CHUNK];

	for (size_t offset = 0; offset < size; offset += sizeof(buffer)) {
		size_t length = size - offset < CHUNK ? size - offset : CHUNK;

		for (size_t i = 0; i < length; i++)
			buffer[i] = pattern(offset + i);
		if (pwrite(fd, buffer, length, offset) != (ssize_t)length)
			die("pwrite pattern");
	}
	if (sync && fsync(fd))
		die("fsync");
}

static int create_file(const char *path, size_t size)
{
	int fd = open(path, O_CREAT | O_TRUNC | O_RDWR, 0600);

	if (fd < 0)
		die(path);
	write_pattern(fd, size, 1);
	return fd;
}

static void read_pattern(int fd, size_t size, int passes, const char *name)
{
	unsigned char buffer[CHUNK];
	char path[64];

	snprintf(path, sizeof(path), "/proc/self/fd/%d", fd);
	for (int pass = 0; pass < passes; pass++) {
		/* New opens model rebuilds and reset file_ra_state.prev_pos. */
		int readfd = open(path, O_RDONLY);

		if (readfd < 0)
			die("open read pass");
		for (size_t offset = 0; offset < size;) {
			ssize_t length = read(readfd, buffer, sizeof(buffer));

			if (length <= 0)
				die("read pattern");
			for (ssize_t i = 0; i < length; i++) {
				if (buffer[i] != pattern(offset + i)) {
					printf("FAIL content %s offset=%zu\n", name, offset + i);
					exit(1);
				}
			}
			offset += length;
		}
		close(readfd);
	}
	printf("READ %s passes=%d bytes=%zu content=PASS\n", name, passes, size);
}

/*
 * Observations happen with promotion and NUMA balancing off. The measured
 * workload has no file mapping: mmap is used only outside it to query nodes.
 * Never observe the cold file before its sole read: faults would warm its LRU.
 */
static void check_nodes(int fd, size_t size, int expected, const char *name)
{
	size_t count = size / PAGE_SIZE;
	unsigned char *data;
	void **pages = calloc(count, sizeof(*pages));
	int *status = calloc(count, sizeof(*status));
	int n0 = 0, n1 = 0, other = 0;
	volatile unsigned char touch = 0;

	if (!pages || !status)
		die("node buffers");
	write_text(CONTROL, "0");
	write_text(BALANCING, "0");
	data = mmap(NULL, size, PROT_READ, MAP_SHARED, fd, 0);
	if (data == MAP_FAILED)
		die("mmap query");
	for (size_t i = 0; i < count; i++) {
		touch ^= data[i * PAGE_SIZE];
		pages[i] = data + i * PAGE_SIZE;
	}
	(void)touch;
	if (syscall(SYS_move_pages, 0, count, pages, NULL, status, 0))
		die("move_pages query");
	for (size_t i = 0; i < count; i++) {
		n0 += status[i] == 0;
		n1 += status[i] == 1;
		other += status[i] != 0 && status[i] != 1;
	}
	printf("NODES %s expected=%d n0=%d n1=%d other=%d pages=%zu\n",
	       name, expected, n0, n1, other, count);
	require(!other && (expected ? n1 : n0) == (int)count, name);
	munmap(data, size);
	free(pages);
	free(status);
	write_text(BALANCING, "2");
	write_text(CONTROL, enabled ? "1" : "0");
}

int main(int argc, char **argv)
{
	const size_t big = 4UL << 20, small = 1UL << 20;
	unsigned long long before, candidate, success, fail;
	int hot, cold, shmem, mapped, pinned, dirty, rate, tieroff, fd, pipes[2];
	unsigned char *mapping;
	char value[8];
	volatile unsigned char touch = 0;
	loff_t offset = 0;
	cpu_set_t cpus;

	enabled = argc > 1 && !strcmp(argv[1], "1");
	setvbuf(stdout, NULL, _IONBF, 0);
	/* Keep per-CPU LRU batching deterministic in this two-vCPU TCG check. */
	CPU_ZERO(&cpus);
	CPU_SET(0, &cpus);
	if (sched_setaffinity(0, sizeof(cpus), &cpus))
		die("guest CPU 0");
	fd = open(CONTROL, O_RDONLY);
	if (fd < 0 || read(fd, value, sizeof(value)) != 2)
		die("default pagecache_promotion");
	close(fd);
	require(value[0] == '0', "default disabled");
	fd = open(CONTROL, O_WRONLY);
	errno = 0;
	require(write(fd, "2", 1) == -1 && errno == EINVAL, "reject value 2");
	close(fd);
	write_text(BALANCING, "2");
	write_text("/sys/kernel/mm/pv_copy/enabled", "0");
	write_text("/proc/sys/vm/dirty_writeback_centisecs", "0");
	hot = create_file("/disk/hot", big);
	cold = create_file("/disk/cold", small);
	shmem = create_file("/tmp/shmem", small);
	mapped = create_file("/disk/mapped", small);
	/* More than one LRU batch, so refcount rejection really runs while pinned. */
	pinned = create_file("/disk/pinned", CHUNK);
	dirty = create_file("/disk/dirty", small);
	rate = create_file("/disk/rate", small);
	tieroff = create_file("/disk/tieroff", small);
	mapping = mmap(NULL, small, PROT_READ, MAP_SHARED, mapped, 0);
	if (mapping == MAP_FAILED)
		die("mapped control");
	for (size_t i = 0; i < small; i += PAGE_SIZE)
		touch ^= mapping[i];
	(void)touch;
	write_text("/sys/kernel/mm/page_idle/demote_all", "0 1 0");
	fd = open("/sys/kernel/mm/page_idle/demote_all", O_RDONLY);
	if (fd < 0)
		die("demote result");
	{
		char result[512];
		ssize_t length = read(fd, result, sizeof(result));

		if (length <= 0)
			die("demote result read");
		printf("DEMOTE %.*s", (int)length, result);
	}
	close(fd);
	check_nodes(hot, big, 1, "hot-demoted");
	/* A pipe retains a folio reference without a userspace PTE mapping. */
	write_text(CONTROL, "0");
	if (pipe(pipes) || fcntl(pipes[1], F_SETPIPE_SZ, CHUNK) < (int)CHUNK ||
	    splice(pinned, &offset, pipes[1], NULL, CHUNK, 0) != CHUNK)
		die("splice reference");
	write_text(CONTROL, enabled ? "1" : "0");
	before = counter("pgpromote_pagecache_success");
	read_pattern(cold, small, 1, "cold");
	require(counter("pgpromote_pagecache_success") == before, "one cold read has no promotion");
	check_nodes(cold, small, 1, "cold-once");
	read_pattern(hot, big, 8, "hot");
	check_nodes(hot, big, enabled ? 0 : 1, "hot-after");
	read_pattern(shmem, small, 8, "shmem");
	check_nodes(shmem, small, 1, "shmem-excluded");
	read_pattern(mapped, small, 8, "mapped");
	check_nodes(mapped, small, 1, "mapped-excluded");
	before = counter("pgpromote_pagecache_fail");
	read_pattern(pinned, CHUNK, 8, "pipe-ref");
	if (enabled)
		require(counter("pgpromote_pagecache_fail") > before, "extra refs reject queued candidates");
	check_nodes(pinned, CHUNK, 1, "extra-ref-excluded");
	close(pipes[0]);
	close(pipes[1]);
	read_pattern(pinned, CHUNK, 8, "pipe-ref-released");
	check_nodes(pinned, CHUNK, enabled ? 0 : 1, "extra-ref-released");
	write_pattern(dirty, small, 0);
	read_pattern(dirty, small, 8, "dirty");
	check_nodes(dirty, small, 1, "dirty-excluded");
	if (fsync(dirty))
		die("clean dirty file");
	read_pattern(dirty, small, 8, "cleaned");
	check_nodes(dirty, small, enabled ? 0 : 1, "cleaned-after");
	write_text(RATE, "0");
	read_pattern(rate, small, 8, "rate-zero");
	check_nodes(rate, small, 1, "rate-zero-excluded");
	write_text(RATE, "65536");
	read_pattern(rate, small, 8, "rate-restored");
	check_nodes(rate, small, enabled ? 0 : 1, "rate-restored-after");
	write_text(BALANCING, "0");
	read_pattern(tieroff, small, 8, "tiering-off");
	check_nodes(tieroff, small, 1, "tiering-off-excluded");
	read_pattern(tieroff, small, 8, "tiering-restored");
	check_nodes(tieroff, small, enabled ? 0 : 1, "tiering-restored-after");
	candidate = counter("pgpromote_pagecache_candidate");
	success = counter("pgpromote_pagecache_success");
	fail = counter("pgpromote_pagecache_fail");
	printf("COUNTERS candidate=%llu success=%llu fail=%llu hint_faults=%llu pgpromote_success=%llu\n",
	       candidate, success, fail, counter("numa_hint_faults"), counter("pgpromote_success"));
	require(candidate == success + fail, "candidate equals success plus fail");
	require(enabled ? (success >= 1808 && fail > 0) : candidate == 0,
		"enabled promotions or disabled zero candidates");
	munmap(mapping, small);
	printf("PAGECACHE_RESULT %s\n", failures ? "FAIL" : "PASS");
	return failures != 0;
}

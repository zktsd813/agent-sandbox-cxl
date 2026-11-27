/* SPDX-License-Identifier: GPL-2.0 */
/* Boots as part of guest-check with anon/shmem/ext4 patterns live throughout. */
#define _GNU_SOURCE
#include <fcntl.h>
#include <limits.h>
#include <linux/mempolicy.h>
#include <stdarg.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
#include "balloon-stats.h"

static struct balloon_snapshot snap;
static int channel;

static void fail(const char *message)
{
	fprintf(stderr, "BALLOON FAIL %s (errno=%d)\n", message, errno);
	for (size_t i = 0; i < snap.count; i++)
		fprintf(stderr, "node%zu held=%llu returned=%llu pending=%llu target=%llu\n",
			i, snap.nodes[i].held, snap.nodes[i].returned,
			snap.nodes[i].pending, snap.nodes[i].target);
	exit(1);
}

static void read_stats(void)
{
	if (read_balloon_stats(&snap) || snap.count != 2)
		fail("expected two nodes in stats");
}

static void mark(const char *fmt, ...)
{
	char line[160], reply[3];
	va_list ap;
	int len;
	size_t off = 0;

	va_start(ap, fmt);
	len = vsnprintf(line, sizeof(line), fmt, ap);
	va_end(ap);
	if (len < 0 || (size_t)len >= sizeof(line) - 1)
		fail("phase format");
	printf("BAL_PHASE %s\n", line);
	line[len++] = '\n';
	if (write(channel, line, len) != len)
		fail("phase write");
	while (off < sizeof(reply)) {
		ssize_t nr = read(channel, reply + off, sizeof(reply) - off);
		if (nr <= 0)
			fail("phase read");
		off += nr;
	}
	if (memcmp(reply, "ok\n", sizeof(reply)))
		fail("phase acknowledgement");
}

static void setting(const char *name, const char *value)
{
	char path[128];
	snprintf(path, sizeof(path), "%s%s", name[0] == '/' ? "" : BALLOON_DIR, name);
	int fd = open(path, O_WRONLY);
	if (fd < 0 || write(fd, value, strlen(value)) != (ssize_t)strlen(value) || close(fd))
		fail(path);
}

static void target(unsigned int node, unsigned long pages)
{
	char cmd[96];
	snprintf(cmd, sizeof(cmd), "/trx3 balloon-set %u %lu /tmp/balloon-set.tsv", node, pages);
	if (system(cmd))
		fail(cmd);
}

static void log_stats(void)
{
	if (system("/trx3 balloon-stat /tmp/balloon-stat.tsv"))
		fail("trx3 balloon-stat");
}

static unsigned long free_pages(int node)
{
	char path[96], line[160];
	unsigned long kib;
	snprintf(path, sizeof(path), "/sys/devices/system/node/node%d/meminfo", node);
	FILE *file = fopen(path, "r");
	if (!file)
		fail(path);
	while (fgets(line, sizeof(line), file)) {
		if (sscanf(line, "Node %*d MemFree: %lu", &kib) == 1) {
			fclose(file);
			return kib / 4;
		}
	}
	fail(path);
	return 0;
}

/* Match the SYNC ABI using the guest's independently exported watermarks. */
static unsigned long sync_free_pages(int node)
{
	unsigned long free = free_pages(node), high = 0, pages;
	char line[160];
	int nid = -1;
	FILE *file;

	if (snap.nr_counters < BAL_COUNTERS)
		return free;
	file = fopen("/proc/zoneinfo", "r");
	if (!file)
		fail("zoneinfo");
	while (fgets(line, sizeof(line), file)) {
		if (sscanf(line, "Node %d, zone", &nid) == 1)
			continue;
		if (nid == node && sscanf(line, " high %lu", &pages) == 1)
			high += pages;
	}
	fclose(file);
	if (!high)
		fail("missing zone high watermarks");
	return free > high ? free - high : 0;
}

static void touch_free_memory(int node)
{
	unsigned long free = free_pages(node), mask = 1UL << node;
	if (free <= 16384)
		fail("insufficient warmup memory");
	size_t size = (free - 8192) * 4096;
	char *p = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	if (p == MAP_FAILED || madvise(p, size, MADV_NOHUGEPAGE) ||
	    syscall(SYS_mbind, p, size, MPOL_BIND, &mask, 64, 0))
		fail("node-bound warmup");
	for (size_t i = 0; i < size; i += 4096)
		p[i] = (char)(i / 4096 + 1);
	if (munmap(p, size))
		fail("warmup munmap");
}

static void wait_state(int node, unsigned long pages)
{
	for (int i = 0; i < 3000; i++) {
		read_stats();
		if (snap.nodes[node].returned == pages && !snap.nodes[node].pending)
			return;
		usleep(10000);
	}
	fail("target convergence");
}

static void wait_counter(enum balloon_counter counter, unsigned long long min)
{
	for (int i = 0; i < 3000; i++) {
		read_stats();
		if (snap.counters[counter] >= min)
			return;
		usleep(10000);
	}
	fail("counter deadline");
}

/* A slab drop in this guest runs the registered shrinkers on each node.
 * Node 1 is the only one with returned pages, and its host target stays set.
 */
static void check_pressure_hold(void)
{
	unsigned long long pages = snap.nodes[1].returned;
	unsigned long long before = snap.counters[BAL_SHRINKER_DEFLATE];
	unsigned long long alloc = snap.counters[BAL_INFLATE_PAGES];
	unsigned long long syncs = snap.counters[BAL_SYNC_REQUESTS];
	struct timespec start, end;
	long elapsed_ms;

	clock_gettime(CLOCK_MONOTONIC, &start);
	setting("/proc/sys/vm/drop_caches", "2");
	read_stats();
	if (snap.nodes[1].held || snap.nodes[1].target != pages ||
	    snap.counters[BAL_SHRINKER_DEFLATE] - before != pages)
		fail("shrinker release under fixed host target");
	wait_counter(BAL_INFLATE_PAGES, alloc + 1);
	clock_gettime(CLOCK_MONOTONIC, &end);
	elapsed_ms = (end.tv_sec - start.tv_sec) * 1000 + (end.tv_nsec - start.tv_nsec) / 1000000;
	if (elapsed_ms < 990 || snap.counters[BAL_SYNC_REQUESTS] == syncs)
		fail("host target regrew during pressure hold");
	wait_state(1, pages);
	mark("pressure-resume %llu %ld", pages, elapsed_ms);
}

static void check_target_floor(void)
{
	unsigned long long allocated, stops;
	char floor[32];

	/* Isolate node 0 and reserve more than its capacity. A regular target
	 * increase must now stop without allocating even a single page.
	 */
	setting("mode_node1", "guest");
	target(1, 0);
	wait_state(1, 0);
	snprintf(floor, sizeof(floor), "%ld", LONG_MAX);
	setting("node0_after_demote_floor", floor);
	read_stats();
	allocated = snap.counters[BAL_INFLATE_PAGES];
	stops = snap.counters[BAL_WATERMARK_STOPS];
	target(0, snap.nodes[0].held + 1024);
	wait_counter(BAL_WATERMARK_STOPS, stops + 1);
	if (snap.counters[BAL_INFLATE_PAGES] != allocated)
		fail("target consumed the node-0 reserve");
}

static void fault(const char *kind, enum balloon_counter counter)
{
	read_stats();
	unsigned long long before = snap.counters[counter];
	mark("inject-%s", kind);
	target(0, 1024);
	wait_counter(counter, before + 1);
	target(0, 0);
	read_stats();
	struct balloon_node_stats *n = &snap.nodes[0];
	if (n->held != 1024 || n->returned || n->pending != 1024 || n->target)
		fail("unacknowledged pages released");
	if (!strcmp(kind, "drop"))
		mark("drop-zero");
	if (!strcmp(kind, "partial"))
		setting("enabled", "0");
	log_stats();
	/* The host receives the retry, withholds its ACK, and acknowledges this
	 * marker. Inspect the guest again while the transport is blocked. */
	mark("%s-held %llu %llu %llu %llu", kind, n->held, n->returned, n->pending, n->target);
	if (snap.nr_counters == BAL_COUNTERS && !strcmp(kind, "partial"))
		setting("/proc/sys/vm/drop_caches", "2");
	read_stats();
	if (snap.nodes[0].held != 1024 || snap.nodes[0].pending != 1024)
		fail("pending deflated during retry");
	mark("resume-%s", kind);
	wait_state(0, 0);
	if (!strcmp(kind, "partial"))
		setting("enabled", "1");
}

/* Trigger the actual 0003 lower-tier NUMA promotion check through buffered
 * file reads. The balloon has exhausted node 0; node 1 has space for readers.
 * DONTNEED clears the PTEs but keeps the shared clean file and its bytes. */
static void promotion_pressure(int diskfd, unsigned char *disk, size_t bytes)
{
	char buffer[16384];
	unsigned long long failures, before;

	setting("mode_node1", "guest");
	target(1, 0);
	wait_state(1, 0);
	read_stats();
	failures = snap.counters[BAL_INFLATE_FAILURES];
	before = snap.counters[BAL_PROMOTION_NOSPACE];
	target(0, snap.nodes[0].held + free_pages(0) + 16384);
	wait_counter(BAL_INFLATE_FAILURES, failures + 1);
	if (madvise(disk, bytes, MADV_DONTNEED))
		fail("clear ext4 PTEs");
	setting("/proc/sys/kernel/numa_balancing", "2");
	setting("/sys/kernel/mm/numa/pagecache_promotion", "1");
	for (int pass = 0; pass < 12 && snap.counters[BAL_PROMOTION_NOSPACE] == before; pass++) {
		char path[64];
		snprintf(path, sizeof(path), "/proc/self/fd/%d", diskfd);
		int fd = open(path, O_RDONLY);
		if (fd < 0)
			fail("open ext4 for buffered reads");
		for (size_t pos = 0; pos < bytes; pos += sizeof(buffer))
			if (read(fd, buffer, sizeof(buffer)) != (ssize_t)sizeof(buffer))
				fail("lower-tier buffered read");
		close(fd);
		read_stats();
	}
	setting("/sys/kernel/mm/numa/pagecache_promotion", "0");
	setting("/proc/sys/kernel/numa_balancing", "0");
	if (snap.counters[BAL_PROMOTION_NOSPACE] == before)
		fail("NUMA promotion did not encounter node-0 pressure");
	mark("promotion-pressure %llu", snap.counters[BAL_PROMOTION_NOSPACE] - before);
}

int balloon_checks(int diskfd, unsigned char *disk, size_t bytes)
{
	const unsigned long size = 16384, floor = 8192;
	unsigned long headroom, free0, free1;
	unsigned long long requests, failures;
	int i;

	channel = open("/tmp/pv-phase", O_RDWR);
	if (channel < 0)
		fail("phase port");
	read_stats();
	for (i = 0; i < BAL_COUNTERS; i++)
		if (snap.counters[i])
			fail("nonzero boot stats");
	touch_free_memory(0);
	touch_free_memory(1);
	mark("warm");
	setting("enabled", "1");
	for (i = 0; i < 2; i++) {
		target(i, size);
		wait_state(i, size);
	}
	log_stats();
	mark("inflated");
	int compact = open("/proc/sys/vm/compact_memory", O_WRONLY);
	if (compact < 0 || write(compact, "1", 1) != 1 || close(compact))
		fail("guest compaction");
	read_stats();
	if (snap.nodes[0].returned != size || snap.nodes[1].returned != size)
		fail("balloon ownership changed during compaction");
	mark("compacted");
	for (i = 0; i < 2; i++) {
		target(i, 0);
		wait_state(i, 0);
	}
	mark("released");
	touch_free_memory(0);
	touch_free_memory(1);
	mark("rewritten");
	fault("reject", BAL_STATUS1);
	fault("partial", BAL_STATUS2);
	fault("drop", BAL_DISCARD_TRANSPORT_ERRORS);

	mark("host-fixed");
	setting("mode_node1", "host");
	wait_state(1, 3072);
	if (snap.nodes[0].target || snap.nodes[1].last_sync_target != 3072)
		fail("fixed target or guest-mode isolation");
	if (snap.nr_counters == BAL_COUNTERS)
		check_pressure_hold();
	mark("host-clear");
	wait_counter(BAL_SYNC_REQUESTS, snap.counters[BAL_SYNC_REQUESTS] + 3);
	if (snap.nodes[1].target != 3072 || snap.nodes[1].held != 3072)
		fail("clear flags bit changed guest target");

	headroom = sync_free_pages(1) - 4096;
	mark("host-headroom %lu", headroom);
	for (i = 0; i < 3000; i++) {
		read_stats();
		struct balloon_node_stats *n = &snap.nodes[1];
		if (n->held == n->target && n->returned == n->held &&
		    n->target == n->last_sync_target && n->target > 3072 &&
		    labs((long)sync_free_pages(1) - (long)headroom) < 256)
			break;
		usleep(10000);
	}
	if (i == 3000)
		fail("headroom convergence");
	mark("headroom-applied %llu", snap.nodes[1].target);

	failures = snap.counters[BAL_INFLATE_FAILURES];
	mark("host-full");
	setting("sync_ms", "60000");
	wait_counter(BAL_INFLATE_FAILURES, failures + 1);
	free1 = sync_free_pages(1);
	if (free1 >= 4096 || snap.nodes[1].held < 32768)
		fail("destination not under balloon pressure");
	/* Settle the final (possibly short) allocated batch before demote. */
	for (i = 0; i < 3000 && snap.nodes[1].pending; i++) {
		usleep(10000);
		read_stats();
	}
	if (snap.nodes[1].pending)
		fail("final allocation not acknowledged");
	setting("node0_after_demote_floor", "8192");
	read_stats();
	requests = snap.counters[BAL_SYNC_REQUESTS];
	mark("demote-start %lu %llu %llu", free1, snap.nodes[1].held,
	     snap.counters[BAL_SHRINKER_DEFLATE]);
	if (system("/trx3 demote-all 0 0 1 0 /tmp/demote-balloon.tsv"))
		fail("trx3 demote-all");
	read_stats();
	free0 = sync_free_pages(0);
	printf("BAL_FLOOR free=%lu target=%lu sync_before=%llu sync_after=%llu\n",
	       free0, floor, requests, snap.counters[BAL_SYNC_REQUESTS]);
	if (!snap.counters[BAL_PRE_DEFLATE] || !snap.counters[BAL_POST_INFLATE] ||
	    snap.counters[BAL_SYNC_REQUESTS] != requests + 1 || snap.nodes[0].pending ||
	    !snap.nodes[0].returned)
		fail("demote boundaries or post-demote free floor");
	mark("demote-done %lu %llu %llu %llu", free0, snap.counters[BAL_PRE_DEFLATE],
	     snap.counters[BAL_POST_INFLATE], snap.counters[BAL_SHRINKER_DEFLATE]);
	log_stats();
	if (snap.nr_counters < BAL_COUNTERS)
		promotion_pressure(diskfd, disk, bytes);
	else
		check_target_floor();
	target(0, 0);
	wait_state(0, 0);
	setting("enabled", "0");
	wait_state(1, 0);
	read_stats();
	if (snap.counters[BAL_INFLATE_PAGES] != snap.counters[BAL_DEFLATE_PAGES])
		fail("balloon ownership imbalance after drain");
	log_stats();
	mark("drained");
	free(snap.nodes);
	close(channel);
	printf("BALLOON_RESULT PASS\n");
	return 0;
}

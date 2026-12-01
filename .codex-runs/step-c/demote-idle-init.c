// SPDX-License-Identifier: GPL-2.0
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#define PAGE 4096UL
#define MIB (1024UL * 1024)
#define TEST_SIZE (64 * MIB)
#define BENCH_SIZE (1024 * MIB)
#define IDLE "/sys/kernel/mm/page_idle/demote_idle"
#define ALL "/sys/kernel/mm/page_idle/demote_all"
#define CACHED_FILE "/mnt/cached"
#define MAPPED_FILE "/mnt/mapped"

static char read_buffer[128 * 1024];
static volatile unsigned char sink;

static void require(int condition, const char *what)
{
	if (!condition) {
		fprintf(stderr, "FAIL %s (errno=%d)\n", what, errno);
		reboot(RB_POWER_OFF);
		exit(1);
	}
}

static void write_text(const char *path, const char *text)
{
	int fd = open(path, O_WRONLY);
	size_t size = strlen(text);

	require(fd >= 0, path);
	require(write(fd, text, size) == (ssize_t)size, path);
	require(!close(fd), path);
}

static void read_text(const char *path, char *buf, size_t size)
{
	int fd = open(path, O_RDONLY);
	ssize_t len;

	require(fd >= 0, path);
	len = read(fd, buf, size - 1);
	require(len >= 0, path);
	buf[len] = 0;
	close(fd);
}

static void configure(void)
{
	char cmdline[1024];
	int tiers[2] = {-1, -1};
	glob_t paths;

	require(!mount("proc", "/proc", "proc", 0, NULL), "mount proc");
	require(!mount("sysfs", "/sys", "sysfs", 0, NULL), "mount sysfs");
	require(!mount("devtmpfs", "/dev", "devtmpfs", 0, NULL), "mount devtmpfs");
	require(!mount("/dev/vda", "/mnt", "ext4", MS_RDONLY, "noload"), "mount ext4");
	require(sysconf(_SC_PAGESIZE) == PAGE, "base page size");
	read_text("/proc/cmdline", cmdline, sizeof(cmdline));
	write_text("/sys/module/page_idle/parameters/demote_lru",
		   strstr(cmdline, "step_scan=pfn") ? "N" : "Y");
	write_text("/sys/kernel/mm/pv_copy/enabled", "0");
	write_text("/sys/kernel/mm/pv_copy/bulk_pages", "8192");
	write_text("/sys/kernel/mm/pv_balloon/enabled", "0");
	write_text("/sys/kernel/mm/numa/demotion_enabled", "0");
	require(!glob("/sys/devices/virtual/memory_tiering/memory_tier*/nodelist",
		      0, NULL, &paths), "tier nodelists");
	for (size_t i = 0; i < paths.gl_pathc; i++) {
		const char *path = paths.gl_pathv[i];
		char nodes[64];
		int tier;

		require(sscanf(path, "/sys/devices/virtual/memory_tiering/memory_tier%d/nodelist",
			       &tier) == 1, path);
		read_text(path, nodes, sizeof(nodes));
		printf("TIER %d nodes=%s", tier, nodes);
		if (!strcmp(nodes, "0\n"))
			tiers[0] = tier;
		if (!strcmp(nodes, "1\n"))
			tiers[1] = tier;
	}
	globfree(&paths);
	require(tiers[0] >= 0 && tiers[1] > tiers[0], "node 1 in a lower tier");
	printf("SCAN %s pv_copy=disabled\n", strstr(cmdline, "step_scan=pfn") ? "pfn" : "lru");
}

static unsigned long field(const char *result, const char *key)
{
	const char *match = strstr(result, key);

	require(match != NULL, key);
	return strtoul(match + strlen(key), NULL, 10);
}

static unsigned long long cpu_us(struct rusage *usage)
{
	return (unsigned long long)usage->ru_stime.tv_sec * 1000000 +
	       usage->ru_stime.tv_usec;
}

static void boundary(const char *label, const char *input, char *result, size_t size)
{
	struct rusage before, after;

	getrusage(RUSAGE_SELF, &before);
	write_text(IDLE, input);
	getrusage(RUSAGE_SELF, &after);
	read_text(IDLE, result, size);
	printf("BOUNDARY %s sys_us=%llu %s", label, cpu_us(&after) - cpu_us(&before), result);
}

static void meminfo(const char *label)
{
	char buf[4096];

	read_text("/proc/sys/vm/stat_refresh", buf, sizeof(buf));
	for (int node = 0; node < 2; node++) {
		char path[128], *file, *anon;

		snprintf(path, sizeof(path), "/sys/devices/system/node/node%d/meminfo", node);
		read_text(path, buf, sizeof(buf));
		file = strstr(buf, "FilePages:");
		anon = strstr(buf, "AnonPages:");
		require(file && anon, "node meminfo fields");
		printf("MEMINFO %s node=%d file_kib=%lu anon_kib=%lu\n", label, node,
		       strtoul(file + strlen("FilePages:"), NULL, 10),
		       strtoul(anon + strlen("AnonPages:"), NULL, 10));
	}
}

static void placement(const char *label, volatile unsigned char *ptr, size_t len,
		      unsigned long expected_n0)
{
	unsigned long n0 = 0, n1 = 0, pages = len / PAGE;
	void *addrs[256];
	int status[256];

	for (unsigned long i = 0; i < pages;) {
		unsigned long count = pages - i;

		if (count > 256)
			count = 256;
		for (unsigned long j = 0; j < count; j++)
			addrs[j] = (void *)(ptr + (i + j) * PAGE);
		require(!syscall(SYS_move_pages, 0, count, addrs, NULL, status, 0),
			"move_pages query");
		for (unsigned long j = 0; j < count; j++) {
			require(status[j] == 0 || status[j] == 1, "resident page node");
			n0 += status[j] == 0;
			n1 += status[j] == 1;
		}
		i += count;
	}
	printf("PLACEMENT %s n0=%lu n1=%lu\n", label, n0, n1);
	require(n0 == expected_n0, label);
}

static unsigned char *area(int fd, size_t len)
{
	int flags = fd < 0 ? MAP_PRIVATE | MAP_ANONYMOUS : MAP_SHARED;
	int prot = PROT_READ | (fd < 0 ? PROT_WRITE : 0);
	unsigned char *ptr = mmap(NULL, len, prot, flags, fd, 0);

	require(ptr != MAP_FAILED, "mmap");
	require(!madvise(ptr, len, fd < 0 ? MADV_NOHUGEPAGE : MADV_RANDOM), "madvise");
	return ptr;
}

static void touch(volatile unsigned char *ptr, size_t len)
{
	for (size_t i = 0; i < len; i += PAGE)
		sink = ptr[i];
}

static void allocate_anon(volatile unsigned char *ptr, size_t len)
{
	for (size_t i = 0; i < len; i += PAGE)
		ptr[i] = 1;
}

static int disk_file(const char *path)
{
	int fd = open(path, O_RDONLY);

	require(fd >= 0, path);
	return fd;
}

static void read_range(int fd, off_t offset, size_t len)
{
	require(lseek(fd, offset, SEEK_SET) == offset, "lseek");
	while (len) {
		size_t chunk = len > sizeof(read_buffer) ? sizeof(read_buffer) : len;
		ssize_t n = read(fd, read_buffer, chunk);

		require(n > 0, "read cache");
		len -= n;
	}
}

static void prime_cache(int fd, size_t len)
{
	read_range(fd, 0, len);
	require(!posix_fadvise(fd, 0, 0, POSIX_FADV_RANDOM), "disable readahead");
	/* Keep the file's last read inside the last folio of the hot half. */
	read_range(fd, len / 2 - PAGE, 1);
}

static void touch_cache_half(int fd, size_t len)
{
	/* A consecutive read in an already active folio must still clear idle. */
	read_range(fd, len / 2 - PAGE + 1, 1);
	read_range(fd, 0, len / 2 - PAGE);
}

static void check_three_kinds(void)
{
	int cachefd = disk_file(CACHED_FILE), mapfd = disk_file(MAPPED_FILE);
	unsigned char *anon = area(-1, TEST_SIZE), *mapped = area(mapfd, TEST_SIZE), *fresh;
	size_t half = TEST_SIZE / 2;
	char result[512];

	allocate_anon(anon, TEST_SIZE);
	prime_cache(cachefd, TEST_SIZE);
	touch(mapped, TEST_SIZE);
	placement("initial-anon", anon, TEST_SIZE, TEST_SIZE / PAGE);
	placement("initial-mapped", mapped, TEST_SIZE, TEST_SIZE / PAGE);
	meminfo("initial");

	boundary("first", "0 1", result, sizeof(result));
	require(!field(result, "idle=") && !field(result, "demoted="), "first marks only");
	touch(anon, half);
	touch(mapped, half);
	touch_cache_half(cachefd, TEST_SIZE);
	fresh = area(-1, 4 * MIB);
	allocate_anon(fresh, 4 * MIB);
	boundary("half-touched", "0 1", result, sizeof(result));
	placement("hot-anon", anon, half, half / PAGE);
	placement("cold-anon", anon + half, half, 0);
	placement("hot-mapped", mapped, half, half / PAGE);
	placement("cold-mapped", mapped + half, half, 0);
	placement("new-anon", fresh, 4 * MIB, 4 * MIB / PAGE);
	meminfo("half-touched");

	boundary("nothing-touched", "0 1", result, sizeof(result));
	placement("all-anon", anon, TEST_SIZE, 0);
	placement("all-mapped", mapped, TEST_SIZE, 0);
	placement("all-new", fresh, 4 * MIB, 0);
	meminfo("nothing-touched");
	munmap(fresh, 4 * MIB);
	munmap(anon, TEST_SIZE);
	munmap(mapped, TEST_SIZE);
	close(cachefd);
	close(mapfd);
	write_text("/proc/sys/vm/drop_caches", "1");
}

static void check_unmapped(void)
{
	int fd = disk_file(CACHED_FILE);
	unsigned char *view;
	size_t half = TEST_SIZE / 2;
	char result[512];

	prime_cache(fd, TEST_SIZE);
	boundary("buffered-first", "0 1 0", result, sizeof(result));
	touch_cache_half(fd, TEST_SIZE);
	boundary("buffered-half-touched", "0 1", result, sizeof(result));
	/* Fault the mappings only after the unmapped cache was classified. */
	view = area(fd, TEST_SIZE);
	touch(view, TEST_SIZE);
	placement("hot-buffered", view, half, half / PAGE);
	placement("cold-buffered", view + half, half, 0);
	munmap(view, TEST_SIZE);
	close(fd);
	write_text("/proc/sys/vm/drop_caches", "1");
}

static void check_cap_and_all(void)
{
	unsigned char *anon = area(-1, TEST_SIZE);
	char result[512];

	allocate_anon(anon, TEST_SIZE);
	boundary("cap-mark", "0 1 0", result, sizeof(result));
	require(!field(result, "demoted="), "zero cap");
	boundary("cap-127", "0 1 127", result, sizeof(result));
	require(field(result, "demoted=") == 127, "positive cap");
	boundary("cap-rest", "0 1", result, sizeof(result));
	placement("cap-rest-anon", anon, TEST_SIZE, 0);
	munmap(anon, TEST_SIZE);

	anon = area(-1, TEST_SIZE);
	allocate_anon(anon, TEST_SIZE);
	placement("demote-all-before", anon, TEST_SIZE, TEST_SIZE / PAGE);
	write_text(ALL, "0 1 0");
	read_text(ALL, result, sizeof(result));
	printf("DEMOTE_ALL %s", result);
	placement("demote-all-after", anon, TEST_SIZE, 0);
	munmap(anon, TEST_SIZE);
}

static void benchmark(const char *kind, int fd, unsigned char *ptr)
{
	char label[64], result[512];

	for (int i = 0; i < 3; i++) {
		snprintf(label, sizeof(label), "bench-%s-%d", kind, i);
		if (ptr)
			touch(ptr, BENCH_SIZE);
		else
			read_range(fd, 0, BENCH_SIZE);
		boundary(label, "0 1 0", result, sizeof(result));
		require(!field(result, "demoted="), label);
	}
}

static void benchmarks(void)
{
	unsigned char *ptr = area(-1, BENCH_SIZE);
	int fd;

	write_text("/proc/sys/vm/drop_caches", "1");
	allocate_anon(ptr, BENCH_SIZE);
	benchmark("anon", -1, ptr);
	munmap(ptr, BENCH_SIZE);

	fd = disk_file(MAPPED_FILE);
	ptr = area(fd, BENCH_SIZE);
	benchmark("mapped", fd, ptr);
	munmap(ptr, BENCH_SIZE);
	close(fd);
	write_text("/proc/sys/vm/drop_caches", "1");

	fd = disk_file(CACHED_FILE);
	benchmark("unmapped", fd, NULL);
	close(fd);
}

int main(void)
{
	setvbuf(stdout, NULL, _IOLBF, 0);
	configure();
	check_three_kinds();
	check_unmapped();
	check_cap_and_all();
	benchmarks();
	puts("PASS demote_idle and demote_all");
	reboot(RB_POWER_OFF);
	return 0;
}

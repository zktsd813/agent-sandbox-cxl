/* SPDX-License-Identifier: GPL-2.0 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/kernel-page-flags.h>
#include <linux/mempolicy.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>

int balloon_checks(int diskfd, unsigned char *disk, size_t bytes);

static int PAGES = 1024;
#define SIZE (PAGES * 4096UL)

static void die(const char *what)
{
	perror(what);
	exit(1);
}

static void write_text(const char *path, const char *text)
{
	int fd = open(path, O_WRONLY);

	if (fd < 0 || write(fd, text, strlen(text)) != (ssize_t)strlen(text))
		die(path);
	close(fd);
}

static void reject(const char *path, const char *text)
{
	int fd = open(path, O_WRONLY);

	if (fd < 0)
		die(path);
	errno = 0;
	if (write(fd, text, strlen(text)) != -1 || errno != EINVAL) {
		printf("FAIL accepted invalid sysfs input: %s %s\n", path, text);
		exit(1);
	}
	close(fd);
}

static void show(const char *path)
{
	char buf[8192];
	int fd = open(path, O_RDONLY), n;

	if (fd < 0)
		die(path);
	printf("%s: ", path);
	while ((n = read(fd, buf, sizeof(buf))) > 0)
		fwrite(buf, 1, n, stdout);
	close(fd);
	if (!strcmp(path, "/sys/kernel/mm/pv_copy/stats") &&
	    !access("/sys/kernel/mm/pv_copy/bulk_stats", F_OK))
		show("/sys/kernel/mm/pv_copy/bulk_stats");
}

static unsigned long long pv_requests(void)
{
	unsigned long long requests;
	FILE *file = fopen("/sys/kernel/mm/pv_copy/stats", "r");

	if (!file || fscanf(file, "%llu", &requests) != 1)
		die("pv stats read");
	fclose(file);
	return requests;
}

static void bulk_config_check(void)
{
	const char *names[] = { "bulk_pages", "max_entries", "inflight" };
	const char *low[] = { "512", "1", "1" };
	const char *high[] = { "262144", "65536", "64" };
	const char *bad_low[] = { "511", "0", "0" };
	const char *bad_high[] = { "262145", "65537", "65" };

	/* The same test binary also boots the unmodified 40b comparison image. */
	if (access("/sys/kernel/mm/pv_copy/bulk_pages", F_OK))
		return;
	for (int i = 0; i < 3; i++) {
		char path[128], saved[32];
		FILE *file;

		snprintf(path, sizeof(path), "/sys/kernel/mm/pv_copy/%s", names[i]);
		file = fopen(path, "r");
		if (!file || !fgets(saved, sizeof(saved), file))
			die(path);
		fclose(file);
		reject(path, bad_low[i]);
		reject(path, bad_high[i]);
		reject(path, "-1");
		reject(path, "1 junk");
		write_text(path, low[i]);
		write_text(path, high[i]);
		if (!i)
			write_text(path, "0");
		write_text(path, saved);
		show(path);
	}
	printf("BULK_CONFIG PASS\n");
}

static void bind_zero(void *data)
{
	unsigned long mask = 1;

	if (syscall(SYS_mbind, data, SIZE, MPOL_BIND, &mask, 64, 0))
		die("mbind node 0");
}

static unsigned char pattern(unsigned long offset, unsigned int seed)
{
	return (unsigned char)((offset * 131 + (offset >> 12) * 17 + seed) % 251);
}

static void fill(unsigned char *data, unsigned int seed)
{
	for (unsigned long i = 0; i < SIZE; i++)
		data[i] = pattern(i, seed);
}

static int check(unsigned char *data, unsigned int seed, int node, const char *name)
{
	void **pages = malloc((size_t)PAGES * sizeof(*pages));
	int *status = malloc((size_t)PAGES * sizeof(*status)), wrong = 0;

	if (!pages || !status)
		die("page query arrays");

	for (int i = 0; i < PAGES; i++)
		pages[i] = data + 4096UL * i;
	if (syscall(SYS_move_pages, 0, PAGES, pages, NULL, status, 0))
		die("move_pages query");
	/* Under balloon pressure a clean ext4 PTE can legitimately be evicted.
	 * Verify the refaulted byte and query residency again. Keep the 41
	 * fixed-node checks on the original, pre-touch placement snapshot. */
	if (node < 0) {
		int refaults = 0;
		for (int i = 0; i < PAGES; i++) {
			unsigned long off = i * 4096UL;
			if (status[i] == -ENOENT) {
				if (data[off] != pattern(off, seed)) {
					printf("FAIL refault %s offset=%lu expected=%u actual=%u\n",
					       name, off, pattern(off, seed), data[off]);
					free(pages);
					free(status);
					return 1;
				}
				refaults++;
			}
		}
		if (refaults && syscall(SYS_move_pages, 0, PAGES, pages, NULL, status, 0))
			die("post-refault query");
		printf("REFAULT %s pages=%d\n", name, refaults);
	}
	for (int i = 0; i < PAGES; i++)
		if (status[i] < 0 || (node >= 0 && status[i] != node))
			wrong++;
	for (unsigned long i = 0; i < SIZE; i++) {
		if (data[i] != pattern(i, seed)) {
			printf("FAIL content %s offset=%lu expected=%u actual=%u\n",
			       name, i, pattern(i, seed), data[i]);
			return 1;
		}
	}
	printf("CHECK %s expected_node=%d wrong_node=%d pages=%d content=PASS\n",
	       name, node, wrong, PAGES);
	free(pages);
	free(status);
	return wrong != 0;
}

/* 40 correctness checks reuse the byte-pattern and placement checks above. */
static unsigned long long read_counter(const char *path, const char *key)
{
  FILE *file = fopen(path, "r");
  char line[256], name[80]; unsigned long long value;
  if (!file) die(path);
  while (fgets(line, sizeof(line), file)) {
    if (sscanf(line, "%79s %llu", name, &value) == 2 && !strcmp(name, key)) {
      fclose(file); return value;
    }
  }
  fclose(file); die(key); return 0;
}

static unsigned long pfn_at(void *address)
{
  unsigned long long entry;
  int fd = open("/proc/self/pagemap", O_RDONLY);
  if (fd < 0 || pread(fd, &entry, sizeof(entry), ((unsigned long)address >> 12) * 8) != 8)
    die("pagemap");
  close(fd);
  if (!(entry & (1ULL << 63))) die("nonpresent pagemap");
  return entry & ((1ULL << 55) - 1);
}

static unsigned char *allocate_node(size_t bytes, int node, int locked)
{
  unsigned char *data = mmap(NULL, bytes, PROT_READ | PROT_WRITE,
                            MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
  unsigned long mask = 1UL << node;
  if (data == MAP_FAILED || syscall(SYS_mbind, data, bytes, MPOL_BIND, &mask, 64, 0))
    die("allocate_node");
  madvise(data, bytes, MADV_NOHUGEPAGE);
  /* Mark the VMA locked before population: otherwise kswapd can demote the
     pressure fixture during its initial fault loop, before the later mlock. */
  if (locked && mlock(data, bytes)) die("mlock before population");
  for (size_t i = 0; i < bytes; i += 4096) data[i] = 123;
  return data;
}

static unsigned long node0_free_pages(void)
{
  FILE *file = fopen("/sys/devices/system/node/node0/meminfo", "r");
  char line[256]; unsigned long value;
  if (!file) die("node0 free");
  while (fgets(line, sizeof(line), file))
    if (sscanf(line, "Node 0 MemFree: %lu", &value) == 1) { fclose(file); return value / 4; }
  fclose(file); die("node0 free field"); return 0;
}

static void read_records(unsigned long long *values)
{
  FILE *file = fopen("/sys/kernel/mm/page_idle/promote_back_records", "r");
  if (!file) die("bitmap records");
  for (int i = 0; i < 6; i++)
    if (fscanf(file, "%llu", &values[i]) != 1) die("bitmap record fields");
  fclose(file);
}

static int track_off_check(void)
{
  unsigned long long records[6];
  read_records(records);
  for (int i = 0; i < 6; i++) if (records[i]) return 1;
  unsigned char *data = allocate_node(16UL << 20, 0, 0);
  /* B: guest CPU demote_all with tracking left at its boot default, zero. */
  write_text("/sys/kernel/mm/pv_copy/enabled", "0");
  write_text("/proc/sys/kernel/numa_balancing", "2");
  write_text("/sys/kernel/mm/numa/demotion_enabled", "1");
  write_text("/sys/kernel/mm/numa/pagecache_promotion", "0");
  write_text("/sys/kernel/mm/page_idle/demote_all", "0 1 0");
  munmap(data, 16UL << 20);
  read_records(records);
  for (int i = 0; i < 6; i++) if (records[i]) return 1;
  printf("TRACK_OFF PASS bitmap_bytes=%llu bitmap_nodes=%llu numa_balancing=2 demotion_enabled=1\n",
         records[4], records[5]);
  write_text("/proc/sys/kernel/numa_balancing", "0");
  write_text("/sys/kernel/mm/numa/demotion_enabled", "0");
  return 0;
}

static int promote_call(int idx, unsigned long cap, unsigned long long *v)
{
  char command[160];
  snprintf(command, sizeof(command), "/trx3 promote-back %d 1 0 %lu /tmp/promote.tsv", idx, cap);
  if (system(command)) die("trx3 promote-back");
  FILE *file = fopen("/sys/kernel/mm/page_idle/promote_back", "r");
  if (!file) die("promote stats");
  for (int i = 0; i < 13; i++) if (fscanf(file, "%llu", &v[i]) != 1) die("promote fields");
  fclose(file);
  show("/sys/kernel/mm/page_idle/promote_back");
  return 0;
}

static int promote_checks(unsigned char *anon, unsigned char *cache, unsigned char *disk,
                          unsigned char *victim, const char *enabled)
{
  int fail = 0;
  unsigned long *old = malloc(PAGES * sizeof(*old));
  unsigned long long v[13], auto_before = read_counter("/proc/vmstat", "pgpromote_success");
  unsigned long long before[6], after[6];
  if (!old) die("PFN list");
  /* No migration runs here. Every bit removal would change gone/moved;
     unchanged counters and record totals therefore imply an unchanged set. */
  usleep(100000);
  read_records(before);
  for (int round = 0; round < 8; round++) {
    unsigned char *untracked = allocate_node(64UL << 20, 0, 0);
    if (munmap(untracked, 64UL << 20)) die("untracked node0 free");
    read_records(after);
    if (memcmp(before, after, sizeof(before))) fail = 1;
  }
  printf("NODE0_FREE %s pages=131072 bitmap_bytes=%llu bitmap_nodes=%llu\n",
         fail ? "FAIL" : "PASS", after[4], after[5]);
  for (int i = 0; i < PAGES; i++) old[i] = pfn_at(victim + i * 4096UL);
  read_records(before);
  if (munmap(victim, SIZE)) die("free victim");
  read_records(after);
  unsigned long long gone = after[2] - before[2];
  if (gone < (unsigned)PAGES) fail = 1;
  printf("NODE1_FREE %s gone_pages=%llu\n", gone >= (unsigned)PAGES ? "PASS" : "FAIL", gone);
  /* New node-1 allocations are outside the saved set. Demand actual PFN reuse,
     so passing this test cannot be explained by a different allocator choice. */
  size_t fresh_size = 64UL << 20;
  unsigned char *fresh = allocate_node(fresh_size, 1, 0);
  unsigned reused = 0;
  for (size_t i = 0; i < fresh_size; i += 4096) {
    unsigned long pfn = pfn_at(fresh + i);
    for (int j = 0; j < PAGES; j++) if (old[j] == pfn) { reused++; break; }
  }
  printf("PFN_REUSE pages=%u\n", reused);
  if (!reused) fail = 1;
  free(old);
  /* Explicitly move a recorded shmem folio by the ordinary syscall reason. */
  void *one = cache; int node = 0, status;
  if (syscall(SYS_move_pages, 0, 1, &one, &node, &status, MPOL_MF_MOVE) || status != 0)
    die("manual move");
  promote_call(0, 1, v);
  if (v[2] > 1) fail = 1;
  promote_call(1, 0, v);
  printf("RETURN_SET gone=%llu moved=%llu migrated=%llu\n", v[3], v[4], v[2]);
  if (v[3] < (unsigned)PAGES || !v[4] || !v[2] || v[6]) fail = 1;
  fail |= check(anon, 11, 0, "promote-anon");
  fail |= check(cache, 79, 0, "promote-shmem");
  fail |= check(disk, 157, 0, "promote-ext4");
  for (size_t i = 0; i < fresh_size; i += 4096) {
    one = fresh + i;
    if (syscall(SYS_move_pages, 0, 1, &one, NULL, &status, 0) || status != 1 || fresh[i] != 123) {
      printf("FAIL untracked/reused page offset=%zu node=%d\n", i, status); fail = 1; break;
    }
  }
  if (read_counter("/proc/vmstat", "pgpromote_success") != auto_before) fail = 1;
  printf("UNTRACKED_STAYS_NODE1 %s\n", fail ? "FAIL" : "PASS");
  munmap(fresh, fresh_size);

  /* Include more returnable pages than the high-watermark margin plus
     both vCPUs' PCP caches. Otherwise a 4 MiB THP fixture can return its
     entire small record set without ever exercising the nospace branch. */
  size_t return_bytes = 16UL << 20;
  unsigned char *returnable = allocate_node(return_bytes, 0, 0);
  if (system("/trx3 demote-all 2 0 1 0 /tmp/demote-second.tsv")) die("second demote");
  /* Fill node 0 just above its high watermark with locked, untracked pages.
     No guest OOM or reclaim is needed to exercise the stopping condition. */
  FILE *file = fopen("/proc/zoneinfo", "r");
  char line[256]; int zone_node = -1, next_node;
  unsigned long high = 0, zone_free = 0, zone_high = 0, usable_free = 0, value;
  if (!file) die("zoneinfo");
  while (fgets(line, sizeof(line), file)) {
    if (sscanf(line, "Node %d,", &next_node) == 1) {
      if (zone_node == 0 && zone_free) { usable_free = zone_free; high = zone_high; }
      zone_node = next_node; zone_free = zone_high = 0; continue;
    }
    if (sscanf(line, " pages free %lu", &value) == 1) zone_free = value;
    if (sscanf(line, " high %lu", &value) == 1) zone_high = value;
  }
  if (zone_node == 0 && zone_free) { usable_free = zone_free; high = zone_high; }
  fclose(file);
  if (usable_free <= high + 8192) die("not enough room for fixture");
  unsigned long target_free = high + 2048;
  size_t fill_size = (node0_free_pages() - target_free - 4096) * 4096UL;
  printf("SPACE_FILL zone_free_pages=%lu high_pages=%lu target_free_pages=%lu fill_bytes=%zu\n",
         usable_free, high, target_free, fill_size);
  unsigned char *filler = allocate_node(fill_size, 0, 1), *extra[128];
  unsigned extra_count = 0;
  /* Free counters settle while large allocations drain PCP/LRU batches.
     Re-read actual free space, then approach the safe target in small chunks. */
  while (node0_free_pages() > target_free + 256 && extra_count < 128) {
    extra[extra_count] = allocate_node(1UL << 20, 0, 1);
    extra_count++;
  }
  printf("SPACE_FILLED free_pages=%lu extra_chunks=%u\n", node0_free_pages(), extra_count);
  promote_call(2, 0, v);
  printf("NOSPACE stop=%llu migrated=%llu\n", v[6], v[2]);
  if (v[6] != 1) fail = 1;
  munmap(filler, fill_size);
  for (unsigned i = 0; i < extra_count; i++) munmap(extra[i], 1UL << 20);
  promote_call(3, 0, v);
  for (size_t i = 0; i < return_bytes; i += 4096)
    if (returnable[i] != 123) { fail = 1; break; }
  munmap(returnable, return_bytes);
  fail |= check(anon, 11, 0, "after-space-anon");
  fail |= check(cache, 79, 0, "after-space-shmem");
  fail |= check(disk, 157, 0, "after-space-ext4");

  /* Run the actual trx3 run background path with memory tiering still on. */
  write_text("/proc/sys/kernel/numa_balancing", "2");
  if (system("/trx3 demote-all 3 0 1 0 /tmp/demote-bg.tsv")) die("bg demote");
  file = fopen("/job/promote-back", "w");
  if (!file) die("bg policy");
  fputs("bg 1 0 0\n", file); fclose(file);
  file = fopen("/job/bg.sh", "w");
  fputs("/bin/busybox sleep 1\n", file); fclose(file);
  if (system("/trx3 run 1 30 /job/bg.sh")) die("bg run");
  unlink("/job/promote-back");
  show("/job/out/bg-overlap.tsv");
  file = fopen("/job/out/bg-overlap.tsv", "r");
  if (!file || !fgets(line, sizeof(line), file)) die("bg header");
  unsigned long long times[7];
  for (int i = 0; i < 7; i++) if (fscanf(file, "%llu", &times[i]) != 1) die("bg row");
  fclose(file);
  if (!times[5] || times[3] < times[1] || times[4] <= times[3]) fail = 1;
  fail |= check(anon, 11, 0, "bg-anon");
  fail |= check(cache, 79, 0, "bg-shmem");
  fail |= check(disk, 157, 0, "bg-ext4");
  write_text("/proc/sys/kernel/numa_balancing", "0");
  if (system("/trx3 demote-all 4 0 1 0 /tmp/demote-reset1.tsv") ||
      system("/trx3 demote-all 5 0 1 0 /tmp/demote-reset2.tsv")) die("reset demote");
  promote_call(5, 0, v);
  fail |= check(anon, 11, 1, "reset-does-not-return-old-set");
  show("/sys/kernel/mm/page_idle/promote_back_records");
  read_records(before);
  write_text("/sys/kernel/mm/page_idle/promote_back_track", "0");
  read_records(after);
  for (int i = 0; i < 4; i++) if (after[i]) fail = 1;
  if (before[4] != after[4] || before[5] != after[5]) fail = 1;
  reject("/sys/kernel/mm/page_idle/promote_back", "1 0");
  write_text("/sys/kernel/mm/page_idle/promote_back_track", "1");
  read_records(after);
  if (before[4] != after[4] || before[5] != after[5]) fail = 1;
  printf("TRACK_TOGGLE %s bitmap_bytes=%llu bitmap_nodes=%llu\n",
         fail ? "FAIL" : "PASS", after[4], after[5]);
  show("/sys/kernel/mm/pv_copy/stats");
  printf("PROMOTE_RESULT %s enabled=%s\n", fail ? "FAIL" : "PASS", enabled);
  printf("GUEST_RESULT %s\n", fail ? "FAIL" : "PASS");
  return fail;
}

/* These fixtures run only when requested by tcg-check --scan/--hint-promote. */
static int location(void *page)
{
	int node = -1;

	if (syscall(SYS_move_pages, 0, 1, &page, NULL, &node, 0))
		die("query placement");
	return node;
}

static void hold_page(unsigned char *page, int pipefd[2])
{
	struct iovec iov = { .iov_base = page, .iov_len = 4096 };

	if (pipe(pipefd) || vmsplice(pipefd[1], &iov, 1, 0) != 4096)
		die("hold extra page reference");
}

static void compare_scan(void)
{
	unsigned long same, pfn_only, lru_only;
	FILE *file = fopen("/sys/kernel/mm/page_idle/demote_compare", "r");

	if (!file || fscanf(file, "%lu %lu %lu", &same, &pfn_only, &lru_only) != 3)
		die("demote_compare");
	fclose(file);
	printf("SCAN_SET common=%lu pfn_only=%lu lru_only=%lu\n", same, pfn_only, lru_only);
	if (!same || pfn_only || lru_only)
		exit(1);
}

static unsigned long long folded_vmstat(const char *key)
{
	char buf[128];
	int fd = open("/proc/sys/vm/stat_refresh", O_RDONLY);

	if (fd < 0 || read(fd, buf, sizeof(buf)) < 0)
		die("stat_refresh");
	close(fd);
	return read_counter("/proc/vmstat", key);
}

static unsigned long long queued_now(void)
{
	unsigned long long pending;
	FILE *stats = fopen("/sys/kernel/mm/pv_promote/stats", "r");
	if (!stats || fscanf(stats, "%*s %*s %*s %*s %*s %llu", &pending) != 1)
		die("read pending");
	fclose(stats);
	return pending;
}

/* Observe the test page while kpromoted owns its isolation reference. */
static int isolated_slow_page(unsigned char *page)
{
	uint64_t pte, flags;
	unsigned char byte = *page;
	int pm = open("/proc/self/pagemap", O_RDONLY);
	int kf = open("/proc/kpageflags", O_RDONLY);

	if (pm < 0 || kf < 0 || pread(pm, &pte, sizeof(pte), (uintptr_t)page / 4096 * 8) != 8)
		die("read pagemap");
	close(pm);
	/* Migration can install a swap-like entry between the load and pagemap read. */
	if (!(pte & (1ULL << 63))) {
		close(kf);
		return 0;
	}
	if (pread(kf, &flags, sizeof(flags), (pte & ((1ULL << 55) - 1)) * 8) != 8)
		die("read page flags");
	close(kf);
	if ((flags & (1ULL << KPF_LRU)) || location(page) != 1)
		return 0;
	*(volatile unsigned char *)page = byte ^ 1;
	*(volatile unsigned char *)page = byte;
	return location(page) == 1;
}

static int exercise_writes(unsigned char *anon, int watch, unsigned int seconds)
{
	struct timespec start, now;
	unsigned int passes = 0;
	int observed = -1;

	clock_gettime(CLOCK_MONOTONIC, &start);
	do {
		for (int i = 0; i < PAGES; i++) {
			unsigned long off = i * 4096UL;
			if (anon[off] != (pattern(off, 11) ^ (passes & 1)))
				exit(1);
			anon[off] ^= 1;
		}
		if (watch && !(passes % 32) && observed < 0 && queued_now())
			for (int i = 0; i < watch; i++)
				if (isolated_slow_page(anon + i * 4096UL)) {
					observed = i;
					break;
				}
		passes++;
		clock_gettime(CLOCK_MONOTONIC, &now);
		if (observed >= 0 && location(anon + observed * 4096UL) == 0)
			break;
	} while (now.tv_sec - start.tv_sec < seconds);
	if (passes & 1)
		for (int i = 0; i < PAGES; i++)
			anon[i * 4096UL] ^= 1;
	return observed;
}

static int check_hint_promotion(unsigned char *anon, int huge)
{
	const char *balance = "/proc/sys/kernel/numa_balancing";
	const char *control = "/sys/kernel/mm/pv_promote/enabled";
	unsigned long long f, queued, skipped, moved, failed, pending, batches, retry, requests, cpu, fault_cpu;
	unsigned long long before = pv_requests(), successes = folded_vmstat("pgpromote_success");
	unsigned long mask = 1;
	FILE *stats = fopen("/job/hint-promote", "r");
	char mode[8];
	int hold[2];

	if (!stats || fscanf(stats, "%7s", mode) != 1)
		die("hint-promote mode");
	fclose(stats);
	int sync = !strcmp(mode, "sync");
	int test_retry = !strcmp(mode, "retry");
	write_text("/sys/kernel/mm/pv_promote/account", "1");
	if (!strcmp(mode, "batch") && !huge && node0_free_pages() < 262144) {
		const char *rate = "/proc/sys/kernel/numa_balancing_promote_rate_limit_MBps";
		size_t partial = (PAGES / 2) * 4096UL;
		unsigned long long candidates = folded_vmstat("pgpromote_candidate");
		char saved_rate[32];
		FILE *sysctl = fopen(rate, "r");
		if (!sysctl || !fgets(saved_rate, sizeof(saved_rate), sysctl))
			die(rate);
		fclose(sysctl);
		if (syscall(SYS_mbind, anon, partial / 2, MPOL_BIND | MPOL_F_NUMA_BALANCING, &mask, 64, 0))
			die("bind slow probe");
		write_text("/sys/kernel/mm/pv_promote/batch_pages", "512");
		write_text("/sys/kernel/mm/pv_promote/delay_ms", "500");
		write_text(rate, "0");
		write_text(control, "1");
		write_text(balance, "2");
		exercise_writes(anon, 0, 5);
		unsigned long long denied = folded_vmstat("pgpromote_candidate") - candidates;
		printf("HINT_RATE rate_zero_candidates=%llu requests=%llu pending=%llu first_node=%d\n",
		       denied, pv_requests() - before, queued_now(), location(anon));
		if (!denied || pv_requests() != before || queued_now() || location(anon) != 1)
			return 1;
		write_text(rate, saved_rate);
		if (syscall(SYS_mbind, anon, partial, MPOL_BIND | MPOL_F_NUMA_BALANCING, &mask, 64, 0))
			die("extend eligible range");
		int index = exercise_writes(anon, PAGES / 2, 14);
		int final_node = index < 0 ? -1 : location(anon + index * 4096UL);
		printf("HINT_DELAY isolated_writable_page=%d final_node=%d\n", index, final_node);
		if (index < 0 || final_node != 0)
			return 1;
	}
	/* The first demote placed this verified mapping on node 1. Policy now
	 * allows normal NUMA hinting toward CPU node 0 without moving it here.
	 */
	if (syscall(SYS_mbind, anon, SIZE, MPOL_BIND | MPOL_F_NUMA_BALANCING, &mask, 64, 0))
		die("mbind balancing");
	if (test_retry)
		hold_page(anon, hold);
	write_text("/sys/kernel/mm/pv_promote/batch_pages", "32");
	write_text("/sys/kernel/mm/pv_promote/delay_ms", "5");
	write_text("/sys/kernel/mm/pv_promote/retries", "1");
	write_text(control, sync ? "0" : "1");
	write_text(balance, "2");
	exercise_writes(anon, 0, 8);
	write_text(control, "0"); /* drain while tiering is still enabled */
	write_text(balance, "0");
	stats = fopen("/sys/kernel/mm/pv_promote/stats", "r");
	if (!stats || fscanf(stats, "%llu %llu %llu %llu %llu %llu %llu %llu %llu %llu %llu",
			     &f, &queued, &skipped, &moved, &failed, &pending, &batches,
			     &retry, &requests, &cpu, &fault_cpu) != 11)
		die("pv_promote/stats");
	fclose(stats);
	show("/sys/kernel/mm/pv_promote/stats");
	unsigned long long after = pv_requests(), vmstat = folded_vmstat("pgpromote_success") - successes;
	int hot = 0;
	for (int i = 0; i < PAGES; i++)
		hot += location(anon + i * 4096UL) == 0;
	if (sync) {
		printf("HINT_SYNC requests=%llu vmstat=%llu hot=%d\n", after - before, vmstat, hot);
		return !f || !fault_cpu || !hot || vmstat < (unsigned int)hot || queued || skipped ||
		       moved || failed || pending || batches || retry || requests || cpu || after != before ||
		       check(anon, 11, -1, "sync-hint-write");
	}
	printf("HINT_COPY start=%llu end=%llu requests=%llu moved=%llu vmstat=%llu hot=%d\n",
	       before, after, requests, moved, vmstat, hot);
	if (test_retry) {
		int node = location(anon);

		close(hold[0]);
		close(hold[1]);
		printf("HINT_RETRY batches=%llu retries=%llu failed_pages=%llu held_node=%d\n",
		       batches, retry, failed, node);
		if (!retry || !failed || retry >= batches || node != 1)
			return 1;
	}
	return !hot || !f || !cpu || !fault_cpu || !requests || !batches || moved <= batches ||
	       vmstat != moved || moved + failed != queued || pending || after - before != requests ||
	       check(anon, 11, -1, "hint-write");
}

int main(int argc, char **argv)
{
	unsigned char *anon, *cache, *disk, *victim = NULL;
	int promote = argc > 4 && !strcmp(argv[4], "promote");
	int fd, diskfd, fail = 0, pipefd[2];
	int scan = !access("/job/demote-scan", F_OK);
	unsigned char *locked = NULL, *pinned = NULL;
	const char *enabled = argc > 1 ? argv[1] : "1";
	int huge = argc > 2 && !strcmp(argv[2], "huge");
	if (argc > 3) {
		int mib = atoi(argv[3]);
		if (mib < 1 || mib > 1024)
			return 2;
		PAGES = mib * 256;
	}

	setvbuf(stdout, NULL, _IONBF, 0);
	bulk_config_check();
	reject("/sys/kernel/mm/page_idle/demote_all", "0 0");
	reject("/sys/kernel/mm/page_idle/demote_all", "-1 1");
	reject("/sys/kernel/mm/page_idle/demote_all", "0 2");
	reject("/sys/kernel/mm/page_idle/demote_all", "0 1 2");
	reject("/sys/kernel/mm/page_idle/demote_all", "0 1 junk");
	reject("/sys/kernel/mm/page_idle/demote_all", "0 1 0 extra");
	reject("/sys/kernel/mm/pv_copy/enabled", "2");
	reject("/sys/kernel/mm/pv_copy/reasons", "2048");
	show("/sys/kernel/mm/pv_copy/enabled");
	show("/sys/kernel/mm/pv_copy/reasons");
	/* Existing turn interface still accepts the count/mark operation. */
	write_text("/sys/kernel/mm/page_idle/turn", "0 -1 1");
	show("/sys/kernel/mm/page_idle/turn");
	/* Keep migration checks deterministic: no automatic promotions. */
	write_text("/proc/sys/kernel/numa_balancing", "0");
	write_text("/sys/kernel/mm/transparent_hugepage/enabled",
		   huge ? "madvise" : "never");
	write_text("/sys/kernel/mm/pv_copy/enabled", enabled);
	if (promote) {
		reject("/sys/kernel/mm/page_idle/promote_back_track", "2");
		reject("/sys/kernel/mm/page_idle/promote_back", "1 0");
		fail |= track_off_check();
		write_text("/sys/kernel/mm/pv_copy/enabled", enabled);
		write_text("/sys/kernel/mm/page_idle/promote_back_track", "1");
		reject("/sys/kernel/mm/page_idle/promote_back", "0 0");
		reject("/sys/kernel/mm/page_idle/promote_back", "-1 1");
		reject("/sys/kernel/mm/page_idle/promote_back", "1 2");
		reject("/sys/kernel/mm/page_idle/promote_back", "1 0 -1");
		reject("/sys/kernel/mm/page_idle/promote_back", "1 0 junk");
		reject("/sys/kernel/mm/page_idle/promote_back", "1 0 0 extra");
		write_text("/sys/kernel/mm/page_idle/promote_back", "1 0");
		write_text("/sys/kernel/mm/numa/pagecache_promotion", "0");
		write_text("/sys/kernel/mm/pv_copy/reasons", "1280");
		victim = allocate_node(SIZE, 0, 0);
	}
	anon = mmap(NULL, SIZE, PROT_READ | PROT_WRITE,
		    MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	fd = open("/tmp/cache-pattern", O_CREAT | O_RDWR, 0600);
	diskfd = open("/disk/cache-pattern", O_CREAT | O_RDWR, 0600);
	if (anon == MAP_FAILED || fd < 0 || diskfd < 0 ||
	    ftruncate(fd, SIZE) || ftruncate(diskfd, SIZE))
		die("allocate");
	cache = mmap(NULL, SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	disk = mmap(NULL, SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, diskfd, 0);
	if (cache == MAP_FAILED || disk == MAP_FAILED)
		die("mmap cache");
	if (huge && madvise(anon, SIZE, MADV_HUGEPAGE))
		die("madvise huge");
	bind_zero(anon);
	bind_zero(cache);
	bind_zero(disk);
	fill(anon, 11);
	fill(cache, 79);
	fill(disk, 157);
	if (msync(disk, SIZE, MS_SYNC))
		die("msync");
	if (huge)
		show("/proc/self/smaps_rollup");
	fail |= check(anon, 11, 0, "anon-before");
	fail |= check(cache, 79, 0, "shmem-before");
	fail |= check(disk, 157, 0, "ext4-before");
	show("/proc/self/numa_maps");
	if (scan) {
		FILE *mode = fopen("/job/demote-scan", "r");
		char name[8];
		if (!mode || fscanf(mode, "%7s", name) != 1)
			die("demote-scan");
		fclose(mode);
		write_text("/sys/module/page_idle/parameters/demote_lru", !strcmp(name, "lru") ? "1" : "0");
		locked = allocate_node(4096, 0, 1);
		pinned = allocate_node(4096, 0, 0);
		hold_page(pinned, pipefd);
		compare_scan();
	}
	if (argc > 4 && !strcmp(argv[4], "balloon")) {
		fail |= balloon_checks(diskfd, disk, SIZE);
		show("/sys/kernel/mm/page_idle/demote_all");
		if (scan)
			show("/sys/kernel/mm/page_idle/demote_scan_work");
		show("/sys/kernel/mm/pv_copy/stats");
		fail |= check(anon, 11, -1, "balloon-anon");
		fail |= check(cache, 79, -1, "balloon-shmem");
		fail |= check(disk, 157, -1, "balloon-ext4");
		printf("GUEST_RESULT %s\n", fail ? "FAIL" : "PASS");
		return fail;
	}
	if (system("/trx3 demote-all 0 0 1 0 /tmp/demote-first.tsv"))
		die("trx3 first demote-all");
	show("/tmp/demote-first.tsv");
	show("/sys/kernel/mm/page_idle/demote_all");
	show("/sys/kernel/mm/pv_copy/stats");
	if (scan) {
		show("/sys/kernel/mm/page_idle/demote_scan_work");
		int l = location(locked), p = location(pinned);
		printf("SCAN_SPECIAL mlocked_node=%d pinned_node=%d\n", l, p);
		fail |= l != 1 || p != 0 || locked[0] != 123 || pinned[0] != 123;
		close(pipefd[0]);
		close(pipefd[1]);
		munmap(locked, 4096);
		munmap(pinned, 4096);
	}
	fail |= check(anon, 11, 1, "anon-after");
	fail |= check(cache, 79, 1, "shmem-after");
	fail |= check(disk, 157, 1, "ext4-after");
	show("/proc/self/numa_maps");
	if (!access("/job/hint-promote", F_OK))
		fail |= check_hint_promotion(anon, huge);
	if (promote) return fail | promote_checks(anon, cache, disk, victim, enabled);
	unsigned long long records[6];
	read_records(records);
	for (int i = 0; i < 6; i++) if (records[i]) fail = 1;
	printf("TRACK_OFF %s bitmap_bytes=%llu bitmap_nodes=%llu\n",
	       fail ? "FAIL" : "PASS", records[4], records[5]);
	/* Exercise trx3 and clean, unmapped file eviction, including data readback. */
	if (munmap(disk, SIZE))
		die("munmap disk");
	if (system("/trx3 demote-all 7 1 0 1 /tmp/demote.tsv"))
		die("trx3 demote-all");
	show("/tmp/demote.tsv");
	show("/sys/kernel/mm/page_idle/demote_all");
	disk = mmap(NULL, SIZE, PROT_READ, MAP_SHARED, diskfd, 0);
	if (disk == MAP_FAILED)
		die("remap disk");
	/* Refault node may vary; verify every byte, independent of placement. */
	for (unsigned long i = 0; i < SIZE; i++)
		if (disk[i] != pattern(i, 157)) {
			printf("FAIL dropped-file readback offset=%lu\n", i);
			fail = 1;
			break;
		}
	/* E: the legacy K=1 path must reach the same MR_DEMOTION offload hook.
	 * Mark first, then leave the patterns untouched until the next turn. */
	unsigned long long before = pv_requests();
	if (system("/trx3 turn -1 0 /tmp/turns.tsv") ||
	    system("/trx3 turn 8 1 /tmp/turns.tsv"))
		die("trx3 legacy turn");
	unsigned long long after = pv_requests();
	printf("TURN_OFFLOAD requests_before=%llu requests_after=%llu\n", before, after);
	if ((!strcmp(enabled, "1") && after <= before) ||
	    (!strcmp(enabled, "0") && after != before))
		fail = 1;
	show("/tmp/turns.tsv");
	fail |= check(anon, 11, 1, "anon-legacy-turn");
	fail |= check(cache, 79, 1, "shmem-legacy-turn");
	show("/sys/kernel/mm/pv_copy/stats");
	printf("GUEST_RESULT %s\n", fail ? "FAIL" : "PASS");
	return fail;
}

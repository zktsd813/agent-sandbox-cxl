/* SPDX-License-Identifier: GPL-2.0 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/mempolicy.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>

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
	for (int i = 0; i < PAGES; i++)
		if (status[i] != node)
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

int main(int argc, char **argv)
{
	unsigned char *anon, *cache, *disk;
	int fd, diskfd, fail = 0;
	const char *enabled = argc > 1 ? argv[1] : "1";
	int huge = argc > 2 && !strcmp(argv[2], "huge");
	if (argc > 3) {
		int mib = atoi(argv[3]);
		if (mib < 1 || mib > 1024)
			return 2;
		PAGES = mib * 256;
	}

	setvbuf(stdout, NULL, _IONBF, 0);
	reject("/sys/kernel/mm/page_idle/demote_all", "0 0");
	reject("/sys/kernel/mm/page_idle/demote_all", "-1 1");
	reject("/sys/kernel/mm/page_idle/demote_all", "0 2");
	reject("/sys/kernel/mm/page_idle/demote_all", "0 1 2");
	reject("/sys/kernel/mm/page_idle/demote_all", "0 1 junk");
	reject("/sys/kernel/mm/page_idle/demote_all", "0 1 0 extra");
	reject("/sys/kernel/mm/pv_copy/enabled", "2");
	reject("/sys/kernel/mm/pv_copy/reasons", "1024");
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
	if (system("/trx3 demote-all 0 0 1 0 /tmp/demote-first.tsv"))
		die("trx3 first demote-all");
	show("/tmp/demote-first.tsv");
	show("/sys/kernel/mm/page_idle/demote_all");
	show("/sys/kernel/mm/pv_copy/stats");
	fail |= check(anon, 11, 1, "anon-after");
	fail |= check(cache, 79, 1, "shmem-after");
	fail |= check(disk, 157, 1, "ext4-after");
	show("/proc/self/numa_maps");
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

/* SPDX-License-Identifier: GPL-2.0 */
#define _GNU_SOURCE
#include <fcntl.h>
#include <linux/mempolicy.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>

#define CHUNK (8UL << 20)
/* Kernel placement varies at boot. Leave room for two further chunks if
 * node 0 still has headroom after the original 336 MiB of pressure. */
#define CHUNKS 44

static void die(const char *name)
{
	perror(name);
	exit(1);
}

static unsigned long long counter(const char *path, const char *key)
{
	FILE *file = fopen(path, "r");
	char name[128];
	unsigned long long value;

	if (!file)
		die(path);
	if (!key) {
		if (fscanf(file, "%llu", &value) != 1)
			die(path);
		fclose(file);
		return value;
	}
	while (fscanf(file, "%127s %llu", name, &value) == 2)
		if (!strcmp(name, key)) {
			fclose(file);
			return value;
		}
	fclose(file);
	die(key);
	return 0;
}

static void show(const char *path)
{
	char buf[1024];
	FILE *file = fopen(path, "r");

	if (!file || !fgets(buf, sizeof(buf), file))
		die(path);
	printf("%s: %s", path, buf);
	fclose(file);
}

int main(void)
{
	unsigned char *blocks[CHUNKS];
	unsigned long mask = 1;
	unsigned long long before, after, first, last;
	int count = 0, fail = 0;
	FILE *file = fopen("/sys/kernel/mm/numa/demotion_enabled", "w");

	setvbuf(stdout, NULL, _IONBF, 0);
	if (!file || fputs("1\n", file) == EOF || fclose(file))
		die("demotion_enabled");
	before = counter("/proc/vmstat", "pgdemote_kswapd");
	first = counter("/sys/kernel/mm/pv_copy/stats", NULL);
	/* A bounded, node-0-only allocation wakes kswapd. Leave node 1 free. */
	for (; count < CHUNKS; count++) {
		unsigned char *data = mmap(NULL, CHUNK, PROT_READ | PROT_WRITE,
					  MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);

		if (data == MAP_FAILED ||
		    syscall(SYS_mbind, data, CHUNK, MPOL_BIND, &mask, 64, 0) ||
		    madvise(data, CHUNK, MADV_NOHUGEPAGE))
			die("node0 pressure allocation");
		blocks[count] = data;
		memset(data, count + 1, CHUNK);
		usleep(20000);
		if (counter("/proc/vmstat", "pgdemote_kswapd") > before) {
			count++;
			break;
		}
	}
	usleep(200000);
	after = counter("/proc/vmstat", "pgdemote_kswapd");
	last = counter("/sys/kernel/mm/pv_copy/stats", NULL);
	for (int i = 0; i < count; i++) {
		for (unsigned long pos = 0; pos < CHUNK; pos++)
			if (blocks[i][pos] != i + 1) {
				printf("FAIL pressure content block=%d offset=%lu\n", i, pos);
				fail = 1;
				break;
			}
		munmap(blocks[i], CHUNK);
	}
	printf("KSWAPD_OFFLOAD requests_before=%llu requests_after=%llu demoted_pages=%llu allocated_mib=%d content=%s\n",
	       first, last, after - before, count * 8, fail ? "FAIL" : "PASS");
	show("/sys/kernel/mm/pv_copy/stats");
	show("/sys/kernel/mm/pv_copy/bulk_stats");
	return fail || after <= before || last <= first;
}

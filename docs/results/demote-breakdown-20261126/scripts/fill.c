// fill TYPE MIB PATH READYFILE
// cache : write file, fsync, exit            -> clean, unmapped page cache
// dirty : write file, no fsync, exit         -> dirty, unmapped page cache
// anon  : private anon (4 KiB), stay alive   -> mapped anon, mapcount 1
// thp   : private anon, MADV_HUGEPAGE, alive -> 2 MiB anon folios
// mapped: write+fsync file, MAP_SHARED read every page, stay alive -> mapped file
#define _GNU_SOURCE
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

static void die(const char *m) { perror(m); exit(1); }

static void ready(const char *path)
{
	int fd = open(path, O_CREAT | O_WRONLY, 0600);
	if (fd < 0) die("ready");
	close(fd);
}

static void write_file(const char *path, size_t bytes, int do_sync)
{
	static char buf[1 << 20];
	int fd = open(path, O_CREAT | O_TRUNC | O_WRONLY, 0600);
	if (fd < 0) die("open");
	for (size_t off = 0; off < bytes; off += sizeof(buf)) {
		memset(buf, (int)(off >> 20) | 1, sizeof(buf));
		if (write(fd, buf, sizeof(buf)) != sizeof(buf)) die("write");
	}
	if (do_sync && fsync(fd)) die("fsync");
	close(fd);
}

int main(int argc, char **argv)
{
	if (argc != 5) { fprintf(stderr, "usage\n"); return 2; }
	const char *type = argv[1], *path = argv[3], *rdy = argv[4];
	size_t bytes = (size_t)atol(argv[2]) << 20;
	volatile unsigned long sum = 0;

	if (!strcmp(type, "cache") || !strcmp(type, "dirty")) {
		write_file(path, bytes, !strcmp(type, "cache"));
		ready(rdy);
		return 0;
	}
	if (!strcmp(type, "anon") || !strcmp(type, "thp")) {
		char *p = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
		if (p == MAP_FAILED) die("mmap");
		if (madvise(p, bytes, !strcmp(type, "thp") ? MADV_HUGEPAGE : MADV_NOHUGEPAGE)) die("madvise");
		for (size_t i = 0; i < bytes; i += 4096) p[i] = (char)(i >> 12) | 1;
	} else if (!strcmp(type, "mapped")) {
		write_file(path, bytes, 1);
		int fd = open(path, O_RDONLY);
		if (fd < 0) die("open2");
		char *p = mmap(NULL, bytes, PROT_READ, MAP_SHARED, fd, 0);
		if (p == MAP_FAILED) die("mmap2");
		for (size_t i = 0; i < bytes; i += 4096) sum += p[i];
	} else {
		fprintf(stderr, "bad type\n");
		return 2;
	}
	ready(rdy);
	for (;;)
		pause();
}

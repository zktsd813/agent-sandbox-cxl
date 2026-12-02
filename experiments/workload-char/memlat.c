// Idle load latency and read bandwidth of the memory this process is bound to (run under numactl --membind).
//   gcc -O2 -fopenmp -o memlat memlat.c
//   numactl --physcpubind=2-17 --membind=0 ./memlat 2048 16
// Latency: one thread chases a random cycle of 64-byte lines over SIZE_MB, 4 KB pages (no THP).
// Bandwidth: THREADS threads sum disjoint parts of the same buffer.
#define _GNU_SOURCE
#include <omp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <time.h>

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}

int main(int argc, char **argv) {
    size_t mb = argc > 1 ? atol(argv[1]) : 2048, threads = argc > 2 ? atol(argv[2]) : 16;
    size_t bytes = mb << 20, lines = bytes / 64;
    uint64_t *buf = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    madvise(buf, bytes, MADV_NOHUGEPAGE);
    size_t *order = malloc(lines * sizeof(size_t));
    for (size_t i = 0; i < lines; i++) order[i] = i;
    srand(1);
    for (size_t i = lines - 1; i > 0; i--) {
        size_t j = ((size_t)rand() * RAND_MAX + rand()) % (i + 1), t = order[i];
        order[i] = order[j];
        order[j] = t;
    }
    for (size_t i = 0; i < lines; i++) buf[order[i] * 8] = order[(i + 1) % lines] * 8;
    free(order);
    size_t p = 0, steps = 20 * 1000 * 1000;
    for (size_t i = 0; i < 1000000; i++) p = buf[p];
    double t0 = now();
    for (size_t i = 0; i < steps; i++) p = buf[p];
    double lat = (now() - t0) / steps * 1e9;
    double best = 0;
    for (int rep = 0; rep < 5; rep++) {
        uint64_t total = 0;
        t0 = now();
#pragma omp parallel for num_threads(threads) reduction(+ : total) schedule(static)
        for (size_t i = 0; i < bytes / 8; i++) total += buf[i];
        double gbs = bytes / (now() - t0) / 1e9;
        if (gbs > best) best = gbs;
        if (total == 42) puts("");
    }
    printf("size_mb=%zu latency_ns=%.1f read_gbs=%.1f threads=%zu (p=%zu)\n", mb, lat, best, threads, p & 1);
    return 0;
}

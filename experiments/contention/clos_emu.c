// Sandbox-population emulator for the CLOS-scarcity runs (docs/memory-interference-plan.md 7절).
// N threads, each one "sandbox": sleep an LLM wait (exponential, mean GAP_S), then run one tool call whose length is
// lognormal (median DUR_S, sigma DUR_SIGMA, capped at 20 s) and whose kind is
//   light  integer hashing in L1/L2 (compile-like, LLC MPKI ~0),
//   mid    random 8-byte reads over a private 24 MiB buffer (LLC-sized working set: LLC-sensitive),
//   heavy  stream triad over a private 192 MiB buffer (memory bandwidth).
// Heavy propensity: --scenario within  every sandbox draws heavy with P_HEAVY per call,
//                   --scenario between a fraction PRONE of sandboxes ("heavy-prone") draws heavy with P_HEAVY / PRONE,
//                                      the others never (same expected heavy share).
// resctrl placement (needs root): --groups K puts sandbox i in group ctemu<i % K> for the whole run;
// --class GROUP puts heavy-prone sandboxes in GROUP (static per-sandbox class); --dynamic THR:PROT[:LAG_MS] moves a
// sandbox's thread into THR LAG_MS after a heavy call starts and back to PROT when it ends (per-tool-call class).
// Threads float over --cpus (CFS). Prints JSON totals on exit. Build: gcc -O2 -pthread clos_emu.c -o clos_emu -lm
#define _GNU_SOURCE
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t stop;
static int n = 120, groups = 0, between = 0, lag_ms = 0;
static double gap_s = 4.0, dur_s = 0.3, dur_sigma = 1.2, p_heavy = 0.1, p_mid = 0.2, prone = 0.2, duration_s = 60;
static const char *cpus = "2-31,64-95", *class_group = NULL, *thr_group = NULL, *prot_group = NULL;
static unsigned long seed0 = 1;
static cpu_set_t allowed;

struct sb { int id, prone; uint64_t light_ops, mid_reads, heavy_bytes, calls[3], moves; double busy_s[3]; pthread_t t; };

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec / 1e9; }
static uint64_t next_rand(uint64_t *s) { *s ^= *s << 13; *s ^= *s >> 7; *s ^= *s << 17; return *s; }
static double uniform(uint64_t *s) { return (next_rand(s) >> 11) * (1.0 / 9007199254740992.0); }

static void join_group(const char *group) {
    char path[256], tid[32];
    snprintf(path, sizeof path, "/sys/fs/resctrl/%s/tasks", group);
    FILE *f = fopen(path, "w");
    if (!f) return;
    snprintf(tid, sizeof tid, "%ld\n", (long)syscall(SYS_gettid));
    fputs(tid, f);
    fclose(f);
}

static void sleep_s(double s) {
    while (s > 0 && !stop) {
        double step = s < 0.2 ? s : 0.2;
        struct timespec t = {(time_t)step, (long)((step - (time_t)step) * 1e9)};
        nanosleep(&t, NULL);
        s -= step;
    }
}

static void *run(void *arg) {
    struct sb *b = arg;
    pthread_setaffinity_np(pthread_self(), sizeof allowed, &allowed);
    uint64_t rs = seed0 * 0x9e3779b97f4a7c15ull + b->id * 0xbf58476d1ce4e5b9ull + 1;
    size_t mid_n = 24u << 20 >> 3, heavy_n = (192u << 20) / 3 / sizeof(double);
    uint64_t *mid = malloc(mid_n * 8);
    double *x = malloc(heavy_n * 8), *y = malloc(heavy_n * 8), *z = malloc(heavy_n * 8);
    for (size_t i = 0; i < mid_n; i++) mid[i] = i * 2654435761u;
    for (size_t i = 0; i < heavy_n; i++) { x[i] = 0; y[i] = i; z[i] = 1; }
    if (groups) { char g[32]; snprintf(g, sizeof g, "ctemu%d", b->id % groups); join_group(g); }
    else if (class_group && b->prone) join_group(class_group);
    else if (prot_group) join_group(prot_group);
    sleep_s(-log(1 - uniform(&rs)) * gap_s);  // random phase
    double start = now();
    size_t pos = 0;
    uint64_t acc = 0, h = 0x12345;
    while (!stop && now() - start < duration_s) {
        double u = uniform(&rs), ph = between ? (b->prone ? p_heavy / prone : 0) : p_heavy;
        int kind = u < ph ? 2 : (u < ph + p_mid ? 1 : 0);
        double g = sqrt(-2 * log(1 - uniform(&rs))) * cos(2 * M_PI * uniform(&rs));
        double len = fmin(20.0, dur_s * exp(dur_sigma * g)), t0 = now(), until = t0 + len;
        int moved = 0;
        b->calls[kind]++;
        while (!stop && now() < until) {
            if (kind == 0) {
                for (int i = 0; i < 4096; i++) { h ^= h << 13; h ^= h >> 7; h ^= h << 17; h *= 0xff51afd7ed558ccdull; }
                b->light_ops += 4096;
            } else if (kind == 1) {
                for (int i = 0; i < 4096; i++) acc += mid[(acc ^ next_rand(&rs)) % mid_n];
                b->mid_reads += 4096;
            } else {
                if (thr_group && !moved && now() - t0 >= lag_ms / 1000.0) { join_group(thr_group); moved = 1; b->moves++; }
                size_t end = pos + 65536 < heavy_n ? pos + 65536 : heavy_n;
                for (size_t i = pos; i < end; i++) x[i] = y[i] + 1.5 * z[i];
                b->heavy_bytes += (end - pos) * 3 * sizeof(double);
                pos = end == heavy_n ? 0 : end;
            }
        }
        if (moved) join_group(prot_group);
        b->busy_s[kind] += now() - t0;
        sleep_s(-log(1 - uniform(&rs)) * gap_s);
    }
    __asm__ volatile("" :: "r"(acc), "r"(h));
    free(mid); free(x); free(y); free(z);
    return NULL;
}

static void on_signal(int s) { (void)s; stop = 1; }

static void parse_cpus(const char *list) {
    CPU_ZERO(&allowed);
    char *copy = strdup(list), *save = NULL;
    for (char *tok = strtok_r(copy, ",", &save); tok; tok = strtok_r(NULL, ",", &save)) {
        int a, b;
        if (sscanf(tok, "%d-%d", &a, &b) == 2) for (int c = a; c <= b; c++) CPU_SET(c, &allowed);
        else CPU_SET(atoi(tok), &allowed);
    }
    free(copy);
}

int main(int argc, char **argv) {
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i], *v = i + 1 < argc ? argv[i + 1] : NULL;
        if (!strcmp(a, "--n") && v) n = atoi(argv[++i]);
        else if (!strcmp(a, "--cpus") && v) cpus = argv[++i];
        else if (!strcmp(a, "--gap-s") && v) gap_s = atof(argv[++i]);
        else if (!strcmp(a, "--dur-s") && v) dur_s = atof(argv[++i]);
        else if (!strcmp(a, "--dur-sigma") && v) dur_sigma = atof(argv[++i]);
        else if (!strcmp(a, "--p-heavy") && v) p_heavy = atof(argv[++i]);
        else if (!strcmp(a, "--p-mid") && v) p_mid = atof(argv[++i]);
        else if (!strcmp(a, "--scenario") && v) between = !strcmp(argv[++i], "between");
        else if (!strcmp(a, "--prone") && v) prone = atof(argv[++i]);
        else if (!strcmp(a, "--groups") && v) groups = atoi(argv[++i]);
        else if (!strcmp(a, "--class") && v) class_group = argv[++i];
        else if (!strcmp(a, "--protect") && v) prot_group = argv[++i];
        else if (!strcmp(a, "--dynamic") && v) {
            static char buf[128];
            snprintf(buf, sizeof buf, "%s", argv[++i]);
            thr_group = strtok(buf, ":"); prot_group = strtok(NULL, ":");
            char *l = strtok(NULL, ":");
            lag_ms = l ? atoi(l) : 0;
        } else if (!strcmp(a, "--duration-s") && v) duration_s = atof(argv[++i]);
        else if (!strcmp(a, "--seed") && v) seed0 = strtoul(argv[++i], NULL, 10);
        else { fprintf(stderr, "unknown argument %s\n", a); return 2; }
    }
    parse_cpus(cpus);
    signal(SIGINT, on_signal); signal(SIGTERM, on_signal);
    struct sb *s = calloc(n, sizeof *s);
    int n_prone = (int)lround(prone * n);
    for (int i = 0; i < n; i++) { s[i].id = i; s[i].prone = i % n == 0 ? 0 : (i * 7919) % n < n_prone; }
    for (int i = 0; i < n; i++) pthread_create(&s[i].t, NULL, run, &s[i]);
    for (int i = 0; i < n; i++) pthread_join(s[i].t, NULL);
    uint64_t lo = 0, mr = 0, hb = 0, c[3] = {0}, mv = 0;
    double bs[3] = {0};
    for (int i = 0; i < n; i++) {
        lo += s[i].light_ops; mr += s[i].mid_reads; hb += s[i].heavy_bytes; mv += s[i].moves;
        for (int k = 0; k < 3; k++) { c[k] += s[i].calls[k]; bs[k] += s[i].busy_s[k]; }
    }
    printf("{\"n\": %d, \"light_ops\": %lu, \"mid_reads\": %lu, \"heavy_bytes\": %lu, \"calls\": [%lu, %lu, %lu], "
           "\"busy_s\": [%.1f, %.1f, %.1f], \"moves\": %lu}\n", n, lo, mr, hb, c[0], c[1], c[2], bs[0], bs[1], bs[2], mv);
    return 0;
}

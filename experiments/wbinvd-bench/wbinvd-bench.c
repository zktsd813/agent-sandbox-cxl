#define _GNU_SOURCE
#include <cpuid.h>
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <inttypes.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include "wbinvd_bench.h"

#define MIB (1024UL * 1024)
#define OBS_BYTES (64 * MIB)

static void fail(const char *what)
{
    perror(what);
    exit(1);
}

static void invalid(const char *what)
{
    fprintf(stderr, "%s\n", what);
    exit(2);
}

static uint64_t now_ns(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC_RAW, &ts))
        fail("clock_gettime");
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static unsigned number(const char *s, unsigned max)
{
    char *end;
    errno = 0;
    unsigned long n = strtoul(s, &end, 10);
    if (errno || !*s || *s < '0' || *s > '9' || *end || n > max)
        invalid("invalid unsigned integer");
    return n;
}

static void parse_mask(const char *s, uint64_t mask[2])
{
    char *copy = strdup(s), *part, *save;
    if (!copy)
        fail("strdup");
    if (!*s || *s == ',' || s[strlen(s) - 1] == ',' || strstr(s, ",,"))
        invalid("empty CPU mask item");
    mask[0] = mask[1] = 0;
    for (part = strtok_r(copy, ",", &save); part; part = strtok_r(NULL, ",", &save)) {
        char *dash = strchr(part, '-');
        unsigned first, last;
        if (dash)
            *dash++ = 0;
        first = number(part, 127);
        last = dash ? number(dash, 127) : first;
        if (first > last)
            invalid("reversed CPU range");
        for (unsigned cpu = first; cpu <= last; cpu++)
            mask[cpu / 64] |= UINT64_C(1) << (cpu % 64);
    }
    free(copy);
}

static bool in_mask(const uint64_t mask[2], unsigned cpu)
{
    return mask[cpu / 64] & (UINT64_C(1) << (cpu % 64));
}

static void read_mask(const char *path, uint64_t mask[2])
{
    char buf[4096];
    FILE *f = fopen(path, "r");
    if (!f)
        fail(path);
    if (!fgets(buf, sizeof(buf), f))
        invalid("cannot read CPU topology");
    fclose(f);
    buf[strcspn(buf, "\n")] = 0;
    parse_mask(buf, mask);
}

static void check_cpu(unsigned cpu, const uint64_t node0[2], const uint64_t online[2])
{
    if (!in_mask(node0, cpu) || !in_mask(online, cpu))
        invalid("all selected CPUs must be online and on NUMA node 0");
}

static void pin(unsigned cpu)
{
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu, &set);
    if (sched_setaffinity(0, sizeof(set), &set))
        fail("sched_setaffinity");
}

static void json_string(const char *s)
{
    putchar('"');
    for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
        if (*p == '"' || *p == '\\')
            printf("\\%c", *p);
        else if (*p < 32)
            printf("\\u%04x", *p);
        else
            putchar(*p);
    }
    putchar('"');
}

struct observer {
    unsigned cpu;
    volatile unsigned char *mem;
    atomic_bool ready, stop;
    atomic_uint sequence;
    atomic_uint passes;
    double baseline_ns;
};

static void *observe(void *arg)
{
    struct observer *obs = arg;
    uint64_t sum = 0, checksum = 0;
    unsigned pass = 0;
    pin(obs->cpu);
    while (!atomic_load(&obs->stop)) {
        unsigned seq_start = atomic_load(&obs->sequence);
        uint64_t start = now_ns();
        for (size_t i = 0; i < OBS_BYTES; i += 64)
            checksum += obs->mem[i];
        uint64_t end = now_ns();
        unsigned seq_end = atomic_load(&obs->sequence);
        bool baseline = pass >= 3 && pass < 11;
        if (baseline)
            sum += end - start;
        if (pass == 10)
            obs->baseline_ns = (double)sum / 8;
        flockfile(stdout);
        printf("{\"type\":\"observer_pass\",\"cpu\":%u,\"pass\":%u,"
               "\"working_set_mib\":64,\"start_ns\":%" PRIu64 ",\"end_ns\":%" PRIu64
               ",\"pass_ns\":%" PRIu64 ",\"warmup\":%s,\"baseline\":%s,"
               "\"flush_overlap\":%s,\"baseline_ratio\":",
               obs->cpu, pass, start, end, end - start,
               pass < 3 ? "true" : "false", baseline ? "true" : "false",
               (seq_start & 1) || seq_start != seq_end ? "true" : "false");
        if (pass >= 11)
            printf("%.6f", (end - start) / obs->baseline_ns);
        else
            printf("null");
        printf("}\n");
        funlockfile(stdout);
        atomic_store(&obs->passes, ++pass);
        if (pass == 11)
            atomic_store(&obs->ready, true);
    }
    printf("{\"type\":\"observer_summary\",\"cpu\":%u,\"baseline_mean_ns\":%.1f,"
           "\"passes\":%u,\"checksum\":%" PRIu64 "}\n",
           obs->cpu, obs->baseline_ns, pass, checksum);
    return NULL;
}

static void pause_ms(void)
{
    struct timespec ts = {.tv_nsec = 1000000};
    nanosleep(&ts, NULL);
}

static void usage(void)
{
    puts("Usage: wbinvd-bench --target anon|/dev/daxN.N [options]\n"
         "  --size-mib 0|16|64|256|1024  (default 64)\n"
         "  --writer CPU               (default 0; NUMA0 only)\n"
         "  --mask LIST                (default writer; e.g. 0-3,20)\n"
         "  --mode concurrent|serial|clwb (default concurrent)\n"
         "  --repeats N                (default 5; dirty before each)\n"
         "  --kernel-repeats N         (default 1; no redirty inside ioctl)\n"
         "  --observer-cpu CPU         (optional continuous 64 MiB reader)\n"
         "  --device PATH              (default /dev/wbinvd_bench)\n"
         "WBINVD_BENCH_FAKE_IOCTL=1 skips ioctl/device open; explicitly fake JSON.");
}

int main(int argc, char **argv)
{
    const char *target = NULL, *mask_text = NULL, *mode = "concurrent";
    const char *device = "/dev/wbinvd_bench";
    unsigned mib = 64, writer = 0, repeats = 5, kernel_repeats = 1;
    int observer_cpu = -1, opt, fd = -1;
    uint64_t mask[2], node0[2], online[2];
    struct observer obs = {0};
    pthread_t thread;
    enum { TARGET = 256, SIZE, WRITER, MASK, MODE, REPEATS, KREPEATS, OBSERVER, DEVICE };
    static const struct option options[] = {
        {"target", required_argument, NULL, TARGET},
        {"size-mib", required_argument, NULL, SIZE},
        {"writer", required_argument, NULL, WRITER},
        {"mask", required_argument, NULL, MASK},
        {"mode", required_argument, NULL, MODE},
        {"repeats", required_argument, NULL, REPEATS},
        {"kernel-repeats", required_argument, NULL, KREPEATS},
        {"observer-cpu", required_argument, NULL, OBSERVER},
        {"device", required_argument, NULL, DEVICE},
        {"help", no_argument, NULL, 'h'}, {NULL, 0, NULL, 0}
    };
    while ((opt = getopt_long(argc, argv, "h", options, NULL)) != -1) {
        switch (opt) {
        case TARGET: target = optarg; break;
        case SIZE: mib = number(optarg, 1024); break;
        case WRITER: writer = number(optarg, 127); break;
        case MASK: mask_text = optarg; break;
        case MODE: mode = optarg; break;
        case REPEATS: repeats = number(optarg, 10000); break;
        case KREPEATS: kernel_repeats = number(optarg, WBINVD_BENCH_MAX_REPEATS); break;
        case OBSERVER: observer_cpu = number(optarg, 127); break;
        case DEVICE: device = optarg; break;
        case 'h': usage(); return 0;
        default: return 2;
        }
    }
    bool clwb = !strcmp(mode, "clwb");
    if (!target || optind != argc || !repeats || !kernel_repeats ||
        (mib != 0 && mib != 16 && mib != 64 && mib != 256 && mib != 1024) ||
        (!clwb && strcmp(mode, "concurrent") && strcmp(mode, "serial")))
        invalid("invalid arguments; use --help");
    if (clwb && kernel_repeats != 1)
        invalid("--kernel-repeats applies only to wbinvd");
    const char *fake_env = getenv("WBINVD_BENCH_FAKE_IOCTL");
    bool fake = fake_env && !strcmp(fake_env, "1");
    if (fake_env && strcmp(fake_env, "0") && strcmp(fake_env, "1"))
        invalid("WBINVD_BENCH_FAKE_IOCTL must be 0 or 1");
    if (clwb) {
        unsigned a, b, c, d;
        if (!__get_cpuid_count(7, 0, &a, &b, &c, &d) || !(b & (1U << 24)))
            invalid("CPU does not advertise CLWB");
    }
    read_mask("/sys/devices/system/node/node0/cpulist", node0);
    read_mask("/sys/devices/system/cpu/online", online);
    mask[0] = mask[1] = 0;
    if (mask_text)
        parse_mask(mask_text, mask);
    else
        mask[writer / 64] = UINT64_C(1) << (writer % 64);
    check_cpu(writer, node0, online);
    for (unsigned cpu = 0; cpu < 128; cpu++)
        if (in_mask(mask, cpu))
            check_cpu(cpu, node0, online);
    if (observer_cpu >= 0) {
        char path[160];
        uint64_t siblings[2];
        check_cpu(observer_cpu, node0, online);
        snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%u/topology/thread_siblings_list", writer);
        read_mask(path, siblings);
        if (in_mask(siblings, observer_cpu))
            invalid("observer must be on a different physical core from writer");
    }
    pin(writer);
    if (!clwb && !fake) {
        fd = open(device, O_RDWR | O_CLOEXEC);
        if (fd < 0)
            fail(device);
    }
    size_t bytes = (size_t)mib * MIB;
    unsigned char *mem = NULL;
    if (bytes) {
        bool anon = !strcmp(target, "anon");
        int backing = -1;
        if (!anon) {
            struct stat st;
            if (stat(target, &st))
                fail(target);
            if (!S_ISCHR(st.st_mode))
                invalid("target must be anon or a devdax character device");
            backing = open(target, O_RDWR | O_CLOEXEC);
            if (backing < 0)
                fail(target);
        }
        mem = mmap(NULL, bytes, PROT_READ | PROT_WRITE,
                   MAP_POPULATE | (anon ? MAP_PRIVATE | MAP_ANONYMOUS : MAP_SHARED), backing, 0);
        if (mem == MAP_FAILED)
            fail("mmap target");
        if (backing >= 0)
            close(backing);
    }
    flockfile(stdout);
    printf("{\"type\":\"config\",\"schema\":1,\"target\":");
    json_string(target);
    printf(",\"mode\":\"%s\",\"size_mib\":%u,\"writer_cpu\":%u,\"mask\":[", mode, mib, writer);
    bool comma = false;
    for (unsigned cpu = 0; cpu < 128; cpu++) {
        if (in_mask(mask, cpu)) {
            printf("%s%u", comma ? "," : "", cpu);
            comma = true;
        }
    }
    printf("],\"repeats\":%u,\"kernel_repeats\":%u,\"observer_cpu\":%d,"
           "\"fake_ioctl\":%s,\"clock\":\"CLOCK_MONOTONIC_RAW\",\"pid\":%ld}\n",
           repeats, kernel_repeats, observer_cpu, fake && !clwb ? "true" : "false", (long)getpid());
    funlockfile(stdout);
    if (observer_cpu >= 0) {
        obs.cpu = observer_cpu;
        obs.mem = mmap(NULL, OBS_BYTES, PROT_READ | PROT_WRITE,
                       MAP_PRIVATE | MAP_ANONYMOUS | MAP_POPULATE, -1, 0);
        if (obs.mem == MAP_FAILED)
            fail("mmap observer");
        memset((void *)obs.mem, 1, OBS_BYTES);
        int err = pthread_create(&thread, NULL, observe, &obs);
        if (err) {
            errno = err;
            fail("pthread_create");
        }
        while (!atomic_load(&obs.ready))
            pause_ms();
    }
    for (unsigned rep = 0; rep < repeats; rep++) {
        uint64_t dirty_start = now_ns();
        for (size_t i = 0; i < bytes; i += 64)
            ((volatile unsigned char *)mem)[i] = (unsigned char)(rep + 1);
        /* Drain the writer's stores before timing either flush method. */
        __asm__ volatile("sfence" ::: "memory");
        uint64_t dirty_end = now_ns();
        struct wbinvd_bench_request req = {
            .mask = {mask[0], mask[1]},
            .mode = !strcmp(mode, "serial") ? WBINVD_BENCH_SERIAL : WBINVD_BENCH_CONCURRENT,
            .repeats = kernel_repeats,
        };
        atomic_fetch_add(&obs.sequence, 1);
        uint64_t start = now_ns();
        if (clwb) {
            for (size_t i = 0; i < bytes; i += 64)
                __asm__ volatile("clwb (%0)" :: "r"(mem + i) : "memory");
            __asm__ volatile("sfence" ::: "memory");
        } else if (!fake && ioctl(fd, WBINVD_BENCH_RUN, &req)) {
            fail("WBINVD_BENCH_RUN");
        }
        uint64_t end = now_ns();
        atomic_fetch_add(&obs.sequence, 1);
        flockfile(stdout);
        printf("{\"type\":\"sample\",\"fake_ioctl\":%s,\"iteration\":%u,\"dirty_start_ns\":%" PRIu64
               ",\"dirty_end_ns\":%" PRIu64 ",\"dirty_ns\":%" PRIu64
               ",\"flush_start_ns\":%" PRIu64 ",\"flush_end_ns\":%" PRIu64
               ",\"flush_ns\":%" PRIu64 ",\"kernel_total_ns\":",
               fake && !clwb ? "true" : "false", rep,
               dirty_start, dirty_end, dirty_end - dirty_start, start, end, end - start);
        if (!clwb && !fake)
            printf("%llu", (unsigned long long)req.total_ns);
        else
            printf("null");
        printf(",\"cpu_ns\":{");
        comma = false;
        for (unsigned cpu = 0; cpu < 128; cpu++) {
            if (!clwb && in_mask(mask, cpu)) {
                printf("%s\"%u\":", comma ? "," : "", cpu);
                if (fake)
                    printf("null");
                else
                    printf("%llu", (unsigned long long)req.cpu_ns[cpu]);
                comma = true;
            }
        }
        printf("}}\n");
        funlockfile(stdout);
    }
    if (observer_cpu >= 0) {
        unsigned last = atomic_load(&obs.passes);
        while (atomic_load(&obs.passes) - last < 5)
            pause_ms();
        atomic_store(&obs.stop, true);
        pthread_join(thread, NULL);
        munmap((void *)obs.mem, OBS_BYTES);
    }
    if (bytes)
        munmap(mem, bytes);
    if (fd >= 0)
        close(fd);
    if (fclose(stdout))
        fail("stdout");
    return 0;
}

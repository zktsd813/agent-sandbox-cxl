#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <limits.h>
#include <poll.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/resource.h>
#include <sys/klog.h>
#include <time.h>
#include <unistd.h>

#include <linux/vm_sockets.h>

/* Firecracker routes guest connections to <vsock UDS>_<port>. */
#define MEMLOG_PORT 6000
#define NODE_COUNT 2
#define BALLOON_NODE_FIELDS 5

struct counter {
    const char *name;
    unsigned long long value;
    bool present;
};

struct boot_memory {
    unsigned long long present[NODE_COUNT], managed[NODE_COUNT];
    long long reserved_kib;
};

static long long ns(struct timespec stamp)
{
    return (long long)stamp.tv_sec * 1000000000 + stamp.tv_nsec;
}

static long long monotonic_ns(void)
{
    struct timespec stamp;
    clock_gettime(CLOCK_MONOTONIC, &stamp);
    return ns(stamp);
}

static int measure_write(const char *path, const char *value)
{
    int fd = open(path, O_WRONLY | O_CLOEXEC);
    if (fd < 0) {
        perror(path);
        return 1;
    }
    size_t len = strlen(value);
    struct rusage before, after;
    getrusage(RUSAGE_THREAD, &before);
    long long start = monotonic_ns();
    ssize_t written = write(fd, value, len);
    if (written != (ssize_t)len) {
        perror(path);
        return 1;
    }
    long long wall = monotonic_ns() - start;
    getrusage(RUSAGE_THREAD, &after);
    long long system_ns = (after.ru_stime.tv_sec - before.ru_stime.tv_sec) * 1000000000LL +
                          (after.ru_stime.tv_usec - before.ru_stime.tv_usec) * 1000LL;
    close(fd);
    printf("demote_wall_ns=%lld guest_system_cpu_ns=%lld\n", wall, system_ns);
    return 0;
}

static void collect(FILE *file, struct counter *counters, size_t count, bool node)
{
    char line[256];
    while (fgets(line, sizeof(line), file)) {
        char *key = line;
        if (node) {
            key = strchr(line + 5, ' ');
            if (!key)
                continue;
            key++;
        }
        char *value = strpbrk(key, ": ");
        if (!value)
            continue;
        *value++ = '\0';
        for (size_t i = 0; i < count; i++) {
            if (!strcmp(key, counters[i].name)) {
                counters[i].value = strtoull(value, NULL, 10);
                counters[i].present = true;
                break;
            }
        }
    }
}

static void fields(FILE *out, const struct counter *counters, size_t count)
{
    const char *sep = "";
    for (size_t i = 0; i < count; i++) {
        if (counters[i].present) {
            fprintf(out, "%s\"%s\":%llu", sep, counters[i].name, counters[i].value);
            sep = ",";
        }
    }
}

static void balloon(FILE *out, unsigned int nodes)
{
    FILE *file = fopen("/sys/kernel/mm/pv_balloon/stats", "r");
    if (!file)
        return;
    unsigned long long values[64];
    size_t count = 0;
    while (count < sizeof(values) / sizeof(*values) && fscanf(file, "%llu", &values[count]) == 1)
        count++;
    fclose(file);

    /* The ABI appends five counters per node after the global counters. */
    size_t tail = nodes * BALLOON_NODE_FIELDS;
    if (count <= tail || count == sizeof(values) / sizeof(*values))
        return;
    for (unsigned int node = 0; node < nodes; node++) {
        size_t pos = count - tail + node * BALLOON_NODE_FIELDS;
        fprintf(out, "%s\"%u\":{\"held\":%llu,\"returned\":%llu}",
                node ? "," : "", node, values[pos], values[pos + 1]);
    }
}

static void tiers(FILE *out)
{
    glob_t paths = {0};
    if (!glob("/sys/devices/virtual/memory_tiering/memory_tier*/nodelist", 0, NULL, &paths)) {
        const char *sep = "";
        for (size_t i = 0; i < paths.gl_pathc; i++) {
            const char *path = paths.gl_pathv[i];
            const char *end = strrchr(path, '/');
            const char *name = end;
            while (name > path && name[-1] != '/')
                name--;
            FILE *file = fopen(path, "r");
            if (!file)
                continue;
            char list[64];
            if (fgets(list, sizeof(list), file)) {
                list[strcspn(list, "\n")] = '\0';
                fprintf(out, "%s\"%.*s\":\"%s\"", sep,
                        (int)(end - name), name, list);
                sep = ",";
            }
            fclose(file);
        }
    }
    globfree(&paths);
}

static void collect_zones(FILE *file, struct boot_memory *boot)
{
    char line[256];
    unsigned int node = NODE_COUNT;
    while (fgets(line, sizeof(line), file)) {
        if (sscanf(line, "Node %u, zone", &node) == 1 || node >= NODE_COUNT)
            continue;
        unsigned long long pages;
        if (sscanf(line, " present %llu", &pages) == 1)
            boot->present[node] += pages;
        else if (sscanf(line, " managed %llu", &pages) == 1)
            boot->managed[node] += pages;
    }
}

static long long kernel_reserved_kib(void)
{
    int size = klogctl(10, NULL, 0); /* SYSLOG_ACTION_SIZE_BUFFER */
    if (size <= 0)
        return -1;
    char *log = malloc((size_t)size + 1);
    if (!log)
        return -1;
    long long value = -1;
    int len = klogctl(3, log, size); /* SYSLOG_ACTION_READ_ALL */
    if (len > 0) {
        log[len] = '\0';
        char *memory = strstr(log, "Memory: ");
        char *end = memory ? strchr(memory, '\n') : NULL;
        if (end) {
            *end = '\0';
            char *reserved = strstr(memory, "K reserved");
            if (reserved) {
                char *digits = reserved;
                while (digits > memory && digits[-1] >= '0' && digits[-1] <= '9')
                    digits--;
                if (digits < reserved)
                    value = strtoll(digits, NULL, 10);
            }
        }
    }
    free(log);
    return value;
}

static void boot_fields(FILE *out, const struct boot_memory *boot)
{
    fprintf(out, ",\"boot_memory\":{\"page_bytes\":%ld", sysconf(_SC_PAGESIZE));
    if (boot->reserved_kib >= 0)
        fprintf(out, ",\"kernel_reserved_kib\":%lld", boot->reserved_kib);
    fputs(",\"zones_pages\":{", out);
    const char *sep = "";
    for (unsigned int node = 0; node < NODE_COUNT; node++) {
        if (!boot->present[node])
            continue;
        fprintf(out, "%s\"%u\":{\"present\":%llu,\"managed\":%llu}", sep, node,
                boot->present[node], boot->managed[node]);
        sep = ",";
    }
    fputs("}}", out);
}

static void sample(FILE *out, struct timespec stamp, const struct boot_memory *boot)
{
    struct timespec start, end;
    clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &start);
    fprintf(out, "{\"guest_monotonic_ns\":%lld,\"nodes_kib\":{", ns(stamp));
    unsigned int nodes = 0;
    for (unsigned int node = 0; node < NODE_COUNT; node++) {
        char path[80];
        snprintf(path, sizeof(path), "/sys/devices/system/node/node%u/meminfo", node);
        FILE *file = fopen(path, "r");
        if (!file)
            continue;
        struct counter mem[] = {
            {.name = "MemUsed"}, {.name = "FilePages"}, {.name = "AnonPages"},
            {.name = "Active(file)"}, {.name = "Inactive(file)"},
        };
        collect(file, mem, sizeof(mem) / sizeof(*mem), true);
        fclose(file);
        fprintf(out, "%s\"%u\":{", nodes ? "," : "", node);
        fields(out, mem, sizeof(mem) / sizeof(*mem));
        fputc('}', out);
        nodes = node + 1;
    }

    struct counter vmstat[] = {
        {.name = "pgdemote_kswapd"}, {.name = "pgdemote_direct"}, {.name = "pgsteal_kswapd"},
        {.name = "pgsteal_direct"}, {.name = "pgsteal_file"}, {.name = "pgscan_file"},
        {.name = "workingset_refault_file"}, {.name = "pgpromote_success"},
        {.name = "numa_hint_faults"}, {.name = "numa_pages_migrated"}, {.name = "pgmigrate_success"},
        {.name = "pgpromote_candidate"}, {.name = "numa_miss"}, {.name = "numa_foreign"},
        {.name = "allocstall_normal"}, {.name = "allocstall_movable"},
    };
    FILE *file = fopen("/proc/vmstat", "r");
    if (file) {
        collect(file, vmstat, sizeof(vmstat) / sizeof(*vmstat), false);
        fclose(file);
    }
    fputs("},\"vmstat\":{", out);
    fields(out, vmstat, sizeof(vmstat) / sizeof(*vmstat));
    fputs("},\"pv_balloon_pages\":{", out);
    balloon(out, nodes);
    fputs("},\"memory_tiers\":{", out);
    tiers(out);
    fputc('}', out);
    if (boot)
        boot_fields(out, boot);
    clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &end);
    fprintf(out, ",\"sample_cpu_us\":%lld}\n", (ns(end) - ns(start)) / 1000);
}

static bool send_sample(const char *data, size_t len)
{
    int fd = socket(AF_VSOCK, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return false;
    struct sockaddr_vm addr = {
        .svm_family = AF_VSOCK,
        .svm_cid = VMADDR_CID_HOST,
        .svm_port = MEMLOG_PORT,
    };
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr))) {
        struct pollfd wait = {.fd = fd, .events = POLLOUT};
        int error;
        socklen_t size = sizeof(error);
        if (errno != EINPROGRESS || poll(&wait, 1, 200) != 1 ||
            getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &size) || error)
            goto done;
    }
    while (len) {
        ssize_t sent = send(fd, data, len, MSG_NOSIGNAL);
        if (sent <= 0)
            break;
        data += sent;
        len -= sent;
    }
done:
    close(fd);
    return len == 0;
}

int main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "--clock")) {
        printf("%lld\n", monotonic_ns());
        return 0;
    }
    if (argc == 4 && !strcmp(argv[1], "--measure-write"))
        return measure_write(argv[2], argv[3]);
    if (argc != 2)
        return 2;
    char *end;
    unsigned long period = strtoul(argv[1], &end, 10);
    if (*end || !period || period > INT_MAX)
        return 2;

    struct boot_memory boot = {.reserved_kib = kernel_reserved_kib()};
    FILE *zones = fopen("/proc/zoneinfo", "r");
    if (zones) {
        collect_zones(zones, &boot);
        fclose(zones);
    }
    bool boot_pending = true;
    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    for (;;) {
        struct timespec now;
        clock_gettime(CLOCK_MONOTONIC, &now);
        char data[4096];
        FILE *out = fmemopen(data, sizeof(data), "w");
        if (out) {
            sample(out, now, boot_pending ? &boot : NULL);
            if (!fclose(out) && send_sample(data, strlen(data)))
                boot_pending = false;
        }
        clock_gettime(CLOCK_MONOTONIC, &now);
        next.tv_sec += period;
        if (ns(next) <= ns(now)) {
            next = now;
            next.tv_sec += period;
        }
        while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL) == EINTR)
            ;
    }
}

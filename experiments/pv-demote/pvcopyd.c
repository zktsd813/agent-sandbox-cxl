#define _GNU_SOURCE
#include "pvcp.h"
#include <cpuid.h>
#include <endian.h>
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <immintrin.h>
#include <inttypes.h>
#include <linux/idxd.h>
#include <linux/vm_sockets.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define MAX_VMS 32
#define MAX_MAPS 128
#define MAX_LISTEN 32
#define MAX_CLIENTS 64
#define CHUNK (2u * 1024 * 1024)
struct mapping {
    uint64_t gpa, len, offset;
    dev_t dev;
    ino_t inode;
    void *ptr;
};
struct vm { uint32_t cid; unsigned nmap; struct mapping maps[MAX_MAPS]; };
struct listener { int fd, vm; const char *address; };
struct client {
    int fd, vm;
    size_t used, wanted;
    struct pvcp_resp reply;
    size_t sent;
    bool close_after_reply;
    _Alignas(8) unsigned char data[sizeof(struct pvcp_req_hdr) + PVCP_MAX * sizeof(struct pvcp_entry)];
};
_Static_assert(offsetof(struct client, data) % 8 == 0, "wire buffer alignment");
/* Same descriptor/completion ABI and dedicated-WQ submission as 31e dsa-bench. */
struct completion {
    struct dsa_completion_record r;
    char pad[32];
} __attribute__((aligned(64)));
struct queue {
    int fd;
    void *portal;
    struct dsa_hw_desc top __attribute__((aligned(64)));
    struct completion done;
    struct dsa_hw_desc leaf[PVCP_MAX] __attribute__((aligned(64)));
    struct completion completed[PVCP_MAX];
};
_Static_assert(sizeof(struct dsa_hw_desc) == 64, "DSA descriptor ABI");
_Static_assert(sizeof(struct dsa_completion_record) == 32, "DSA completion ABI");
_Static_assert(offsetof(struct dsa_hw_desc, dst_addr) == 24, "DSA destination ABI");
static struct queue q = {.fd = -1};
static struct vm vms[MAX_VMS];
static struct listener listeners[MAX_LISTEN];
static struct client clients[MAX_CLIENTS];
static unsigned nvms, nlisten;
static bool dsa, spin, dsa_broken;
static const char *wq;
static uint64_t bandwidth = 3972844748ULL, timeout_ns = 30000000000ULL;
static FILE *logfile;
static volatile sig_atomic_t stopping;
static struct {
    uint64_t requests, rejected, errors, bytes, entries, fallback, wall, cpu, wait;
} totals;

static void die(const char *fmt, ...) __attribute__((noreturn, format(printf, 1, 2)));
static void die(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    fputs("pvcopyd: ", stderr); vfprintf(stderr, fmt, ap); fputc('\n', stderr);
    va_end(ap);
    exit(1);
}
static uint64_t now(clockid_t clock)
{
    struct timespec t;
    if (clock_gettime(clock, &t)) die("clock_gettime: %s", strerror(errno));
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}
static uint64_t number(const char *s)
{
    char *end;
    errno = 0;
    uint64_t n = strtoull(s, &end, 0);
    if (!*s || *s == '-' || *end || errno) die("invalid integer: %s", s);
    return n;
}
static bool overlaps(uint64_t a, uint64_t alen, uint64_t b, uint64_t blen)
{
    return a < b + blen && b < a + alen;
}
static bool valid_header(const struct pvcp_req_hdr *h)
{
    return le32toh(h->magic) == PVCP_MAGIC && le16toh(h->version) == PVCP_VERSION &&
           le16toh(h->op) == 1 && !le64toh(h->flags) &&
           le32toh(h->n) >= 1 && le32toh(h->n) <= PVCP_MAX;
}
static void *translate(struct vm *vm, uint64_t gpa, uint64_t len)
{
    if (!len || gpa > UINT64_MAX - len) return NULL;
    for (unsigned i = 0; i < vm->nmap; i++) {
        struct mapping *m = &vm->maps[i];
        if (gpa >= m->gpa && gpa - m->gpa < m->len && len <= m->len - (gpa - m->gpa))
            return (char *)m->ptr + gpa - m->gpa;
    }
    return NULL;
}
static bool validate(struct vm *vm, const struct pvcp_entry *entries, unsigned n,
                     void **src, void **dst, uint64_t *bytes)
{
    *bytes = 0;
    for (unsigned i = 0; i < n; i++) {
        uint64_t s = le64toh(entries[i].src_gpa), d = le64toh(entries[i].dst_gpa);
        uint64_t len = le64toh(entries[i].len);
        if (!len || len > CHUNK || ((s | d | len) & (PVCP_PAGE - 1)) ||
            !(src[i] = translate(vm, s, len)) || !(dst[i] = translate(vm, d, len)))
            return false;
        *bytes += len;
    }
    /* Reject cross-entry source/destination overlap too: partial DSA work must
     * never destroy any source before the full CPU fallback. */
    for (unsigned i = 0; i < n; i++) {
        for (unsigned j = 0; j < n; j++) {
            if (overlaps(le64toh(entries[i].src_gpa), le64toh(entries[i].len),
                         le64toh(entries[j].dst_gpa), le64toh(entries[j].len))) return false;
            if (i != j && overlaps(le64toh(entries[i].dst_gpa), le64toh(entries[i].len),
                                  le64toh(entries[j].dst_gpa), le64toh(entries[j].len))) return false;
        }
    }
    return true;
}
static void nt_copy(const void *src, void *dst, size_t len)
{
    for (size_t i = 0; i < len; i += 16) {
        __m128i value = _mm_load_si128((const __m128i *)((const char *)src + i));
        _mm_stream_si128((__m128i *)((char *)dst + i), value);
    }
    _mm_sfence();
}
static void verify_proc_shared(const char *path, const struct mapping *m)
{
    unsigned pid, fd;
    int end = 0;
    if (sscanf(path, "/proc/%u/fd/%u%n", &pid, &fd, &end) != 2 || path[end]) return;
    (void)fd;
    char maps_path[80], *line = NULL;
    size_t size = 0;
    snprintf(maps_path, sizeof(maps_path), "/proc/%u/maps", pid);
    FILE *f = fopen(maps_path, "r");
    if (!f) die("read %s: %s", maps_path, strerror(errno));
    bool shared = false;
    while (getline(&line, &size, f) >= 0) {
        unsigned long long start, stop, offset, inode;
        unsigned major, minor;
        char perms[5];
        if (sscanf(line, "%llx-%llx %4s %llx %x:%x %llu",
                   &start, &stop, perms, &offset, &major, &minor, &inode) == 7 &&
            makedev(major, minor) == m->dev && inode == m->inode &&
            offset <= m->offset && m->offset - offset <= stop - start &&
            m->len <= stop - start - (m->offset - offset)) {
            if (strcmp(perms, "rw-s")) die("QEMU backing is not shared writable: set share=on");
            shared = true;
        }
    }
    free(line); fclose(f);
    if (!shared) die("proc fd map has no matching shared VMA; generate maps with pvmap.py");
}
static void map_range(struct vm *vm, const char *arg)
{
    char *s = strdup(arg), *g, *len, *path, *offset;
    if (!s) die("strdup");
    g = s; len = strchr(g, ':');
    if (!len) die("map must be GPA:LEN:PATH:OFFSET");
    *len++ = 0; path = strchr(len, ':');
    if (!path) die("map must be GPA:LEN:PATH:OFFSET");
    *path++ = 0; offset = strrchr(path, ':');
    if (!offset) die("map must be GPA:LEN:PATH:OFFSET");
    *offset++ = 0;
    struct mapping m = {.gpa = number(g), .len = number(len), .offset = number(offset)};
    if (!m.len || ((m.gpa | m.len | m.offset) & (PVCP_PAGE - 1)) ||
        m.gpa > UINT64_MAX - m.len || m.len > SIZE_MAX ||
        m.offset > INT64_MAX || m.len > INT64_MAX - m.offset) die("invalid map range");
    if (vm->nmap == MAX_MAPS) die("too many maps");
    int fd = open(path, O_RDWR | O_CLOEXEC);
    if (fd < 0) die("open map %s: %s", path, strerror(errno));
    struct stat st;
    if (fstat(fd, &st)) die("fstat map: %s", strerror(errno));
    if (S_ISREG(st.st_mode) && (uint64_t)st.st_size < m.offset + m.len) die("map exceeds file");
    m.dev = st.st_dev; m.inode = st.st_ino;
    verify_proc_shared(path, &m);
    for (unsigned i = 0; i < vm->nmap; i++) {
        struct mapping *other = &vm->maps[i];
        if (overlaps(m.gpa, m.len, other->gpa, other->len) ||
            (m.dev == other->dev && m.inode == other->inode &&
             overlaps(m.offset, m.len, other->offset, other->len))) die("overlapping/aliased maps");
    }
    m.ptr = mmap(NULL, m.len, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_POPULATE, fd, m.offset);
    close(fd);
    if (m.ptr == MAP_FAILED) die("mmap %s: %s", path, strerror(errno));
    vm->maps[vm->nmap++] = m;
    free(s);
}
static bool attr(const char *base, const char *name, const char *expected)
{
    char path[256], value[128] = {0};
    snprintf(path, sizeof(path), "%s/%s", base, name);
    FILE *f = fopen(path, "r");
    if (!f) return false;
    bool ok = fgets(value, sizeof(value), f) != NULL;
    fclose(f);
    value[strcspn(value, "\n")] = 0;
    return ok && !strcmp(value, expected);
}
static uint64_t attr_number(const char *base, const char *name)
{
    char path[256], value[128] = {0};
    snprintf(path, sizeof(path), "%s/%s", base, name);
    FILE *f = fopen(path, "r");
    if (!f) return 0;
    bool ok = fgets(value, sizeof(value), f) != NULL;
    fclose(f);
    return ok ? strtoull(value, NULL, 0) : 0;
}
static void close_queue(void)
{
    /* idxd release drains a dedicated user WQ. Keep descriptors, completion
     * records and guest mappings alive until close returns, then CPU fallback. */
    if (q.fd >= 0) { close(q.fd); q.fd = -1; }
    if (q.portal && q.portal != MAP_FAILED) munmap(q.portal, 4096);
    q.portal = NULL;
}
static bool open_queue(void)
{
    unsigned a, b, c, d;
    char base[256];
    if (!__get_cpuid_count(7, 0, &a, &b, &c, &d) || !(c & (1u << 28))) return false;
    snprintf(base, sizeof(base), "/sys/bus/dsa/devices/%s", wq + 9);
    const char *device = "/sys/bus/dsa/devices/dsa0";
    if (!attr(device, "numa_node", "0") || !attr(device, "state", "enabled") ||
        !attr(device, "pasid_enabled", "1") || !attr(base, "mode", "dedicated") ||
        !attr(base, "type", "user") || !attr(base, "state", "enabled") ||
        !attr(base, "group_id", "0") || !attr(base, "clients", "0") ||
        attr_number(base, "max_batch_size") < PVCP_MAX ||
        attr_number(base, "max_transfer_size") < CHUNK) return false;
    q.fd = open(wq, O_RDWR | O_CLOEXEC);
    if (q.fd < 0) return false;
    q.portal = mmap(NULL, 4096, PROT_WRITE, MAP_SHARED, q.fd, 0);
    if (q.portal == MAP_FAILED) { close_queue(); return false; }
    return true;
}
static void descriptor(struct dsa_hw_desc *desc, struct completion *completion,
                       unsigned opcode, void *src, void *dst, uint32_t len)
{
    memset(desc, 0, sizeof(*desc)); memset(completion, 0, sizeof(*completion));
    desc->opcode = opcode;
    desc->flags = IDXD_OP_FLAG_CRAV | IDXD_OP_FLAG_RCR; /* CC=0, BOF=0 */
    desc->completion_addr = (uintptr_t)&completion->r;
    if (opcode == DSA_OPCODE_MEMMOVE) {
        desc->src_addr = (uintptr_t)src; desc->dst_addr = (uintptr_t)dst; desc->xfer_size = len;
    }
}
static unsigned completion_status(const struct completion *c)
{
    return DSA_COMP_STATUS(__atomic_load_n(&c->r.status, __ATOMIC_ACQUIRE));
}
/* -1 = failure/partial, 0 = pending, 1 = complete. Read payload only after status. */
static int batch_state(const struct queue *queue, unsigned count)
{
    unsigned state = completion_status(&queue->done);
    if (!state) return 0;
    if (state != DSA_COMP_SUCCESS || queue->done.r.descs_completed != count) return -1;
    bool pending = false;
    for (unsigned i = 0; i < count; i++) {
        state = completion_status(&queue->completed[i]);
        if (!state) { pending = true; continue; }
        /* Successful MEMMOVE bytes_completed is zero, NOT the copy length. */
        if (state != DSA_COMP_SUCCESS || queue->completed[i].r.bytes_completed != 0) return -1;
    }
    return pending ? 0 : 1;
}
static uint64_t initial_sleep(uint64_t bytes, uint64_t rate, uint64_t limit)
{
    uint64_t estimate = (uint64_t)((__uint128_t)bytes * 800000000 / rate);
    return estimate < limit ? estimate : limit;
}
static void sleep_ns(uint64_t ns)
{
    struct timespec t = {.tv_sec = ns / 1000000000, .tv_nsec = ns % 1000000000};
    while (nanosleep(&t, &t) && errno == EINTR) {}
}
static bool run_dsa(void **src, void **dst, const struct pvcp_entry *entries,
                    unsigned n, uint64_t bytes, uint64_t *wait_ns)
{
    if (dsa_broken) return false;
    if (q.fd < 0 && !open_queue()) {
        fprintf(stderr, "pvcopyd: WQ unavailable; CPU fallback until restart\n");
        dsa_broken = true;
        return false;
    }
    unsigned count = n < 2 ? 2 : n;
    for (unsigned i = 0; i < count; i++)
        descriptor(&q.leaf[i], &q.completed[i], i < n ? DSA_OPCODE_MEMMOVE : DSA_OPCODE_NOOP,
                   i < n ? src[i] : NULL, i < n ? dst[i] : NULL,
                   i < n ? le64toh(entries[i].len) : 0);
    descriptor(&q.top, &q.done, DSA_OPCODE_BATCH, NULL, NULL, 0);
    q.top.desc_list_addr = (uintptr_t)q.leaf; q.top.desc_count = count;
    uint64_t start = now(CLOCK_MONOTONIC), deadline = start + timeout_ns;
    _mm_sfence();
    __asm__ volatile("movdir64b (%0), %1" :: "r"(&q.top), "r"(q.portal) : "memory");
    if (!spin) sleep_ns(initial_sleep(bytes, bandwidth, timeout_ns));
    int state;
    while (!(state = batch_state(&q, count)) && now(CLOCK_MONOTONIC) < deadline) {
        if (spin) _mm_pause();
        else sleep_ns(50000);
    }
    *wait_ns = now(CLOCK_MONOTONIC) - start;
    if (state == 1) return true;
    fprintf(stderr, "pvcopyd: DSA %s, parent=0x%02x descs=%u; close/drain then CPU fallback\n",
            state ? "failure/partial" : "timeout", q.done.r.status, q.done.r.descs_completed);
    close_queue();
    *wait_ns = now(CLOCK_MONOTONIC) - start; /* include drain wall time */
    dsa_broken = true;
    return false;
}
static struct pvcp_resp process_request(struct vm *vm, const unsigned char *data)
{
    const struct pvcp_req_hdr *h = (const void *)data;
    const struct pvcp_entry *entries = (const void *)(data + sizeof(*h));
    struct pvcp_resp r = {.magic = htole32(PVCP_MAGIC), .version = htole16(PVCP_VERSION), .seq = h->seq};
    void *src[PVCP_MAX], *dst[PVCP_MAX];
    uint64_t start = now(CLOCK_MONOTONIC), cpu_start = now(CLOCK_THREAD_CPUTIME_ID);
    uint64_t bytes = 0, wait = 0;
    unsigned n = le32toh(h->n), status = 1, engine = 0, fallback = 0;
    if (valid_header(h) && validate(vm, entries, n, src, dst, &bytes)) {
        if (dsa && run_dsa(src, dst, entries, n, bytes, &wait)) engine = 1;
        else {
            fallback = dsa;
            for (unsigned i = 0; i < n; i++) nt_copy(src[i], dst[i], le64toh(entries[i].len));
        }
        status = 0; r.n_done = htole32(n); r.bytes = htole64(bytes);
    } else bytes = 0;
    uint64_t cpu = now(CLOCK_THREAD_CPUTIME_ID) - cpu_start, wall = now(CLOCK_MONOTONIC) - start;
    r.status = htole16(status); r.engine = htole32(engine); r.fallback = htole32(fallback);
    r.host_wall_ns = htole64(wall); r.host_cpu_ns = htole64(cpu);
    fprintf(logfile, "{\"kind\":\"request\",\"cid\":%u,\"seq\":%u,\"status\":%u,\"entries\":%u,"
            "\"bytes\":%" PRIu64 ",\"engine\":\"%s\",\"fallback\":%u,\"wall_ns\":%" PRIu64
            ",\"cpu_ns\":%" PRIu64 ",\"wait_ns\":%" PRIu64 ",\"t0_ns\":%" PRIu64
            ",\"t1_ns\":%" PRIu64 "}\n",
            vm->cid, le32toh(h->seq), status, n, bytes, engine ? "dsa" : "cpu", fallback, wall, cpu, wait, start, start + wall);
    totals.requests++; totals.rejected += status == 1; totals.errors += status == 2;
    totals.bytes += bytes; totals.entries += status ? 0 : n; totals.fallback += fallback;
    totals.wall += wall; totals.cpu += cpu; totals.wait += wait;
    return r;
}
static void stop(int sig) { (void)sig; stopping = 1; }
static int vm_index(uint32_t cid)
{
    for (unsigned i = 0; i < nvms; i++) if (vms[i].cid == cid) return i;
    return -1;
}
static void parse(int argc, char **argv)
{
    enum { LISTEN = 1000, CID, VM, MAP, ENGINE, WQ, WAIT, LOG, BANDWIDTH, TIMEOUT };
    const struct option opts[] = {{"listen",1,0,LISTEN},{"cid",1,0,CID},{"vm",1,0,VM},
        {"map",1,0,MAP},{"engine",1,0,ENGINE},{"wq",1,0,WQ},{"wait",1,0,WAIT},
        {"log",1,0,LOG},{"bandwidth",1,0,BANDWIDTH},{"timeout-ms",1,0,TIMEOUT},
        {"help",0,0,'h'},{0,0,0,0}};
    int current = -1, c;
    logfile = stdout;
    while ((c = getopt_long(argc, argv, "h", opts, NULL)) != -1) {
        switch (c) {
        case LISTEN:
            if (nlisten == MAX_LISTEN) die("too many listeners");
            listeners[nlisten++] = (struct listener){.fd = -1, .vm = current, .address = optarg}; break;
        case CID: case VM: {
            uint64_t cid = number(optarg);
            if (cid < 3 || cid >= UINT32_MAX || vm_index(cid) >= 0 || nvms == MAX_VMS) die("invalid/duplicate guest CID");
            current = nvms++; vms[current].cid = cid; break;
        }
        case MAP:
            if (current < 0) die("--map requires preceding --cid/--vm");
            map_range(&vms[current], optarg); break;
        case ENGINE:
            if (strcmp(optarg, "cpu") && strcmp(optarg, "dsa")) die("engine must be cpu|dsa");
            dsa = !strcmp(optarg, "dsa"); break;
        case WQ: wq = optarg; break;
        case WAIT:
            if (strcmp(optarg, "sleep") && strcmp(optarg, "spin")) die("wait must be sleep|spin");
            spin = !strcmp(optarg, "spin"); break;
        case LOG:
            logfile = fopen(optarg, "a");
            if (!logfile) die("open log: %s", strerror(errno));
            break;
        case BANDWIDTH: bandwidth = number(optarg); if (!bandwidth) die("zero bandwidth"); break;
        case TIMEOUT: timeout_ns = number(optarg); if (!timeout_ns || timeout_ns > 3600000) die("invalid timeout");
            timeout_ns *= 1000000; break;
        case 'h':
            puts("pvcopyd --listen vsock:9407 [--listen unix:PATH] --cid CID\n"
                 "  --map GPA:LEN:PATH:OFFSET ... --engine cpu|dsa [--wq /dev/dsa/wq0.0]\n"
                 "  [--wait sleep|spin] [--bandwidth BYTES_PER_SECOND] [--timeout-ms 30000] [--log FILE]\n"
                 "Multiple VMs: repeat --vm CID --map ...; place each UNIX listener after its --vm.\n"
                 "Use pvmap.py (QMP share=on check) to generate QEMU memfd maps."); exit(0);
        default: die("invalid arguments");
        }
    }
    if (optind != argc || !nvms || !nlisten) die("need VM, maps and listener; see --help");
    for (unsigned i = 0; i < nvms; i++) if (!vms[i].nmap) die("VM has no maps");
    if (dsa && (!wq || strlen(wq) != 14 || strncmp(wq, "/dev/dsa/wq0.", 13) ||
                wq[13] < '0' || wq[13] > '7')) die("DSA needs explicit /dev/dsa/wq0.0..7");
    setvbuf(logfile, NULL, _IOLBF, 0);
}
static void listen_all(void)
{
    for (unsigned i = 0; i < nlisten; i++) {
        struct listener *l = &listeners[i];
        int fd;
        if (!strncmp(l->address, "unix:", 5)) {
            struct sockaddr_un a = {.sun_family = AF_UNIX};
            const char *path = l->address + 5;
            if (!*path || strlen(path) >= sizeof(a.sun_path)) die("invalid UNIX path");
            if (l->vm < 0 && nvms == 1) l->vm = 0;
            if (l->vm < 0) die("multiple VMs: UNIX listener must follow --vm CID");
            strcpy(a.sun_path, path);
            fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
            /* Never remove a pre-existing socket owned by another daemon. */
            if (fd < 0 || bind(fd, (void *)&a, sizeof(a)) || chmod(path, 0600)) die("UNIX bind %s: %s", path, strerror(errno));
        } else if (!strncmp(l->address, "vsock:", 6)) {
            uint64_t port = number(l->address + 6);
            if (!port || port >= UINT32_MAX) die("invalid vsock port");
            struct sockaddr_vm a = {.svm_family = AF_VSOCK, .svm_cid = VMADDR_CID_ANY, .svm_port = port};
            fd = socket(AF_VSOCK, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
            if (fd < 0 || bind(fd, (void *)&a, sizeof(a))) die("vsock bind: %s", strerror(errno));
        } else die("listen must be unix:PATH or vsock:PORT");
        if (listen(fd, 16)) die("listen: %s", strerror(errno));
        l->fd = fd;
    }
}
static void accept_client(struct listener *l)
{
    struct sockaddr_storage peer;
    socklen_t len = sizeof(peer);
    int fd = accept4(l->fd, (void *)&peer, &len, SOCK_CLOEXEC | SOCK_NONBLOCK);
    if (fd < 0) return;
    int vm = l->vm;
    if (peer.ss_family == AF_VSOCK) vm = vm_index(((struct sockaddr_vm *)&peer)->svm_cid);
    if (vm >= 0) for (unsigned i = 0; i < MAX_CLIENTS; i++) if (clients[i].fd < 0) {
        clients[i].fd = fd; clients[i].vm = vm;
        clients[i].used = 0; clients[i].wanted = sizeof(struct pvcp_req_hdr);
        clients[i].sent = sizeof(struct pvcp_resp);
        return;
    }
    close(fd); /* includes unknown guest CIDs */
}
static void read_client(struct client *c)
{
    ssize_t got = recv(c->fd, c->data + c->used, c->wanted - c->used, 0);
    if (got < 0 && (errno == EAGAIN || errno == EINTR)) return;
    if (got <= 0) goto disconnect;
    c->used += got;
    if (c->used != c->wanted) return;
    bool bad = !valid_header((void *)c->data);
    if (c->wanted == sizeof(struct pvcp_req_hdr) && !bad) {
        c->wanted += le32toh(((struct pvcp_req_hdr *)(void *)c->data)->n) * sizeof(struct pvcp_entry);
        return;
    }
    c->reply = process_request(&vms[c->vm], c->data);
    c->sent = 0; c->close_after_reply = bad;
    return;
 disconnect:
    close(c->fd); c->fd = -1;
}
static void write_client(struct client *c)
{
    ssize_t n = send(c->fd, (char *)&c->reply + c->sent, sizeof(c->reply) - c->sent, MSG_NOSIGNAL);
    if (n < 0 && (errno == EAGAIN || errno == EINTR)) return;
    if (n <= 0) { close(c->fd); c->fd = -1; return; }
    c->sent += n;
    if (c->sent == sizeof(c->reply)) {
        if (c->close_after_reply) { close(c->fd); c->fd = -1; return; }
        c->used = 0; c->wanted = sizeof(struct pvcp_req_hdr);
    }
}
int main(int argc, char **argv)
{
    parse(argc, argv);
    struct sigaction sa = {.sa_handler = stop};
    sigemptyset(&sa.sa_mask); sigaction(SIGTERM, &sa, NULL); sigaction(SIGINT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);
    for (unsigned i = 0; i < MAX_CLIENTS; i++) clients[i].fd = -1;
    /* Prefault all DSA storage before submission; never reset it in flight. */
    memset(q.leaf, 0, sizeof(q.leaf)); memset(q.completed, 0, sizeof(q.completed));
    listen_all();
    fprintf(stderr, "pvcopyd: ready (%u VM%s, engine=%s)\n", nvms, nvms == 1 ? "" : "s", dsa ? "dsa" : "cpu");
    while (!stopping) {
        struct pollfd p[MAX_LISTEN + MAX_CLIENTS];
        for (unsigned i = 0; i < nlisten; i++) p[i] = (struct pollfd){.fd = listeners[i].fd, .events = POLLIN};
        for (unsigned i = 0; i < MAX_CLIENTS; i++) p[nlisten + i] = (struct pollfd){.fd = clients[i].fd,
            .events = clients[i].sent < sizeof(struct pvcp_resp) ? POLLOUT : POLLIN};
        if (poll(p, nlisten + MAX_CLIENTS, -1) < 0) { if (errno == EINTR) continue; die("poll"); }
        for (unsigned i = 0; i < nlisten; i++) if (p[i].revents & POLLIN) accept_client(&listeners[i]);
        for (unsigned i = 0; i < MAX_CLIENTS && !stopping; i++)
            if (p[nlisten + i].revents) {
                if (p[nlisten + i].events == POLLOUT) write_client(&clients[i]);
                else read_client(&clients[i]);
            }
    }
    close_queue();
    for (unsigned i = 0; i < MAX_CLIENTS; i++) if (clients[i].fd >= 0) close(clients[i].fd);
    for (unsigned i = 0; i < nlisten; i++) {
        close(listeners[i].fd);
        if (!strncmp(listeners[i].address, "unix:", 5)) unlink(listeners[i].address + 5);
    }
    for (unsigned i = 0; i < nvms; i++) for (unsigned j = 0; j < vms[i].nmap; j++)
        munmap(vms[i].maps[j].ptr, vms[i].maps[j].len);
    fprintf(logfile, "{\"kind\":\"total\",\"requests\":%" PRIu64 ",\"rejected\":%" PRIu64
            ",\"errors\":%" PRIu64 ",\"entries\":%" PRIu64 ",\"bytes\":%" PRIu64
            ",\"fallback\":%" PRIu64 ",\"wall_ns\":%" PRIu64 ",\"cpu_ns\":%" PRIu64 ",\"wait_ns\":%" PRIu64 "}\n",
            totals.requests, totals.rejected, totals.errors, totals.entries, totals.bytes,
            totals.fallback, totals.wall, totals.cpu, totals.wait);
    fclose(logfile);
    return 0;
}

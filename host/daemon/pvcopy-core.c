#define _GNU_SOURCE
#include "pvcopy-core.h"
#include <cpuid.h>
#include <endian.h>
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <immintrin.h>
#include <inttypes.h>
#include <linux/falloc.h>
#include <linux/idxd.h>
#include <linux/vm_sockets.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/eventfd.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/timerfd.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

struct wire_reply {
    struct pvcp_resp header;
    struct pvcp_sync_target nodes[PVCP_MAX_NODES];
};
_Static_assert(offsetof(struct wire_reply, nodes) == sizeof(struct pvcp_resp), "SYNC reply ABI");
struct client {
    int fd, vm;
    size_t used, wanted;
    struct wire_reply reply;
    size_t sent, reply_len;
    bool close_after_reply;
    unsigned char *data;
};
_Static_assert(sizeof(struct pvcp_req_hdr) % _Alignof(struct pvcp_entry) == 0, "wire buffer alignment");
/* Same descriptor/completion ABI and dedicated-WQ submission as 31e dsa-bench. */
struct completion {
    struct dsa_completion_record r;
    char pad[32];
} __attribute__((aligned(64)));
struct batch {
    struct dsa_hw_desc top __attribute__((aligned(64)));
    struct completion done;
    unsigned first, entries, count;
    uint64_t bytes;
    bool active;
};
struct queue {
    int fd;
    void *portal;
    struct dsa_hw_desc *leaf;
    struct completion *completed;
    struct batch *batches;
    unsigned max_batch, slots, next_entry, inflight;
    uint64_t inflight_bytes;
};
/* fd -1 denotes a daemon virtual address. Other intervals are file offsets
 * on the canonical backend fd, even across several FlatView slices. */
/* One copy thread: reuse validation storage across clients/requests. */
static struct { void **src, **dst; struct interval *ranges; struct copy_owner **owners; } work;
_Static_assert(sizeof(struct dsa_hw_desc) == 64, "DSA descriptor ABI");
_Static_assert(sizeof(struct dsa_completion_record) == 32, "DSA completion ABI");
_Static_assert(offsetof(struct dsa_completion_record, bytes_completed) == 4, "DSA completed count ABI");
_Static_assert(offsetof(struct dsa_hw_desc, dst_addr) == 24, "DSA destination ABI");
static struct queue q = {.fd = -1};
static unsigned max_entries = PVCP_MAX;
static bool dsa, spin, dsa_broken;
#ifdef PVCOPY_TEST
static struct vm vms[1];
static bool populate_all = true, eager_dsa_ready;
#endif
static unsigned dsa_disables;
static const char *wq;
static unsigned test_discard_fail_after = PVCP_MAX + 1;
static uint64_t bandwidth = 3972844748ULL, timeout_ns = 30000000000ULL;
static FILE *logfile;
#ifdef PVCOPY_TEST
static struct {
    uint64_t requests, rejected, errors, bytes, entries, fallback, wall, cpu, wait;
} totals;

#endif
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
#ifdef PVCOPY_TEST
static bool overlaps(uint64_t a, uint64_t alen, uint64_t b, uint64_t blen)
{
    return a < b + blen && b < a + alen;
}
#endif
bool valid_header(const struct pvcp_req_hdr *h)
{
    unsigned op = le16toh(h->op), n = le32toh(h->n);
    return le32toh(h->magic) == PVCP_MAGIC && le16toh(h->version) == PVCP_VERSION &&
           !le64toh(h->flags) && n >= 1 &&
           (((op == PVCP_COPY || op == PVCP_DISCARD) && n <= max_entries) ||
            (op == PVCP_SYNC && n <= PVCP_MAX_NODES));
}
struct mapping *map_for(struct vm *vm, uint64_t gpa, uint64_t len)
{
    if (!len || gpa > UINT64_MAX - len) return NULL;
    for (unsigned i = 0; i < vm->nmap; i++) {
        struct mapping *m = &vm->maps[i];
        if (gpa >= m->gpa && gpa - m->gpa < m->len && len <= m->len - (gpa - m->gpa))
            return m;
    }
    return NULL;
}
static void *translate(struct vm *vm, uint64_t gpa, uint64_t len)
{
    struct mapping *m = map_for(vm, gpa, len);
    return m ? (char *)m->ptr + (gpa - m->gpa) : NULL;
}
static int interval_order(const void *a, const void *b)
{
    const struct interval *x = a, *y = b;
    if (x->fd != y->fd) return (x->fd > y->fd) - (x->fd < y->fd);
    return (x->start > y->start) - (x->start < y->start);
}
bool validate_ranges(struct vm *vm, unsigned op, const struct pvcp_entry *entries,
                            unsigned n, uint64_t *bytes)
{
    struct interval *ranges = work.ranges;
    *bytes = 0;
    for (unsigned i = 0; i < n; i++) {
        uint64_t s = le64toh(entries[i].src_gpa), d = le64toh(entries[i].dst_gpa);
        uint64_t len = le64toh(entries[i].len);
        if (!len || ((s | d | len) & (PVCP_PAGE - 1))) return false;
        if (op == PVCP_DISCARD) {
            struct mapping *m = map_for(vm, s, len);
            if (d || !m) return false;
            uint64_t off = m->offset + (s - m->gpa);
            ranges[i] = (struct interval){off, off + len, m->fd};
        } else {
            if (len > CHUNK || !(work.src[i] = translate(vm, s, len)) ||
                !(work.dst[i] = translate(vm, d, len))) return false;
            uintptr_t start = (uintptr_t)work.dst[i];
            ranges[i] = (struct interval){start, start + len, -1};
        }
        *bytes += len;
    }
    /* Reject cross-entry source/destination overlap too: partial DSA work must
     * never destroy any source before the full CPU fallback. Sort only the
     * scratch intervals, preserving wire/copy order. O(n log n), even at 64K. */
    qsort(ranges, n, sizeof(*ranges), interval_order);
    for (unsigned i = 1; i < n; i++)
        if (ranges[i].fd == ranges[i - 1].fd && ranges[i].start < ranges[i - 1].end) return false;
    if (op == PVCP_DISCARD) return true;
    for (unsigned i = 0; i < n; i++) {
        uint64_t s = (uintptr_t)work.src[i], end = s + le64toh(entries[i].len);
        unsigned lo = 0, hi = n;
        /* Nonoverlapping sorted destinations also have increasing ends. */
        while (lo < hi) {
            unsigned mid = lo + (hi - lo) / 2;
            if (ranges[mid].end <= s) lo = mid + 1;
            else hi = mid;
        }
        if (lo < n && ranges[lo].start < end) return false;
    }
    return true;
}
static void nt_copy(const void *src, void *dst, size_t len)
{
    /* A retried DSA leaf can start in the middle of a cache line. The
     * main PV path is page aligned. Flush any cached edge stores. */
    const unsigned char *from = src;
    unsigned char *to = dst;
    size_t prefix = -(uintptr_t)to & 15;
    if (prefix > len) prefix = len;
    if (prefix) {
        if (from) { memcpy(to, from, prefix); from += prefix; }
        else memset(to, 0, prefix);
        _mm_clflush(to);
        to += prefix;
        len -= prefix;
    }
    while (len >= 16) {
        __m128i value = from ? _mm_loadu_si128((const __m128i *)from) : _mm_setzero_si128();
        _mm_stream_si128((__m128i *)to, value);
        if (from) from += 16;
        to += 16;
        len -= 16;
    }
    if (len) {
        if (from) memcpy(to, from, len);
        else memset(to, 0, len);
        _mm_clflush(to);
    }
    /* The caller fences once before publishing its completion. */
}
const char *mapping_backing(int fd, bool dax)
{
    if (dax) return "devdax";
    /* FC registers both ordinary memfds and the mapper's unlinked shmem file
     * as regular files. memfd_create names have a separate /memfd: prefix. */
    char path[64], name[128];
    snprintf(path, sizeof(path), "/proc/self/fd/%d", fd);
    ssize_t n = readlink(path, name, sizeof(name)-1);
    if (n >= 0) {
        name[n] = 0;
        if (!strcmp(name, "/fc-e2-ram (deleted)")) return "e2pool";
    }
    return "memfd";
}
#ifdef PVCOPY_TEST
static void map_range(struct mapping *m)
{
    int flags = MAP_SHARED | (populate_all ? MAP_POPULATE : 0);
    m->ptr = mmap(NULL, m->len, PROT_READ | PROT_WRITE, flags, m->fd, m->offset);
    if (m->ptr == MAP_FAILED) die("mmap GPA %#" PRIx64 ": %s", m->gpa, strerror(errno));
    /* MAP_POPULATE is best effort. Verify eager DSA mappings once at startup
     * so the original COPY hot path needs no additional walks or syscalls. */
    if (eager_dsa_ready && madvise(m->ptr, m->len, MADV_POPULATE_WRITE)) {
        fprintf(stderr, "pvcopyd: eager prefault at GPA %#" PRIx64 " failed (%s), checking each DSA request\n",
                m->gpa, strerror(errno));
        eager_dsa_ready = false;
    }
}
#endif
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
static int64_t attr_number(const char *base, const char *name)
{
    char path[256], value[128] = {0};
    snprintf(path, sizeof(path), "%s/%s", base, name);
    FILE *f = fopen(path, "r");
    if (!f) return -1;
    bool ok = fgets(value, sizeof(value), f) != NULL;
    fclose(f);
    return ok ? strtoll(value, NULL, 0) : -1;
}
static void *aligned_zero(size_t bytes)
{
    void *p;
    if (posix_memalign(&p, 64, bytes)) return NULL;
    memset(p, 0, bytes); /* prefault before any submission */
    return p;
}
static void free_queue_storage(struct queue *queue)
{
    free(queue->leaf); free(queue->completed); free(queue->batches);
    queue->leaf = NULL; queue->completed = NULL; queue->batches = NULL;
}
static bool allocate_queue(struct queue *queue, uint64_t max_batch, uint64_t depth)
{
    if (max_batch < 2 || !depth) return false; /* singleton needs a NOOP */
    unsigned limit = max_entries < 2 ? 2 : max_entries;
    queue->max_batch = max_batch < limit ? max_batch : limit;
    unsigned batches = (max_entries + queue->max_batch - 1) / queue->max_batch;
    queue->slots = depth < batches ? depth : batches;
    queue->leaf = aligned_zero((max_entries + 1) * sizeof(*queue->leaf));
    queue->completed = aligned_zero((max_entries + 1) * sizeof(*queue->completed));
    queue->batches = aligned_zero(queue->slots * sizeof(*queue->batches));
    if (queue->leaf && queue->completed && queue->batches) return true;
    free_queue_storage(queue);
    return false;
}
static void drain_queue(void)
{
    /* idxd release drains a dedicated user WQ. Keep descriptors, completion
     * records and guest mappings alive through close/unmap, then CPU fallback. */
    if (q.fd >= 0) { close(q.fd); q.fd = -1; }
    if (q.portal && q.portal != MAP_FAILED) munmap(q.portal, 4096);
    q.portal = NULL;
}
static void close_queue(void)
{
    drain_queue();
    free_queue_storage(&q);
}
#ifndef DSA_SYSFS
#define DSA_SYSFS "/sys/bus/dsa/devices"
#endif
static char wq_sysfs[256];
static void wq_event(const char *reason)
{
    char line[512];
    snprintf(line, sizeof(line), "{\"kind\":\"dsa_wq\",\"t_ns\":%" PRIu64 ",\"wq\":\"%s\",\"reason\":\"%s\",\"block_on_fault\":%" PRId64
             ",\"prs_disable\":%" PRId64 ",\"ats_disable\":%" PRId64 ",\"pasid_enabled\":%" PRId64 ",\"dsa_disables\":%u}",
             now(CLOCK_MONOTONIC), wq, reason, attr_number(wq_sysfs,"block_on_fault"), attr_number(wq_sysfs,"prs_disable"),
             attr_number(wq_sysfs,"ats_disable"), attr_number(DSA_SYSFS "/dsa0","pasid_enabled"), dsa_disables);
    fprintf(stderr, "%s\n", line);
    if (logfile) fprintf(logfile, "%s\n", line);
}
static void disable_dsa(const char *reason)
{
    if (dsa_broken) return;
    dsa_broken = true;
    dsa_disables++;
    wq_event(reason);
}
static bool wq_lost(void)
{
    return attr(wq_sysfs, "state", "disabled") || attr(DSA_SYSFS "/dsa0","state","halted") ||
           (access(wq, F_OK) < 0 && (errno == ENOENT || errno == ENODEV));
}
static bool open_queue(void)
{
    unsigned a, b, c, d;
    const char *base = wq_sysfs;
    snprintf(wq_sysfs, sizeof(wq_sysfs), DSA_SYSFS "/%s", strrchr(wq, '/') ? strrchr(wq, '/')+1 : wq);
    if (!__get_cpuid_count(7, 0, &a, &b, &c, &d) || !(c & (1u << 28))) return false;
    const char *device = DSA_SYSFS "/dsa0";
    if (!attr(device, "numa_node", "0") || !attr(device, "state", "enabled") ||
        !attr(device, "pasid_enabled", "1") || !attr(base, "mode", "dedicated") ||
        !attr(base, "type", "user") || !attr(base, "state", "enabled") ||
        !attr(base, "group_id", "0") || !attr(base, "clients", "0") ||
        attr_number(base, "max_transfer_size") < CHUNK) return false;
    int64_t batch = attr_number(base, "max_batch_size"), depth = attr_number(base, "size");
    if (batch < 2 || depth < 1 || !allocate_queue(&q, batch, depth)) return false;
    q.fd = open(wq, O_RDWR | O_CLOEXEC);
    if (q.fd < 0) { close_queue(); return false; }
    q.portal = mmap(NULL, 4096, PROT_WRITE, MAP_SHARED, q.fd, 0);
    if (q.portal == MAP_FAILED) { close_queue(); return false; }
    wq_event("open");
    return true;
}
static void descriptor(struct dsa_hw_desc *desc, struct completion *completion,
                       unsigned opcode, void *src, void *dst, uint32_t len)
{
    memset(desc, 0, sizeof(*desc)); memset(completion, 0, sizeof(*completion));
    desc->opcode = opcode;
    desc->flags = IDXD_OP_FLAG_CRAV | IDXD_OP_FLAG_RCR; /* CC=0, BOF=0 */
    desc->completion_addr = (uintptr_t)&completion->r;
    if (opcode == DSA_OPCODE_MEMMOVE || opcode == DSA_OPCODE_MEMFILL) {
        /* For MEMFILL the src_addr union is a zero pattern. */
        desc->src_addr = (uintptr_t)src;
        desc->dst_addr = (uintptr_t)dst;
        desc->xfer_size = len;
    }
}
static unsigned completion_status(const struct completion *c)
{
    return __atomic_load_n(&c->r.status, __ATOMIC_ACQUIRE) & DSA_COMP_STATUS_MASK;
}
/* -1 = failure/partial, 0 = pending, 1 = complete. Read payload only after status. */
static int batch_state(const struct batch *batch, const struct completion *completed)
{
    unsigned state = completion_status(&batch->done);
    if (!state) return 0;
    /* Batch descriptors completed occupies the bytes_completed field (offset
     * 4); older idxd UAPI headers do not provide the descs_completed alias. */
    if (state != DSA_COMP_SUCCESS || batch->done.r.bytes_completed != batch->count) return -1;
    bool pending = false;
    for (unsigned i = batch->first; i < batch->first + batch->count; i++) {
        state = completion_status(&completed[i]);
        if (!state) { pending = true; continue; }
        /* Successful MEMMOVE bytes_completed is zero, NOT the copy length. */
        if (state != DSA_COMP_SUCCESS || completed[i].r.bytes_completed != 0) return -1;
    }
    return pending ? 0 : 1;
}
/* Pure descriptor/window operations: no portal, clock, sleep or device access.
 * Every leaf has its own completion; only fully completed slots are reusable. */
static void prepare_leaves(struct queue *queue, void **src, void **dst,
                           const struct pvcp_entry *entries, unsigned n)
{
    queue->next_entry = queue->inflight = 0; queue->inflight_bytes = 0;
    memset(queue->batches, 0, queue->slots * sizeof(*queue->batches));
    for (unsigned i = 0; i < n; i++)
        descriptor(&queue->leaf[i], &queue->completed[i], src[i] ? DSA_OPCODE_MEMMOVE : DSA_OPCODE_MEMFILL,
                   src[i], dst[i], le64toh(entries[i].len));
    if (n % queue->max_batch == 1)
        descriptor(&queue->leaf[n], &queue->completed[n], DSA_OPCODE_NOOP, NULL, NULL, 0);
}
static bool next_batch(struct queue *queue, unsigned slot, const struct pvcp_entry *entries,
                       unsigned n, struct batch_stats *stats)
{
    if (slot >= queue->slots || queue->batches[slot].active || queue->next_entry == n ||
        queue->inflight == queue->slots) return false;
    struct batch *b = &queue->batches[slot];
    b->first = queue->next_entry;
    b->entries = n - b->first;
    if (b->entries > queue->max_batch) b->entries = queue->max_batch;
    b->count = b->entries < 2 ? 2 : b->entries;
    b->bytes = 0;
    for (unsigned i = b->first; i < b->first + b->entries; i++) b->bytes += le64toh(entries[i].len);
    descriptor(&b->top, &b->done, DSA_OPCODE_BATCH, NULL, NULL, 0);
    b->top.desc_list_addr = (uintptr_t)&queue->leaf[b->first]; b->top.desc_count = b->count;
    b->active = true; queue->next_entry += b->entries;
    queue->inflight++; queue->inflight_bytes += b->bytes;
    stats->batches++;
    if (queue->inflight > stats->max_inflight_batches) stats->max_inflight_batches = queue->inflight;
    return true;
}
/* Check the whole window before refilling: a failure stops further submission. */
static int reap_batches(struct queue *queue)
{
    for (unsigned i = 0; i < queue->slots; i++) {
        struct batch *b = &queue->batches[i];
        if (!b->active) continue;
        int state = batch_state(b, queue->completed);
        if (state < 0) return -(int)i - 1;
        if (state > 0) {
            b->active = false; queue->inflight--; queue->inflight_bytes -= b->bytes;
        }
    }
    return 0;
}
static uint64_t initial_sleep(uint64_t bytes, uint64_t rate, uint64_t limit)
{
    __uint128_t estimate = (__uint128_t)bytes * 800000000 / rate;
    return estimate < limit ? estimate : limit;
}
static void sleep_ns(uint64_t ns)
{
    struct timespec t = {.tv_sec = ns / 1000000000, .tv_nsec = ns % 1000000000};
    while (nanosleep(&t, &t) && errno == EINTR) {}
}
#ifdef PVCOPY_TEST
static void submit_desc(struct dsa_hw_desc *d);
#else
static void submit_desc(struct dsa_hw_desc *d)
{
    _mm_sfence();
    __asm__ volatile("movdir64b (%0), %1" :: "r"(d), "r"(q.portal) : "memory");
}
#endif

static void log_page(FILE *f, const struct mapping *m, uint64_t addr)
{
    uint64_t pte;
    int fd = open("/proc/self/pagemap", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return;
    ssize_t n = pread(fd, &pte, sizeof(pte), (addr / PVCP_PAGE) * sizeof(pte));
    close(fd);
    if (n != sizeof(pte)) return;
    fprintf(f, ",\"pte_present\":%s", pte >> 63 ? "true" : "false");
    uint64_t pfn = pte & ((1ull << 55) - 1);
    if (!(pte >> 63) || !pfn) return;
    fprintf(f, ",\"pfn\":%" PRIu64, pfn);
    if (strcmp(m->backing, "e2pool")) return;
    const char *params = "/sys/module/e2pool/parameters";
    int64_t base = attr_number(params,"base"), bytes = attr_number(params,"bytes");
    if (base < 0 || bytes <= 0) return;
    uint64_t delta = pfn * PVCP_PAGE - (uint64_t)base;
    if (delta < (uint64_t)bytes) fprintf(f, ",\"home_slot\":%" PRIu64, delta / PVCP_PAGE);
    else if (m->node == 0) fputs(",\"local_dram\":true", f);
}
static void log_address(FILE *f, const struct vm *vm, uint64_t addr)
{
    for (unsigned i = 0; vm && i < vm->nmap; i++) {
        const struct mapping *m = &vm->maps[i];
        uint64_t offset = addr - (uintptr_t)m->ptr;
        if (offset >= m->len) continue;
        fprintf(f, "{\"map\":%u,\"backing\":\"%s\",\"node\":%d,\"map_va\":%" PRIuPTR
                ",\"map_len\":%" PRIu64 ",\"gpa\":%" PRIu64 ",\"fd_offset\":%" PRIu64
                ",\"dev\":%ju,\"inode\":%ju", i, m->backing, m->node, (uintptr_t)m->ptr,
                m->len, m->gpa+offset, m->offset+offset, (uintmax_t)m->dev, (uintmax_t)m->inode);
        log_page(f, m, addr);
        fputc('}', f);
        return;
    }
    fputs("null", f);
}

/* Snapshot before touching buffers, resetting any record, or recycling its slot.
 * A zero status has no valid payload (it may still be written on timeout). */
static void log_fault(const struct batch *b, unsigned i, const struct copy_owner *owner,
                      unsigned attempt, const char *action, int error)
{
    const struct dsa_hw_desc *d = &q.leaf[i];
    const struct dsa_completion_record *p = &b->done.r, *r = &q.completed[i].r;
    unsigned ps = __atomic_load_n(&p->status,__ATOMIC_ACQUIRE);
    unsigned ls = __atomic_load_n(&r->status,__ATOMIC_ACQUIRE);
    uint64_t pf = ps ? p->fault_addr : 0, lf = ls ? r->fault_addr : 0;
    uint64_t fault = (ps & DSA_COMP_STATUS_MASK) == DSA_COMP_BATCH_PAGE_FAULT && !ls ? pf : lf;
    const struct vm *vm = owner->vm;
    char *line = NULL;
    size_t size = 0;
    FILE *f = open_memstream(&line, &size);
    if (!f) die("DSA diagnostic buffer: %m");
    fprintf(f, "{\"kind\":\"dsa_fault\",\"t_ns\":%" PRIu64 ",\"action\":\"%s\",\"attempt\":%u,\"errno\":%d,"
            "\"vm\":%s,\"cid\":%u,\"generation\":%" PRIu64 ",\"seq\":%u,\"batch_first\":%u,\"batch_count\":%u,"
            "\"batch_status\":%u,\"batch_status_raw\":%u,\"batch_result\":%u,\"batch_fault_info\":%u,"
            "\"descs_completed\":%u,\"batch_fault_addr\":%" PRIu64 ",\"desc_list_addr\":%" PRIu64
            ",\"leaf\":%u,\"completion_addr\":%" PRIu64 ",\"opcode\":%u,\"flags\":%u,\"leaf_status\":%u,"
            "\"leaf_status_raw\":%u,\"result\":%u,\"fault_info\":%u,\"bytes_completed\":%u,\"fault_addr\":%" PRIu64
            ",\"src\":%" PRIu64 ",\"dst\":%" PRIu64 ",\"len\":%u,\"src_mapping\":",
            now(CLOCK_MONOTONIC), action, attempt, error, vm->id_json ? vm->id_json : "null", vm->cid,
            vm->generation, owner->seq, b->first, b->count, ps & DSA_COMP_STATUS_MASK, ps,
            ps ? p->result : 0, ps ? p->fault_info : 0, ps ? p->bytes_completed : 0, pf,
            (uint64_t)b->top.desc_list_addr, i, (uint64_t)d->completion_addr, d->opcode, d->flags,
            ls & DSA_COMP_STATUS_MASK, ls, ls ? r->result : 0, ls ? r->fault_info : 0,
            ls ? r->bytes_completed : 0, fault, (uint64_t)d->src_addr, (uint64_t)d->dst_addr, d->xfer_size);
    log_address(f, vm, d->src_addr);
    fputs(",\"dst_mapping\":", f); log_address(f, vm, d->dst_addr);
    fputs(",\"fault_mapping\":", f);
    if (fault - b->top.desc_list_addr < b->count * sizeof(*d))
        fputs("{\"backing\":\"descriptor_list\"}", f);
    else if (fault - d->completion_addr < sizeof(*r) || fault - b->top.completion_addr < sizeof(*p))
        fputs("{\"backing\":\"completion_record\"}", f);
    else log_address(f, vm, fault);
    fputs("}\n", f);
    fclose(f);
    fputs(line, stderr);
    if (logfile) fputs(line, logfile);
    free(line);
}

/* copy_from_user/copy_to_user through a private pipe take real CPU faults and
 * return EFAULT on a dead mapping. Write each destination byte back unchanged. */
static bool touch_byte(int p[2], const void *src, void *dst)
{
    return TEMP_FAILURE_RETRY(write(p[1], src, 1)) == 1 && TEMP_FAILURE_RETRY(read(p[0], dst, 1)) == 1;
}
static int touch_remaining(const struct dsa_hw_desc *d)
{
    int p[2], error = 0;
    if (pipe2(p, O_CLOEXEC)) return errno;
    char scratch;
    for (unsigned off = 0; off < d->xfer_size;) {
        char *dst = (char *)(uintptr_t)d->dst_addr + off;
        if ((d->opcode == DSA_OPCODE_MEMMOVE && !touch_byte(p, (char *)(uintptr_t)d->src_addr+off, &scratch)) ||
            !touch_byte(p, dst, dst)) {
            error = errno;
            break;
        }
        /* Source and destination have identical page offsets, including after a partial. */
        off += PVCP_PAGE - ((uintptr_t)dst % PVCP_PAGE);
    }
    close(p[0]); close(p[1]);
    return error;
}

static bool hardware_error(unsigned status)
{
    return status == DSA_COMP_HW_ERR1 || status == DSA_COMP_HW_ERR_DRB;
}
static void cpu_leaf(const struct dsa_hw_desc *d, struct copy_owner *owner)
{
    if (owner->error || d->opcode == DSA_OPCODE_NOOP) return;
    void *dst = (void *)(uintptr_t)d->dst_addr;
    nt_copy(d->opcode == DSA_OPCODE_MEMFILL ? NULL : (const void *)(uintptr_t)d->src_addr, dst, d->xfer_size);
    _mm_sfence();
    owner->fallback = true;
}

#define DSA_MAX_RETRIES 3
static bool remaining_desc(struct dsa_hw_desc *next, const struct dsa_completion_record *r)
{
    bool move = next->opcode == DSA_OPCODE_MEMMOVE;
    if (r->bytes_completed > next->xfer_size || (move && r->result > 1)) return false;
    if (!move || !r->result) {
        if (move) next->src_addr += r->bytes_completed;
        next->dst_addr += r->bytes_completed;
    }
    next->xfer_size -= r->bytes_completed;
    return true;
}
/* The completed parent frees one WQ slot. Reuse that credit for one direct
 * continuation at a time. Other in-flight parents have disjoint destinations. */
static bool repair_batch(struct batch *b, struct copy_owner **owners, uint64_t deadline)
{
    unsigned parent = completion_status(&b->done), completed = b->done.r.bytes_completed;
    bool list_fault = parent == DSA_COMP_BATCH_PAGE_FAULT && completed < b->count;
    bool valid = list_fault || (parent == DSA_COMP_BATCH_FAIL && completed <= b->count) ||
                 (parent == DSA_COMP_SUCCESS && completed == b->count);
    bool saw_failure = false;
    for (unsigned j = 0; j < b->count; j++) {
        unsigned i = b->first + j;
        struct copy_owner *owner = owners[b->first + (j < b->entries ? j : 0)];
        struct dsa_hw_desc *d = &q.leaf[i];
        struct dsa_completion_record *r = &q.completed[i].r;
        for (unsigned attempt = 0;; attempt++) {
            unsigned status = completion_status(&q.completed[i]);
            if (valid && status == DSA_COMP_SUCCESS && !r->bytes_completed) break;
            saw_failure = true;
            if (hardware_error(parent) || hardware_error(status)) {
                log_fault(b, i, owner, attempt, "disable", 0);
                disable_dsa("hardware_error");
                return false;
            }
            bool unissued = (list_fault || parent == DSA_COMP_BATCH_FAIL) && j >= completed && !status && !attempt;
            bool partial = status == DSA_COMP_PAGE_FAULT_NOBOF || status == DSA_COMP_PAGE_FAULT_IR;
            struct dsa_hw_desc next = *d;
            bool data = d->opcode == DSA_OPCODE_MEMMOVE || d->opcode == DSA_OPCODE_MEMFILL;
            bool resume = valid && data && (unissued || (partial && remaining_desc(&next, r)));
            if (resume && !next.xfer_size) { log_fault(b, i, owner, attempt, "no_remainder", 0); break; }
            bool retry = resume && attempt < DSA_MAX_RETRIES && now(CLOCK_MONOTONIC) < deadline;
            log_fault(b, i, owner, attempt, retry ? "retry" : "fallback", 0);
            if (!retry) {
                if (data) cpu_leaf(&next, owner);
                else if (!unissued) cpu_leaf(&q.leaf[b->first], owner); /* singleton's failed padding NOOP */
                break;
            }
            int error = touch_remaining(&next);
            log_fault(b, i, owner, attempt, error ? "touch_failed" : "resubmit", error);
            if (error) {
                owner->error = error;
                break;
            }
            *d = next;
            memset(r, 0, sizeof(*r));
            owner->retries++;
            submit_desc(d);
            while (!completion_status(&q.completed[i])) {
                if (now(CLOCK_MONOTONIC) >= deadline) {
                    log_fault(b, i, owner, attempt+1, "timeout", 0);
                    return false;
                }
                if (spin) _mm_pause(); else sleep_ns(50000);
            }
        }
    }
    if (!saw_failure) {
        /* No leaf accounts for the failed parent. Preserve the batch check. */
        log_fault(b, b->first, owners[b->first], 0, "batch_fallback", 0);
        for (unsigned i = b->first; i < b->first+b->entries; i++) cpu_leaf(&q.leaf[i], owners[i]);
    }
    return true;
}

static bool run_dsa(void **src, void **dst, const struct pvcp_entry *entries,
                    unsigned n, uint64_t *wait_ns, struct batch_stats *stats, struct copy_owner **owners)
{
    if (dsa_broken) return false;
    if (q.fd < 0 && !open_queue()) {
        if (wq_lost()) disable_dsa("wq_lost"); else wq_event("open_failed");
        return false;
    }
    prepare_leaves(&q, src, dst, entries, n);
    uint64_t start = now(CLOCK_MONOTONIC), deadline = start + timeout_ns;
    bool first = true;
    for (;;) {
        int state = reap_batches(&q);
        if (state < 0) {
            struct batch *b = &q.batches[-state-1];
            if (!repair_batch(b, owners, deadline)) break;
            b->active = false; q.inflight--; q.inflight_bytes -= b->bytes;
            continue;
        }
        if (q.next_entry == n && !q.inflight) { *wait_ns = now(CLOCK_MONOTONIC) - start; return true; }
        if (now(CLOCK_MONOTONIC) >= deadline) break;
        for (unsigned i = 0; i < q.slots; i++) if (next_batch(&q, i, entries, n, stats)) {
            /* Dedicated WQs drop excess MOVDIR64B submissions. next_batch
             * counts every parent until its parent AND leaves have completed. */
            submit_desc(&q.batches[i].top);
        }
        if (first && !spin) {
            /* Estimate only bytes currently in flight: sleeping for unsubmitted
             * bytes would stall refill when the WQ is smaller than the request. */
            uint64_t current = now(CLOCK_MONOTONIC);
            if (current < deadline) sleep_ns(initial_sleep(q.inflight_bytes, bandwidth, deadline - current));
            first = false;
            continue;
        }
        if (spin) _mm_pause();
        else sleep_ns(50000);
    }
    if (!dsa_broken) {
        if (wq_lost()) disable_dsa("wq_lost"); else wq_event("timeout");
    }
    /* Completion storage and registrations outlive the dedicated WQ drain. */
    for (unsigned slot = 0; slot < q.slots; slot++) {
        struct batch *b = &q.batches[slot];
        if (b->active && !completion_status(&b->done))
            log_fault(b, b->first, owners[b->first], 0, "timeout", 0);
    }
    drain_queue();
    for (unsigned slot = 0; slot < q.slots; slot++) {
        struct batch *b = &q.batches[slot];
        if (!b->active) continue;
        for (unsigned i = b->first; i < b->first+b->entries; i++) {
            unsigned status = completion_status(&q.completed[i]);
            if (hardware_error(status) || hardware_error(completion_status(&b->done))) disable_dsa("hardware_error");
            if (status == DSA_COMP_SUCCESS && !q.completed[i].r.bytes_completed) continue;
            log_fault(b, i, owners[i], 0, "drained_fallback", 0);
            cpu_leaf(&q.leaf[i], owners[i]);
        }
    }
    for (unsigned i = q.next_entry; i < n; i++) cpu_leaf(&q.leaf[i], owners[i]);
    free_queue_storage(&q);
    *wait_ns = now(CLOCK_MONOTONIC) - start; /* include drain wall time */
    return true;
}
/* The scratch intervals are sorted. Merge adjacent ranges, including shared
 * sources for DSA reads and contiguous offsets across slices of one memfd. */
struct range_result apply_sorted_ranges(enum range_action action, const struct interval *ranges, unsigned n)
{
    struct range_result r = {.start = now(CLOCK_MONOTONIC)};
    unsigned limit = n;
    if (action == PUNCH && test_discard_fail_after < n) limit = test_discard_fail_after;
    while (r.done < limit) {
        struct interval span = ranges[r.done];
        unsigned next = r.done + 1;
        while (next < limit && ranges[next].fd == span.fd && ranges[next].start <= span.end) {
            if (span.end < ranges[next].end) span.end = ranges[next].end;
            next++;
        }
        uint64_t len = span.end - span.start;
        int rc;
        do {
            r.calls++;
            if (action == PUNCH)
                rc = fallocate(span.fd, FALLOC_FL_PUNCH_HOLE | FALLOC_FL_KEEP_SIZE, span.start, len);
            else
                rc = madvise((void *)(uintptr_t)span.start, len,
                             action == POPULATE_WRITE ? MADV_POPULATE_WRITE : MADV_POPULATE_READ);
        } while (rc < 0 && errno == EINTR);
        if (rc < 0) { r.error = errno; break; }
        r.bytes += len;
        r.done = next;
    }
    if (!r.error && limit < n) {
        test_discard_fail_after = PVCP_MAX + 1; /* one failure, then allow the full retry */
        r.error = EIO;
    }
    r.ns = now(CLOCK_MONOTONIC) - r.start;
    return r;
}

#ifdef PVCOPY_TEST
static struct range_result apply_ranges(enum range_action action, unsigned n)
{
    return apply_sorted_ranges(action, work.ranges, n);
}

struct copy_stats {
    struct range_result dst, src;
    struct batch_stats batches;
    struct copy_owner owner;
    uint64_t wait;
    unsigned engine, fallback;
};

static bool populate_copy(const struct pvcp_entry *entries, unsigned n, bool try_dsa, struct copy_stats *s)
{
    if (populate_all && (!try_dsa || eager_dsa_ready)) return true;
    s->dst = apply_ranges(POPULATE_WRITE, n);
    if (s->dst.error) return false;
    if (try_dsa) {
        /* A resident guest source may still lack a PTE in this process's SVA
         * address space. Populate read translations without dirtying sources. */
        for (unsigned i = 0; i < n; i++) {
            uintptr_t addr = (uintptr_t)work.src[i];
            work.ranges[i] = (struct interval){addr, addr + le64toh(entries[i].len), -1};
        }
        qsort(work.ranges, n, sizeof(*work.ranges), interval_order);
        s->src = apply_ranges(POPULATE_READ, n);
    }
    return !s->src.error;
}

static unsigned copy_request(const struct pvcp_entry *entries, unsigned n, struct copy_stats *s)
{
    bool try_dsa = dsa && !dsa_broken;
    if (!populate_copy(entries, n, try_dsa, s)) return 2;
    if (try_dsa) {
        for (unsigned i = 0; i < n; i++) work.owners[i] = &s->owner;
        if (run_dsa(work.src, work.dst, entries, n, &s->wait, &s->batches, work.owners)) {
            s->fallback = s->owner.fallback;
            s->engine = !s->fallback && !s->owner.error;
            return s->owner.error ? 2 : 0;
        }
    }
    s->fallback = dsa;
    for (unsigned i = 0; i < n; i++) nt_copy(work.src[i], work.dst[i], le64toh(entries[i].len));
    _mm_sfence();
    return 0;
}

#endif

uint64_t node_target(const struct balloon_node *node)
{
    if (node->mode == TARGET_NONE) return 0;
    if (node->mode == TARGET_SET) return node->rule_pages;
    uint64_t extra = node->free_pages > node->rule_pages ? node->free_pages - node->rule_pages : 0;
    if (extra > UINT64_MAX - node->held_pages) return UINT64_MAX;
    return node->held_pages + extra;
}

void sync_nodes(struct vm *vm, const struct pvcp_sync_node *entries,
                       struct pvcp_sync_target *targets, unsigned n)
{
    vm->nnodes = n;
    for (unsigned i = 0; i < n; i++) {
        struct balloon_node *node = &vm->nodes[i];
        node->free_pages = le64toh(entries[i].free_pages);
        node->held_pages = le64toh(entries[i].held_pages);
        node->total_pages = le64toh(entries[i].total_pages);
        targets[i].target_pages = htole64(node_target(node));
        targets[i].flags = htole64(node->mode != TARGET_NONE);
        /* SYNC reports held (returned + pending). Deflation is guest-local;
         * retryable GPA punches cannot provide a per-node ownership count. */
        targets[i].returned_pages_host_view = entries[i].held_pages;
    }
}

#ifdef PVCOPY_TEST
static size_t process_request(struct vm *vm, const unsigned char *data, struct wire_reply *out)
{
    const struct pvcp_req_hdr *h = (const void *)data;
    const struct pvcp_entry *entries = (const void *)(data + sizeof(*h));
    struct pvcp_resp r = {.magic = htole32(PVCP_MAGIC), .version = htole16(PVCP_VERSION), .seq = h->seq};
    struct copy_stats copy = {0};
    struct range_result discard = {0};
    uint64_t start = now(CLOCK_MONOTONIC), cpu_start = now(CLOCK_THREAD_CPUTIME_ID);
    uint64_t bytes = 0, requested = 0;
    unsigned n = le32toh(h->n), op = le16toh(h->op), seq = le32toh(h->seq), status = 1, done = 0;
    size_t size = sizeof(r);
    if (valid_header(h)) {
        if (op == PVCP_SYNC) {
            sync_nodes(vm, (const void *)entries, out->nodes, n);
            status = 0; done = n; size += n * sizeof(*out->nodes);
        } else if (validate_ranges(vm, op, entries, n, &requested)) {
            if (op == PVCP_DISCARD) {
                discard = apply_ranges(PUNCH, n);
                /* A punch can remove PTEs in any mapping of the inode. Even a
                 * failed syscall can have made progress. Recheck before DSA. */
                if (discard.calls) eager_dsa_ready = false;
                status = discard.error ? 2 : 0; done = discard.done; bytes = discard.bytes;
            } else {
                copy.owner.vm = vm;
                copy.owner.seq = seq;
                status = copy_request(entries, n, &copy);
                if (!status) { done = n; bytes = requested; }
            }
        }
    }
    uint64_t cpu = now(CLOCK_THREAD_CPUTIME_ID) - cpu_start, wall = now(CLOCK_MONOTONIC) - start;
    r.n_done = htole32(done); r.bytes = htole64(bytes);
    r.status = htole16(status); r.engine = htole32(copy.engine); r.fallback = htole32(copy.fallback);
    r.host_wall_ns = htole64(wall); r.host_cpu_ns = htole64(cpu);
    out->header = r;
    if (copy.dst.calls) {
        fprintf(logfile, "{\"kind\":\"populate\",\"cid\":%u,\"seq\":%u,\"entries\":%u,\"n_done\":%u,"
                "\"bytes\":%" PRIu64 ",\"ranges\":%u,\"populate_ns\":%" PRIu64 ",\"t0_ns\":%" PRIu64
                ",\"t1_ns\":%" PRIu64 ",\"src_ranges\":%u,\"src_populate_ns\":%" PRIu64 ",\"errno\":%d}\n",
                vm->cid, seq, n, copy.dst.done, copy.dst.bytes, copy.dst.calls, copy.dst.ns, copy.dst.start,
                copy.dst.start + copy.dst.ns, copy.src.calls, copy.src.ns,
                copy.dst.error ? copy.dst.error : copy.src.error);
    }
    if (op != PVCP_DISCARD && op != PVCP_SYNC) {
        fprintf(logfile, "{\"kind\":\"request\",\"cid\":%u,\"seq\":%u,\"status\":%u,\"entries\":%u,"
                "\"bytes\":%" PRIu64 ",\"engine\":\"%s\",\"fallback\":%u,\"wall_ns\":%" PRIu64
                ",\"cpu_ns\":%" PRIu64 ",\"wait_ns\":%" PRIu64 ",\"t0_ns\":%" PRIu64
                ",\"t1_ns\":%" PRIu64 ",\"batches\":%u,\"max_inflight_batches\":%u,\"populate_ns\":%" PRIu64
                ",\"dsa_retries\":%u,\"dsa_disables\":%u}\n",
                vm->cid, seq, status, n, bytes, copy.engine ? "dsa" : "cpu", copy.fallback, wall, cpu, copy.wait,
                start, start + wall, copy.batches.batches, copy.batches.max_inflight_batches, copy.dst.ns,
                copy.owner.retries, dsa_disables);
        /* The existing total is compared with the guest's pv_copy counters. */
        totals.requests++; totals.rejected += status == 1; totals.errors += status == 2;
        totals.bytes += bytes; totals.entries += done; totals.fallback += copy.fallback;
        totals.wall += wall; totals.cpu += cpu; totals.wait += copy.wait;
        return size;
    }
    const char *kind = op == PVCP_DISCARD ? "discard" : "sync";
    flockfile(logfile); /* a periodic account row must not split this JSON line */
    fprintf(logfile, "{\"kind\":\"%s\",\"cid\":%u,\"seq\":%u,\"status\":%u,\"entries\":%u,"
            "\"bytes\":%" PRIu64 ",\"wall_ns\":%" PRIu64 ",\"cpu_ns\":%" PRIu64
            ",\"t0_ns\":%" PRIu64 ",\"t1_ns\":%" PRIu64,
            kind, vm->cid, seq, status, n, bytes, wall, cpu, start, start + wall);
    if (op == PVCP_DISCARD) {
        fprintf(logfile, ",\"n_done\":%u,\"ranges\":%u,\"discard_ns\":%" PRIu64 ",\"errno\":%d}\n",
                done, discard.calls, discard.ns, discard.error);
    } else {
        fprintf(logfile, ",\"n_done\":%u,\"nodes\":[", done);
        for (unsigned i = 0; i < done; i++) {
            const struct balloon_node *node = &vm->nodes[i];
            fprintf(logfile, "%s{\"free\":%" PRIu64 ",\"held\":%" PRIu64 ",\"total\":%" PRIu64
                    ",\"target\":%" PRIu64 ",\"flags\":%" PRIu64 "}", i ? "," : "", node->free_pages,
                    node->held_pages, node->total_pages, le64toh(out->nodes[i].target_pages),
                    le64toh(out->nodes[i].flags));
        }
        fputs("]}\n", logfile);
    }
    funlockfile(logfile);
    return size;
}
static void disconnect_client(struct client *c)
{
    close(c->fd); c->fd = -1;
    free(c->data); c->data = NULL;
}
static void read_client(struct client *c)
{
    /* Consume exactly one header/body, never bytes from the next request.
     * Pipelined requests stay in the socket while a reply is partially sent. */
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
    c->reply_len = process_request(&vms[c->vm], c->data, &c->reply);
    c->sent = 0; c->close_after_reply = bad;
    return;
 disconnect:
    disconnect_client(c);
}
static void write_client(struct client *c)
{
    ssize_t n = send(c->fd, (char *)&c->reply + c->sent, c->reply_len - c->sent, MSG_NOSIGNAL);
    if (n < 0 && (errno == EAGAIN || errno == EINTR)) return;
    if (n <= 0) { disconnect_client(c); return; }
    c->sent += n;
    if (c->sent == c->reply_len) {
        if (c->close_after_reply) { disconnect_client(c); return; }
        c->used = 0; c->wanted = sizeof(struct pvcp_req_hdr);
    }
}

enum control_op { CMD_INVALID, CMD_SET, CMD_HEADROOM, CMD_CLEAR, CMD_GET, CMD_DROP_PTES };
#endif

#ifdef PVCOPY_FLEET
static void allocate_workspace(void)
{
    work.src = calloc(max_entries, sizeof(*work.src));
    work.dst = calloc(max_entries, sizeof(*work.dst));
    work.ranges = calloc(max_entries, sizeof(*work.ranges));
    if (dsa) work.owners = calloc(max_entries, sizeof(*work.owners));
    if (!work.src || !work.dst || !work.ranges || (dsa && !work.owners)) die("allocate validation workspace");
}

void fleet_engine_open(const char *wq_path, FILE *log)
{
    logfile = log;
    allocate_workspace();
    wq = wq_path;
    dsa = wq != NULL;
    if (dsa && !open_queue()) die("cannot acquire dedicated DSA WQ %s", wq);
}
unsigned fleet_batch_size(void) { return q.max_batch; }
unsigned fleet_dsa_disables(void) { return dsa_disables; }
void fleet_engine_close(void)
{
    close_queue();
    free(work.src); free(work.dst); free(work.ranges);
}
bool fleet_copy(void **src, void **dst, const struct pvcp_entry *entries, unsigned n,
                uint64_t *wait_ns, struct batch_stats *stats, struct copy_owner **owners)
{
    if (dsa && run_dsa(src, dst, entries, n, wait_ns, stats, owners)) return true;
    for (unsigned i = 0; i < n; i++) {
        size_t len = le64toh(entries[i].len);
        nt_copy(src[i], dst[i], len);
    }
    _mm_sfence();
    return false;
}
#endif

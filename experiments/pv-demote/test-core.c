/* Exercise real validation/completion code without opening a device. */
#define main daemon_main
#include "pvcopyd.c"
#undef main
#include <assert.h>

static void complete_batch(struct queue *queue, unsigned slot)
{
    struct batch *b = &queue->batches[slot];
    b->done.r.bytes_completed = b->count;
    for (unsigned i = b->first; i < b->first + b->count; i++)
        queue->completed[i].r.status = DSA_COMP_SUCCESS;
    b->done.r.status = DSA_COMP_SUCCESS;
}

static void test_batches(void)
{
    struct queue queue = {.fd = -1};
    assert(!allocate_queue(&queue, 1, 2));
    assert(!allocate_queue(&queue, 1024, 0));
    assert(allocate_queue(&queue, 1024, 2));
    assert(queue.slots == 2 && queue.max_batch == 1024);
    struct pvcp_entry *entries = calloc(PVCP_MAX, sizeof(*entries));
    assert(entries);
    for (unsigned i = 0; i < PVCP_MAX; i++) {
        work.src[i] = (void *)(uintptr_t)(0x100000ULL + i * PVCP_PAGE);
        work.dst[i] = (void *)(uintptr_t)(0x100000000ULL + i * PVCP_PAGE);
        entries[i].len = htole64(PVCP_PAGE);
    }
    unsigned sizes[] = {1, 2, 1023, 1024, 1025, 2048, 2049, PVCP_MAX};
    for (unsigned k = 0; k < sizeof(sizes) / sizeof(*sizes); k++) {
        unsigned n = sizes[k], seen = 0;
        struct batch_stats stats = {0};
        prepare_leaves(&queue, work.src, work.dst, entries, n);
        assert(!(queue.leaf[0].flags & IDXD_OP_FLAG_CC));
        for (unsigned i = 0; i < n; i++) {
            assert(queue.leaf[i].opcode == DSA_OPCODE_MEMMOVE);
            assert(queue.leaf[i].src_addr == (uintptr_t)work.src[i]);
            assert(queue.leaf[i].dst_addr == (uintptr_t)work.dst[i]);
            assert(queue.leaf[i].xfer_size == PVCP_PAGE);
            assert(queue.leaf[i].completion_addr == (uintptr_t)&queue.completed[i].r);
        }
        do {
            for (unsigned slot = 0; slot < queue.slots; slot++)
                if (next_batch(&queue, slot, entries, n, &stats)) {
                    struct batch *b = &queue.batches[slot];
                    assert(b->first == seen && b->count >= 2 && b->count <= 1024);
                    assert(b->top.desc_list_addr == (uintptr_t)&queue.leaf[seen]);
                    assert(b->top.desc_count == b->count);
                    assert(b->top.completion_addr == (uintptr_t)&b->done.r);
                    seen += b->entries;
                    if (b->entries == 1) assert(queue.leaf[seen].opcode == DSA_OPCODE_NOOP);
                }
            assert(queue.inflight <= 2);
            assert(!next_batch(&queue, 0, entries, n, &stats));
            /* Out-of-order completion: refill slot 1 while slot 0 is pending. */
            unsigned slot = queue.batches[1].active ? 1 : 0;
            complete_batch(&queue, slot);
            assert(reap_batches(&queue) == 0);
        } while (queue.next_entry < n || queue.inflight);
        assert(seen == n && queue.inflight_bytes == 0);
        assert(stats.batches == (n + 1023) / 1024);
        assert(stats.max_inflight_batches == (n > 1024 ? 2 : 1));
    }
    /* The shared engine can interleave a DAX zero scrub with an ordinary COPY. */
    void *saved_src = work.src[0];
    work.src[0] = NULL;
    prepare_leaves(&queue, work.src, work.dst, entries, 2);
    assert(queue.leaf[0].opcode == DSA_OPCODE_MEMFILL && queue.leaf[0].pattern == 0);
    assert(queue.leaf[0].dst_addr == (uintptr_t)work.dst[0] && queue.leaf[0].xfer_size == PVCP_PAGE);
    assert(queue.leaf[1].opcode == DSA_OPCODE_MEMMOVE);
    work.src[0] = saved_src;
    /* Partial/error in a later batch stops refill with earlier work pending. */
    struct batch_stats stats = {0};
    prepare_leaves(&queue, work.src, work.dst, entries, 2049);
    assert(next_batch(&queue, 0, entries, 2049, &stats));
    assert(next_batch(&queue, 1, entries, 2049, &stats));
    queue.batches[1].done.r.status = DSA_COMP_SUCCESS;
    queue.batches[1].done.r.bytes_completed = 1023;
    assert(reap_batches(&queue) == -1 && queue.next_entry == 2048);
    queue.batches[1].done.r.bytes_completed = 1024;
    queue.completed[1024].r.status = DSA_COMP_PAGE_FAULT_NOBOF;
    assert(reap_batches(&queue) == -1 && queue.inflight == 2);
    free_queue_storage(&queue);
    /* A one-slot WQ and a smaller/non-power-of-two leaf limit must refill
     * repeatedly without exceeding either sysfs limit, including a final NOOP. */
    unsigned limits[] = {2, 3, 1024};
    for (unsigned k = 0; k < sizeof(limits) / sizeof(*limits); k++) {
        assert(allocate_queue(&queue, limits[k], 1));
        stats = (struct batch_stats){0};
        prepare_leaves(&queue, work.src, work.dst, entries, 2050);
        unsigned seen = 0;
        while (seen < 2050) {
            assert(next_batch(&queue, 0, entries, 2050, &stats));
            struct batch *b = &queue.batches[0];
            assert(b->first == seen && b->count <= limits[k]);
            assert(queue.inflight == 1 && queue.inflight_bytes == b->entries * (uint64_t)PVCP_PAGE);
            assert(!next_batch(&queue, 0, entries, 2050, &stats));
            seen += b->entries;
            complete_batch(&queue, 0);
            assert(reap_batches(&queue) == 0 && !queue.inflight);
        }
        assert(stats.batches == (2050 + limits[k] - 1) / limits[k] && stats.max_inflight_batches == 1);
        free_queue_storage(&queue);
    }
    free(entries);
    assert(allocate_queue(&queue, UINT64_MAX, UINT64_MAX));
    assert(queue.max_batch == PVCP_MAX && queue.slots == 1);
    free_queue_storage(&queue);
    max_entries = 1;
    assert(allocate_queue(&queue, 1024, 512));
    assert(queue.max_batch == 2 && queue.slots == 1);
    free_queue_storage(&queue); max_entries = PVCP_MAX;
}

/* Compare acceptance against the original quadratic overlap rules, including
 * shared sources, nested intervals, adjacency and arbitrary entry ordering. */
static void test_validation(void)
{
    void *memory = mmap(NULL, 64 * PVCP_PAGE, PROT_READ | PROT_WRITE,
                        MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    assert(memory != MAP_FAILED);
    struct vm vm = {.nmap = 1, .maps = {{.len = 64 * PVCP_PAGE, .ptr = memory}}};
    struct pvcp_entry entries[16];
    unsigned seed = 41;
    for (unsigned trial = 0; trial < 4000; trial++) {
        unsigned n = 1 + rand_r(&seed) % 16;
        bool expected = true;
        uint64_t bytes;
        for (unsigned i = 0; i < n; i++)
            entries[i] = (struct pvcp_entry){htole64((rand_r(&seed) % 60) * PVCP_PAGE),
                htole64((rand_r(&seed) % 60) * PVCP_PAGE), htole64((1 + rand_r(&seed) % 4) * PVCP_PAGE)};
        for (unsigned i = 0; i < n; i++) for (unsigned j = 0; j < n; j++) {
            if (overlaps(le64toh(entries[i].src_gpa), le64toh(entries[i].len),
                         le64toh(entries[j].dst_gpa), le64toh(entries[j].len)) ||
                (i != j && overlaps(le64toh(entries[i].dst_gpa), le64toh(entries[i].len),
                                   le64toh(entries[j].dst_gpa), le64toh(entries[j].len)))) expected = false;
        }
        assert(validate_ranges(&vm, PVCP_COPY, entries, n, &bytes) == expected);
    }
    munmap(memory, 64 * PVCP_PAGE);
}

static void test_status_two(const struct vm *vm, const unsigned char *wire)
{
    /* Status 2 is not a framing error: an already queued request survives the
     * reply/reset path. Production device failures normally succeed via CPU. */
    int pair[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, pair));
    struct client c = {.fd = pair[0], .vm = 0, .used = 48, .wanted = 48,
        .reply.header = {.magic = htole32(PVCP_MAGIC), .version = htole16(PVCP_VERSION), .status = htole16(2)},
        .reply_len = sizeof(struct pvcp_resp),
        .data = malloc(48)};
    assert(c.data); vms[0] = *vm;
    assert(send(pair[1], wire, 48, 0) == 48);
    write_client(&c);
    assert(c.fd >= 0 && c.used == 0 && c.wanted == sizeof(struct pvcp_req_hdr));
    struct pvcp_resp reply;
    assert(recv(pair[1], &reply, sizeof(reply), 0) == sizeof(reply));
    assert(le16toh(reply.status) == 2);
    read_client(&c); read_client(&c);
    assert(c.sent == 0 && !c.reply.header.status && !c.close_after_reply);
    write_client(&c);
    assert(recv(pair[1], &reply, sizeof(reply), 0) == sizeof(reply));
    assert(!reply.status && le32toh(reply.n_done) == 1);
    disconnect_client(&c); close(pair[1]);
}

static void test_dsa_population_gate(void)
{
    int fd = memfd_create("pvcp-prefault", MFD_CLOEXEC);
    assert(fd >= 0 && !ftruncate(fd, 3 * PVCP_PAGE));
    struct vm vm = {.nmap = 1, .maps = {{.len = 3 * PVCP_PAGE, .fd = fd}}};
    dsa = true; dsa_broken = false;
    wq = "test-only-missing-queue";
    populate_all = eager_dsa_ready = true;
    map_range(&vm.maps[0]);
    assert(eager_dsa_ready);
    struct pvcp_entry pair[2] = {{0, htole64(PVCP_PAGE), htole64(PVCP_PAGE)},
                                  {0, htole64(2 * PVCP_PAGE), htole64(PVCP_PAGE)}};
    struct copy_stats eager = {0};
    uint64_t bytes;
    assert(validate_ranges(&vm, PVCP_COPY, pair, 2, &bytes));
    assert(populate_copy(pair, 2, true, &eager) && !eager.dst.calls && !eager.src.calls);

    struct { struct pvcp_req_hdr h; struct pvcp_entry entry; } punch = {
        .h = {.magic = htole32(PVCP_MAGIC), .version = htole16(1), .op = htole16(PVCP_DISCARD), .n = htole32(1)},
        .entry = {.src_gpa = htole64(PVCP_PAGE), .len = htole64(PVCP_PAGE)}};
    struct wire_reply reply;
    logfile = tmpfile(); assert(logfile);
    assert(process_request(&vm, (const void *)&punch, &reply) == sizeof(reply.header));
    assert(!reply.header.status && !eager_dsa_ready);
    assert(validate_ranges(&vm, PVCP_COPY, pair, 2, &bytes));
    assert(populate_copy(pair, 2, true, &eager));
    assert(eager.dst.calls == 1 && eager.dst.bytes == 2 * PVCP_PAGE);
    assert(eager.src.calls == 1 && eager.src.bytes == PVCP_PAGE); /* shared source */
    fclose(logfile);

    assert(!ftruncate(fd, 2 * PVCP_PAGE));
    for (unsigned eager = 0; eager <= 1; eager++) {
        populate_all = eager;
        /* Both ranges validate in the registered map. The page past EOF makes
         * the real madvise fail before queue opening or CPU fallback. */
        for (unsigned bad_dst = 0; bad_dst <= 1; bad_dst++) {
            struct pvcp_entry entry = {.src_gpa = htole64(bad_dst ? 0 : 2 * PVCP_PAGE),
                .dst_gpa = htole64(bad_dst ? 2 * PVCP_PAGE : PVCP_PAGE), .len = htole64(PVCP_PAGE)};
            struct copy_stats stats = {0};
            assert(validate_ranges(&vm, PVCP_COPY, &entry, 1, &bytes));
            assert(copy_request(&entry, 1, &stats) == 2);
            assert(stats.dst.calls == 1 && (stats.dst.error != 0) == bad_dst);
            assert(stats.src.calls == !bad_dst && (stats.src.error != 0) == !bad_dst);
            assert(!stats.fallback && !stats.batches.batches && !dsa_broken && q.fd < 0);
        }
    }
    populate_all = true; dsa = false; wq = NULL;
    munmap(vm.maps[0].ptr, vm.maps[0].len); close(fd);
}

int main(void)
{
    work.src = calloc(max_entries, sizeof(*work.src));
    work.dst = calloc(max_entries, sizeof(*work.dst));
    work.ranges = calloc(max_entries, sizeof(*work.ranges));
    assert(work.src && work.dst && work.ranges);
    _Alignas(8) unsigned char wire[48] = {
        0x50,0x43,0x56,0x50, 1,0, 1,0, 0x78,0x56,0x34,0x12, 1,0,0,0,
        0,0,0,0,0,0,0,0,
        0,0x10,0,0,0,0,0,0, 0,0x20,0,0,0,0,0,0, 0,0x10,0,0,0,0,0,0
    };
    assert(valid_header((void *)wire));
    struct pvcp_req_hdr *h = (void *)wire;
    assert(le32toh(h->seq) == 0x12345678);
    h->flags = htole64(1); assert(!valid_header(h)); h->flags = 0;
    h->n = 0; assert(!valid_header(h)); h->n = htole32(PVCP_MAX + 1); assert(!valid_header(h));
    h->n = htole32(PVCP_MAX); assert(valid_header(h));
    max_entries = 1024; h->n = htole32(1025); assert(!valid_header(h)); max_entries = PVCP_MAX;
    h->n = htole32(1);
    void *memory = mmap(NULL, 4 * PVCP_PAGE, PROT_READ | PROT_WRITE,
                        MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    assert(memory != MAP_FAILED);
    struct vm vm = {.cid = 1939, .nmap = 1, .maps = {{.gpa = 0, .len = 4 * PVCP_PAGE, .ptr = memory}}};
    assert(translate(&vm, 0, PVCP_PAGE) == memory);
    assert(translate(&vm, 3 * PVCP_PAGE, PVCP_PAGE) == (char *)memory + 3 * PVCP_PAGE);
    assert(!translate(&vm, 4 * PVCP_PAGE, PVCP_PAGE));
    assert(!translate(&vm, UINT64_MAX - 4095, PVCP_PAGE));
    assert(!translate(&vm, 0, UINT64_MAX));
    unsigned char *src = (unsigned char *)memory + PVCP_PAGE, *dst = src + PVCP_PAGE;
    for (unsigned i = 0; i < PVCP_PAGE; i++) src[i] = i ^ (i >> 8);
    logfile = tmpfile(); assert(logfile);
    struct wire_reply reply;
    assert(process_request(&vm, wire, &reply) == sizeof(reply.header));
    assert(!le16toh(reply.header.status) && le64toh(reply.header.bytes) == PVCP_PAGE);
    assert(!memcmp(src, dst, PVCP_PAGE));
    /* Simulate a previously drained failed WQ: no real WQ is ever opened. */
    dsa = true; dsa_broken = true;
    memset(dst, 0, PVCP_PAGE);
    assert(process_request(&vm, wire, &reply) == sizeof(reply.header));
    assert(!reply.header.status && le32toh(reply.header.fallback) == 1 && !reply.header.engine);
    assert(!memcmp(src, dst, PVCP_PAGE));
    dsa = false;
    test_status_two(&vm, wire);
    fclose(logfile); munmap(memory, 4 * PVCP_PAGE);

    assert(allocate_queue(&q, 1024, 2));
    struct batch *b = &q.batches[0]; b->count = 2;
    descriptor(&q.leaf[0], &q.completed[0], DSA_OPCODE_MEMMOVE, src, dst, PVCP_PAGE);
    assert(!(q.leaf[0].flags & IDXD_OP_FLAG_CC));
    assert(q.leaf[0].xfer_size == PVCP_PAGE);
    assert(batch_state(b, q.completed) == 0);
    b->done.r.status = DSA_COMP_SUCCESS; b->done.r.bytes_completed = 1;
    assert(batch_state(b, q.completed) == -1);
    b->done.r.bytes_completed = 2;
    assert(batch_state(b, q.completed) == 0);
    q.completed[0].r.status = DSA_COMP_SUCCESS;
    q.completed[1].r.status = DSA_COMP_SUCCESS;
    assert(batch_state(b, q.completed) == 1); /* success bytes_completed=0 */
    q.completed[0].r.bytes_completed = PVCP_PAGE;
    assert(batch_state(b, q.completed) == -1); /* must not mistake length for success */
    q.completed[0].r.bytes_completed = 0;
    q.completed[1].r.status = DSA_COMP_PAGE_FAULT_NOBOF;
    assert(batch_state(b, q.completed) == -1);
    q.completed[1].r.status = DSA_COMP_SUCCESS;
    b->done.r.status = DSA_COMP_BATCH_FAIL;
    assert(batch_state(b, q.completed) == -1);
    free_queue_storage(&q);
    test_batches(); test_validation(); test_dsa_population_gate();
    struct balloon_node node = {.free_pages = 12, .held_pages = UINT64_MAX - 2,
        .rule_pages = 3, .mode = TARGET_HEADROOM};
    assert(node_target(&node) == UINT64_MAX);
    assert(initial_sleep(1000000, 1000000000, UINT64_MAX) == 800000);
    assert(initial_sleep(1ULL << 30, 4ULL << 30, UINT64_MAX) == 200000000);
    assert(initial_sleep(1ULL << 30, 4ULL << 30, 1000) == 1000);
    assert(initial_sleep((uint64_t)PVCP_MAX * CHUNK, 1, 30000000000ULL) == 30000000000ULL);
    uint64_t start = now(CLOCK_MONOTONIC);
    sleep_ns(1000000);
    assert(now(CLOCK_MONOTONIC) - start >= 1000000);
    free(work.src); free(work.dst); free(work.ranges);
    puts("core: wire, map, NT copy, drained fallback, overlap equivalence, DSA split/refill/records, "
         "prefault before submission, headroom, sleep PASS");
    return 0;
}

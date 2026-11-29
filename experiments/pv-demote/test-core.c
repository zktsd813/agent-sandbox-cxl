/* Exercise real validation/completion code without opening a device. */
#define PVCOPY_TEST
#define DSA_SYSFS "/dev/null/no-idxd"
#define main daemon_main
#include "pvcopyd.c"
#undef main
#include <assert.h>

/* Replace only MOVDIR64B. Execute the data writes, including the completed
 * prefix/suffix, and publish the same parent/leaf records the daemon polls. */
static struct {
    unsigned status, faults, progress, singles, parents;
    bool reverse, timeout_parent;
    uint64_t next_src, next_dst;
    unsigned remaining;
} fake;

static void fake_leaf(struct dsa_hw_desc *d, bool fail)
{
    struct dsa_completion_record *r = (void *)(uintptr_t)d->completion_addr;
    unsigned n = fail ? fake.progress : d->xfer_size;
    unsigned off = fail && fake.reverse ? d->xfer_size-n : 0;
    if (d->opcode == DSA_OPCODE_MEMMOVE)
        memcpy((void *)(uintptr_t)(d->dst_addr+off), (void *)(uintptr_t)(d->src_addr+off), n);
    else if (d->opcode == DSA_OPCODE_MEMFILL) memset((void *)(uintptr_t)d->dst_addr, 0, n);
    if (fail) {
        fake.faults--;
        unsigned advance = fake.reverse ? 0 : n;
        fake.next_src = d->src_addr ? d->src_addr+advance : 0;
        fake.next_dst = d->dst_addr+advance;
        fake.remaining = d->xfer_size-n;
        r->bytes_completed = n;
        r->result = fake.reverse;
        r->fault_addr = fake.next_dst + (fake.reverse ? fake.remaining-1 : 0);
        r->status = fake.status;
    } else r->status = DSA_COMP_SUCCESS;
}
static void submit_desc(struct dsa_hw_desc *d)
{
    if (d->opcode != DSA_OPCODE_BATCH) {
        assert(d->src_addr == fake.next_src && d->dst_addr == fake.next_dst && d->xfer_size == fake.remaining);
        fake.singles++;
        fake_leaf(d, fake.faults != 0);
        return;
    }
    fake.parents++;
    struct dsa_completion_record *p = (void *)(uintptr_t)d->completion_addr;
    struct dsa_hw_desc *list = (void *)(uintptr_t)d->desc_list_addr;
    p->status = DSA_COMP_SUCCESS;
    for (unsigned j = 0; j < d->desc_count; j++) {
        if (fake.timeout_parent && j == 1) { p->status = 0; break; }
        bool fail = fake.faults && j == 1 && list[j].opcode != DSA_OPCODE_NOOP;
        if (fail && fake.status == DSA_COMP_BATCH_PAGE_FAULT) {
            p->fault_addr = (uintptr_t)&list[j];
            p->status = fake.status;
            fake.faults--;
            fake.next_src = list[j].src_addr; fake.next_dst = list[j].dst_addr;
            fake.remaining = list[j].xfer_size;
            break;
        }
        fake_leaf(&list[j], fail);
        if (fail) p->status = DSA_COMP_BATCH_FAIL;
        p->bytes_completed++;
    }
}

static void test_partial_copy(void)
{
    enum { len = 2 * PVCP_PAGE };
    unsigned char *mem = mmap(NULL, 4*len, PROT_READ|PROT_WRITE, MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    assert(mem != MAP_FAILED);
    for (unsigned i = 0; i < 2*len; i++) mem[i] = (i % 251)+1;
    assert(!mprotect(mem, 2*len, PROT_READ)); /* touching either source for write fails */
    struct vm a = {.cid=31, .generation=3, .id_json="\"A\"", .nmap=2,
        .maps={{.ptr=mem,.len=len,.backing="memfd"},
               {.ptr=mem+2*len,.len=len,.backing="memfd",.gpa=len,.node=1}}};
    struct vm b = {.cid=32, .generation=7, .id_json="\"B\"", .nmap=2,
        .maps={{.ptr=mem+len,.len=len,.backing="memfd"},
               {.ptr=mem+3*len,.len=len,.backing="memfd",.gpa=len,.node=1}}};
    void *src[] = {mem, mem+len}, *dst[] = {mem+2*len, mem+3*len};
    struct pvcp_entry e[] = {{.len=len},{.len=len}};
    q.fd = open("/dev/null", O_RDONLY); /* ordinary fd for the close/drain path */
    assert(q.fd >= 0 && allocate_queue(&q, 2, 1));
    wq = "/dev/null";
    logfile = tmpfile(); assert(logfile);
    dsa_broken = false;
    struct { unsigned status, faults, progress; bool reverse, fill; unsigned retries; bool fallback; } cases[] = {
        {DSA_COMP_PAGE_FAULT_NOBOF | DSA_COMP_STATUS_WRITE, 2, 117, false, false, 2, false},
        {DSA_COMP_PAGE_FAULT_IR, 1, 93, true, false, 1, false},
        {DSA_COMP_PAGE_FAULT_NOBOF, 1, len, false, false, 0, false},
        {DSA_COMP_PAGE_FAULT_NOBOF, 1, 51, false, true, 1, false},
        {DSA_COMP_BATCH_PAGE_FAULT, 1, 0, false, false, 1, false},
        {DSA_COMP_PAGE_FAULT_NOBOF, 10, 0, false, false, DSA_MAX_RETRIES, true},
        {DSA_COMP_BAD_OPCODE, 1, 0, false, false, 0, true},
        {0, 0, 0, false, false, 0, false}, /* next request still uses DSA */
    };
    for (unsigned k = 0; k < sizeof(cases)/sizeof(cases[0]); k++) {
        typeof(cases[0]) c = cases[k];
        fake = (typeof(fake)){.status=c.status,.faults=c.faults,.progress=c.progress,.reverse=c.reverse};
        src[1] = c.fill ? NULL : mem+len;
        memset(dst[0], 0xe7, 2*len);
        struct copy_owner aa = {.vm=&a,.seq=80}, bb = {.vm=&b,.seq=81};
        struct copy_owner *owners[] = {&aa,&bb};
        struct batch_stats stats = {0};
        uint64_t wait = 0;
        assert(run_dsa(src,dst,e,2,&wait,&stats,owners));
        assert(fake.parents == 1 && fake.singles == c.retries && bb.retries == c.retries);
        assert(wait && !aa.error && !aa.fallback && !bb.error && bb.fallback == c.fallback);
        assert(!memcmp(src[0],dst[0],len));
        if (c.fill) { for (unsigned i=0; i<len; i++) assert(!mem[3*len+i]); }
        else assert(!memcmp(src[1],dst[1],len));
        assert(!dsa_broken && !dsa_disables);
    }
    struct copy_owner aa = {.vm=&a}, bb = {.vm=&b};
    struct copy_owner *owners[] = {&aa,&bb};
    struct batch_stats stats = {0};
    uint64_t wait = 0;
    for (unsigned target = 0; target < 2; target++) {
        void *bad = target ? dst[1] : src[1];
        assert(!mprotect(bad, len, target ? PROT_READ : PROT_NONE));
        fake = (typeof(fake)){.status=DSA_COMP_PAGE_FAULT_NOBOF,.faults=1};
        assert(run_dsa(src,dst,e,2,&wait,&stats,owners));
        assert(bb.error == EFAULT && !aa.error && !bb.fallback && !fake.singles && !dsa_broken);
        bb.error = 0;
        assert(!mprotect(bad, len, target ? PROT_READ|PROT_WRITE : PROT_READ));
    }
    /* A stalled parent gets drained. Only the unfinished leaf needs the CPU. */
    uint64_t saved_timeout = timeout_ns;
    timeout_ns = 5000000;
    fake = (typeof(fake)){.timeout_parent=true};
    memset(dst[1],0,len);
    assert(run_dsa(src,dst,e,2,&wait,&stats,owners));
    assert(q.fd < 0 && !dsa_broken && !dsa_disables && !aa.fallback && bb.fallback && !memcmp(src[1],dst[1],len));
    timeout_ns = saved_timeout;
    q.fd = open("/dev/null", O_RDONLY);
    assert(q.fd >= 0 && allocate_queue(&q, 2, 1));
    fake = (typeof(fake)){.status=DSA_COMP_HW_ERR1,.faults=1};
    bb.fallback = false;
    assert(run_dsa(src,dst,e,2,&wait,&stats,owners));
    assert(q.fd < 0 && dsa_broken && dsa_disables == 1 && !aa.fallback && bb.fallback);
    assert(!run_dsa(src,dst,e,2,&wait,&stats,owners) && dsa_disables == 1);
    dsa_broken = false; dsa_disables = 0;
    wq = "/dev/null/missing-wq"; /* ENOTDIR is a configuration error, not device loss */
    assert(!run_dsa(src,dst,e,2,&wait,&stats,owners) && !dsa_broken);
    wq = "/nonexistent-pvcp-test-wq";
    assert(!run_dsa(src,dst,e,2,&wait,&stats,owners) && dsa_broken && dsa_disables == 1);
    char *line = NULL; size_t cap = 0;
    rewind(logfile);
    assert(getline(&line,&cap,logfile) > 0 && strstr(line,"\"leaf_status_raw\":131") &&
           strstr(line,"\"bytes_completed\":117") && strstr(line,"\"vm\":\"B\"") &&
           strstr(line,"\"generation\":7") && strstr(line,"\"fault_mapping\":{\"map\":1"));
    free(line); fclose(logfile); logfile = NULL;
    munmap(mem,4*len);
}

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
    assert(reap_batches(&queue) == -2 && queue.next_entry == 2048);
    queue.batches[1].done.r.bytes_completed = 1024;
    queue.completed[1024].r.status = DSA_COMP_PAGE_FAULT_NOBOF;
    assert(reap_batches(&queue) == -2 && queue.inflight == 2);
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
    /* Alignment of a partial DSA completion need not match a cache line. */
    unsigned char input[192], output[192];
    for (unsigned i=0; i<sizeof(input); i++) input[i]=(unsigned char)(i+1);
    for (unsigned off=0; off<64; off++) {
        memset(output,0x5a,sizeof(output));
        nt_copy(input+7,output+off,97);
        _mm_sfence();
        assert(!memcmp(input+7,output+off,97) && output[off+97]==0x5a);
        nt_copy(NULL,output+off,3);
        _mm_sfence();
        assert(!output[off] && !output[off+1] && !output[off+2] && output[off+3]==input[10]);
    }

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
    test_batches(); test_validation(); test_dsa_population_gate(); test_partial_copy();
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
         "partial retries, request isolation, WQ faults, prefault before submission, headroom, sleep PASS");
    return 0;
}

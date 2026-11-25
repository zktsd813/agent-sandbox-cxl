/* Exercise real validation/completion code without opening a device. */
#define main daemon_main
#include "pvcopyd.c"
#undef main
#include <assert.h>

int main(void)
{
    _Alignas(8) unsigned char wire[48] = {
        0x50,0x43,0x56,0x50, 1,0, 1,0, 0x78,0x56,0x34,0x12, 1,0,0,0,
        0,0,0,0,0,0,0,0,
        0,0x10,0,0,0,0,0,0, 0,0x20,0,0,0,0,0,0, 0,0x10,0,0,0,0,0,0
    };
    assert(valid_header((void *)wire));
    struct pvcp_req_hdr *h = (void *)wire;
    assert(le32toh(h->seq) == 0x12345678);
    h->flags = htole64(1); assert(!valid_header(h)); h->flags = 0;
    h->n = 0; assert(!valid_header(h)); h->n = htole32(1025); assert(!valid_header(h));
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
    struct pvcp_resp reply = process_request(&vm, wire);
    assert(!le16toh(reply.status) && le64toh(reply.bytes) == PVCP_PAGE);
    assert(!memcmp(src, dst, PVCP_PAGE));
    /* Simulate a previously drained failed WQ: no real WQ is ever opened. */
    dsa = true; dsa_broken = true;
    memset(dst, 0, PVCP_PAGE);
    reply = process_request(&vm, wire);
    assert(!reply.status && le32toh(reply.fallback) == 1 && !reply.engine);
    assert(!memcmp(src, dst, PVCP_PAGE));
    fclose(logfile); munmap(memory, 4 * PVCP_PAGE);

    memset(&q, 0, sizeof(q)); q.fd = -1;
    descriptor(&q.leaf[0], &q.completed[0], DSA_OPCODE_MEMMOVE, src, dst, PVCP_PAGE);
    assert(!(q.leaf[0].flags & IDXD_OP_FLAG_CC));
    assert(q.leaf[0].xfer_size == PVCP_PAGE);
    assert(batch_state(&q, 2) == 0);
    q.done.r.status = DSA_COMP_SUCCESS; q.done.r.descs_completed = 1;
    assert(batch_state(&q, 2) == -1);
    q.done.r.descs_completed = 2;
    assert(batch_state(&q, 2) == 0);
    q.completed[0].r.status = DSA_COMP_SUCCESS;
    q.completed[1].r.status = DSA_COMP_SUCCESS;
    assert(batch_state(&q, 2) == 1); /* success bytes_completed=0 */
    q.completed[0].r.bytes_completed = PVCP_PAGE;
    assert(batch_state(&q, 2) == -1); /* must not mistake length for success */
    q.completed[0].r.bytes_completed = 0;
    q.completed[1].r.status = DSA_COMP_PAGE_FAULT_NOBOF;
    assert(batch_state(&q, 2) == -1);
    q.completed[1].r.status = DSA_COMP_SUCCESS;
    q.done.r.status = DSA_COMP_BATCH_FAIL;
    assert(batch_state(&q, 2) == -1);
    assert(initial_sleep(1000000, 1000000000, UINT64_MAX) == 800000);
    assert(initial_sleep(1ULL << 30, 4ULL << 30, UINT64_MAX) == 200000000);
    assert(initial_sleep(1ULL << 30, 4ULL << 30, 1000) == 1000);
    uint64_t start = now(CLOCK_MONOTONIC);
    sleep_ns(1000000);
    assert(now(CLOCK_MONOTONIC) - start >= 1000000);
    puts("core: wire, map, NT copy, drained fallback, DSA records, sleep timing PASS");
    return 0;
}

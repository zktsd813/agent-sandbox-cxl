/* Root in the disposable guest only. No /dev/mem: own resident, mlocked pages
 * are translated through /proc/self/pagemap and checked after the host reply. */
#define _GNU_SOURCE
#include "pvcp.h"
#include <endian.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <linux/vm_sockets.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>

static void fail(const char *what) { perror(what); exit(1); }
static void transfer(int fd, void *data, size_t len, int writing)
{
    while (len) {
        ssize_t n = writing ? write(fd, data, len) : read(fd, data, len);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) fail("protocol IO");
        data = (char *)data + n; len -= n;
    }
}
static uint64_t gpa(void *page)
{
    int fd = open("/proc/self/pagemap", O_RDONLY);
    uint64_t entry;
    if (fd < 0 || pread(fd, &entry, 8, (uintptr_t)page / PVCP_PAGE * 8) != 8) fail("pagemap");
    close(fd);
    uint64_t pfn = entry & ((1ULL << 55) - 1);
    if (!(entry & (1ULL << 63)) || !pfn) { errno = EPERM; fail("resident PFN (guest root required)"); }
    return pfn * PVCP_PAGE;
}
static void *page_on_node(unsigned node)
{
    void *page = mmap(NULL, PVCP_PAGE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (page == MAP_FAILED) fail("mmap");
    unsigned long mask = 1UL << node;
    /* MPOL_BIND=2; bind before touching, so the test crosses the two backends. */
    if (syscall(SYS_mbind, page, PVCP_PAGE, 2, &mask, 8 * sizeof(mask), 0)) fail("mbind guest node");
    memset(page, 0, PVCP_PAGE);
    if (mlock(page, PVCP_PAGE)) fail("mlock");
    return page;
}
int main(int argc, char **argv)
{
    if (argc != 2 || (strcmp(argv[1], "vsock") && strcmp(argv[1], "serial"))) {
        fprintf(stderr, "guest-copy vsock|serial\n"); return 2;
    }
    unsigned char *src = page_on_node(0), *dst = page_on_node(1);
    for (unsigned i = 0; i < PVCP_PAGE; i++) src[i] = (i * 37u + (i >> 7)) ^ 0xa7;
    uint64_t sgpa = gpa(src), dgpa = gpa(dst);
    printf("PVCP_PAGES src=%#" PRIx64 " dst=%#" PRIx64 "\n", sgpa, dgpa); fflush(stdout);
    int fd;
    if (!strcmp(argv[1], "vsock")) {
        struct sockaddr_vm a = {.svm_family = AF_VSOCK, .svm_cid = 2, .svm_port = 9407};
        fd = socket(AF_VSOCK, SOCK_STREAM, 0);
        if (fd < 0 || connect(fd, (void *)&a, sizeof(a))) fail("AF_VSOCK");
    } else {
        /* Host bridges this raw virtio-serial byte stream to AF_UNIX. The
         * request and response bytes are identical to the vsock transport. */
        fd = open("/dev/vport0p1", O_RDWR);
        if (fd < 0) fail("virtio serial");
    }
    for (unsigned seq = 1; seq <= 3; seq++) {
        for (unsigned i = 0; i < PVCP_PAGE; i++) src[i] ^= seq;
        memset(dst, 0x51, PVCP_PAGE);
        __sync_synchronize();
        struct pvcp_req_hdr h = {.magic = htole32(PVCP_MAGIC), .version = htole16(1),
            .op = htole16(1), .seq = htole32(seq), .n = htole32(1)};
        struct pvcp_entry e = {htole64(sgpa), htole64(dgpa), htole64(PVCP_PAGE)};
        transfer(fd, &h, sizeof(h), 1); transfer(fd, &e, sizeof(e), 1);
        struct pvcp_resp r;
        transfer(fd, &r, sizeof(r), 0);
        __sync_synchronize();
        if (le32toh(r.magic) != PVCP_MAGIC || le16toh(r.version) != 1 || le16toh(r.status) ||
            le32toh(r.seq) != seq || le32toh(r.n_done) != 1 || le64toh(r.bytes) != PVCP_PAGE ||
            memcmp(src, dst, PVCP_PAGE)) {
            fprintf(stderr, "PVCP_FAIL seq=%u status=%u\n", seq, le16toh(r.status)); return 1;
        }
        printf("PVCP_OK seq=%u bytes=%u engine=%u fallback=%u\n", seq, PVCP_PAGE,
               le32toh(r.engine), le32toh(r.fallback)); fflush(stdout);
    }
    close(fd);
    return 0;
}

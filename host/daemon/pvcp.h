#ifndef PVCP_H
#define PVCP_H
#include <stdint.h>
#define PVCP_MAGIC 0x50564350u
#define PVCP_VERSION 1
/* Protocol v1 has no fixed entry count in its wire layout. Daemon policy may
 * lower this ceiling at runtime; clients using the old 1024 limit still work. */
#define PVCP_MAX 65536
#define PVCP_PAGE 4096
#define PVCP_MAX_NODES 8
#define PVCP_SYNC_F_RETURN 1ull
enum pvcp_op { PVCP_COPY = 1, PVCP_DISCARD = 2, PVCP_SYNC = 3 };
struct pvcp_req_hdr {
    uint32_t magic;
    uint16_t version, op;
    uint32_t seq, n;
    uint64_t flags;
};
struct pvcp_entry { uint64_t src_gpa, dst_gpa, len; };
struct pvcp_sync_node { uint64_t free_pages, held_pages, total_pages; };
struct pvcp_sync_target { uint64_t target_pages, flags, returned_pages_host_view; };
struct pvcp_resp {
    uint32_t magic;
    uint16_t version, status;
    uint32_t seq, n_done, engine, fallback;
    uint64_t host_wall_ns, host_cpu_ns, bytes;
};
_Static_assert(sizeof(struct pvcp_req_hdr) == 24, "request ABI");
_Static_assert(sizeof(struct pvcp_entry) == 24, "entry ABI");
_Static_assert(sizeof(struct pvcp_sync_node) == 24, "sync entry ABI");
_Static_assert(sizeof(struct pvcp_sync_target) == 24, "sync reply entry ABI");
_Static_assert(sizeof(struct pvcp_resp) == 48, "response ABI");
#endif

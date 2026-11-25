#ifndef PVCP_H
#define PVCP_H
#include <stdint.h>
#define PVCP_MAGIC 0x50564350u
#define PVCP_VERSION 1
#define PVCP_MAX 1024
#define PVCP_PAGE 4096
struct pvcp_req_hdr {
    uint32_t magic;
    uint16_t version, op;
    uint32_t seq, n;
    uint64_t flags;
};
struct pvcp_entry { uint64_t src_gpa, dst_gpa, len; };
struct pvcp_resp {
    uint32_t magic;
    uint16_t version, status;
    uint32_t seq, n_done, engine, fallback;
    uint64_t host_wall_ns, host_cpu_ns, bytes;
};
_Static_assert(sizeof(struct pvcp_req_hdr) == 24, "request ABI");
_Static_assert(sizeof(struct pvcp_entry) == 24, "entry ABI");
_Static_assert(sizeof(struct pvcp_resp) == 48, "response ABI");
#endif

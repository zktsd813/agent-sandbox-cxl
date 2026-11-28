#ifndef PVCOPY_CORE_H
#define PVCOPY_CORE_H
#include <stdbool.h>
#include <stdio.h>
#include <sys/types.h>
/* The guest header uses C11 assertions; preserve it verbatim for both callers. */
#ifdef __cplusplus
#define _Static_assert static_assert
#endif
#include "pvcp.h"
#ifdef __cplusplus
#undef _Static_assert
#endif

#ifdef __cplusplus
extern "C" {
#endif

#define MAX_MAPS 128
#define CHUNK (2u * 1024 * 1024)
struct mapping {
    uint64_t gpa, len, offset;
    dev_t dev;
    ino_t inode;
    int fd;
    unsigned first_map;
    void *ptr;
    int node;
    const char *backing;
};
enum target_mode { TARGET_NONE, TARGET_SET, TARGET_HEADROOM };
struct balloon_node {
    uint64_t free_pages, held_pages, total_pages, rule_pages;
    enum target_mode mode;
};
struct vm {
    uint32_t cid;
    const char *id_json;
    uint64_t generation;
    unsigned nmap, nnodes;
    struct mapping maps[MAX_MAPS];
    struct balloon_node nodes[PVCP_MAX_NODES];
};
struct interval { uint64_t start, end; int fd; };
struct range_result {
    unsigned calls, done;
    uint64_t bytes, start, ns;
    int error;
};
enum range_action { POPULATE_WRITE, POPULATE_READ, PUNCH };
struct batch_stats { unsigned batches, max_inflight_batches; };
/* One per request/slice. A hardware batch may contain leaves from several. */
struct copy_owner {
    const struct vm *vm;
    unsigned seq, retries;
    bool fallback;
    int error;
};

const char *mapping_backing(int fd, bool dax);
bool valid_header(const struct pvcp_req_hdr *h);
struct mapping *map_for(struct vm *vm, uint64_t gpa, uint64_t len);
bool validate_ranges(struct vm *vm, unsigned op, const struct pvcp_entry *entries,
                     unsigned n, uint64_t *bytes);
uint64_t node_target(const struct balloon_node *node);
void sync_nodes(struct vm *vm, const struct pvcp_sync_node *entries,
                struct pvcp_sync_target *targets, unsigned n);
struct range_result apply_sorted_ranges(enum range_action action, const struct interval *ranges, unsigned n);
void fleet_engine_open(const char *wq_path, FILE *log);
unsigned fleet_dsa_disables(void);
void fleet_engine_close(void);
unsigned fleet_batch_size(void);
bool fleet_copy(void **src, void **dst, const struct pvcp_entry *entries, unsigned n,
                uint64_t *wait_ns, struct batch_stats *stats, struct copy_owner **owners);

#ifdef __cplusplus
}
#endif
#endif

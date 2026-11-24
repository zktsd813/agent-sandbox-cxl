/* Fixed-width native/compat ABI; all times are sums over repetitions. */
#ifndef WBINVD_BENCH_H
#define WBINVD_BENCH_H
#include <linux/types.h>
#include <linux/ioctl.h>

#define WBINVD_BENCH_CPUS 128
#define WBINVD_BENCH_MAX_REPEATS 1000
#define WBINVD_BENCH_CONCURRENT 0
#define WBINVD_BENCH_SERIAL 1

struct wbinvd_bench_request {
    __u64 mask[2];
    __u32 mode;
    __u32 repeats;
    __u64 total_ns;
    __u64 cpu_ns[WBINVD_BENCH_CPUS];
};

#define WBINVD_BENCH_RUN _IOWR('W', 0, struct wbinvd_bench_request)
#endif

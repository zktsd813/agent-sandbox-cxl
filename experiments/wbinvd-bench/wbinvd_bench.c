// SPDX-License-Identifier: GPL-2.0
#include <linux/capability.h>
#include <linux/compat.h>
#include <linux/cpu.h>
#include <linux/ktime.h>
#include <linux/miscdevice.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/slab.h>
#include <linux/smp.h>
#include <linux/uaccess.h>
#include <asm/special_insns.h>
#include "wbinvd_bench.h"

static DEFINE_MUTEX(bench_lock);

static void bench_cpu(void *data)
{
    struct wbinvd_bench_request *req = data;
    unsigned int cpu = smp_processor_id();
    u64 start = ktime_get_ns();

    wbinvd();
    req->cpu_ns[cpu] += ktime_get_ns() - start;
}

static long bench_ioctl(struct file *file, unsigned int cmd, unsigned long arg)
{
    struct wbinvd_bench_request *req;
    cpumask_var_t mask;
    unsigned int cpu, rep;
    u64 start;
    int ret = 0;

    if (cmd != WBINVD_BENCH_RUN)
        return -ENOTTY;
    if (!capable(CAP_SYS_RAWIO))
        return -EPERM;
    req = memdup_user((void __user *)arg, sizeof(*req));
    if (IS_ERR(req))
        return PTR_ERR(req);
    if (req->mode > WBINVD_BENCH_SERIAL || !req->repeats ||
        req->repeats > WBINVD_BENCH_MAX_REPEATS ||
        !(req->mask[0] | req->mask[1])) {
        ret = -EINVAL;
        goto free_req;
    }
    if (!zalloc_cpumask_var(&mask, GFP_KERNEL)) {
        ret = -ENOMEM;
        goto free_req;
    }
    cpus_read_lock();
    for (cpu = 0; cpu < WBINVD_BENCH_CPUS; cpu++) {
        if (!(req->mask[cpu / 64] & (1ULL << (cpu % 64))))
            continue;
        if (cpu >= nr_cpu_ids || !cpu_online(cpu) || cpu_to_node(cpu) != 0) {
            ret = -EINVAL;
            goto unlock_cpus;
        }
        cpumask_set_cpu(cpu, mask);
    }
    ret = mutex_lock_interruptible(&bench_lock);
    if (ret)
        goto unlock_cpus;
    memset(req->cpu_ns, 0, sizeof(req->cpu_ns));
    start = ktime_get_ns();
    for (rep = 0; rep < req->repeats; rep++) {
        if (req->mode == WBINVD_BENCH_CONCURRENT) {
            on_each_cpu_mask(mask, bench_cpu, req, 1);
        } else {
            for_each_cpu(cpu, mask) {
                ret = smp_call_function_single(cpu, bench_cpu, req, 1);
                if (ret)
                    goto done;
            }
        }
    }
done:
    req->total_ns = ktime_get_ns() - start;
    mutex_unlock(&bench_lock);
unlock_cpus:
    cpus_read_unlock();
    free_cpumask_var(mask);
    if (!ret && copy_to_user((void __user *)arg, req, sizeof(*req)))
        ret = -EFAULT;
free_req:
    kfree(req);
    return ret;
}

static const struct file_operations bench_fops = {
    .owner = THIS_MODULE,
    .unlocked_ioctl = bench_ioctl,
    .compat_ioctl = compat_ptr_ioctl,
    .llseek = no_llseek,
};

static struct miscdevice bench_device = {
    .minor = MISC_DYNAMIC_MINOR,
    .name = "wbinvd_bench",
    .fops = &bench_fops,
    .mode = 0600,
};

static int __init bench_init(void)
{
    return misc_register(&bench_device);
}

static void __exit bench_exit(void)
{
    misc_deregister(&bench_device);
}

module_init(bench_init);
module_exit(bench_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("NUMA0-only synchronous WBINVD timing benchmark");

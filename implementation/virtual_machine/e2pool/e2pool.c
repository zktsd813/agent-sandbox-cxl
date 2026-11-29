// SPDX-License-Identifier: GPL-2.0
/* 4 KiB data-file faults. The operator dedicates one contiguous device-dax
 * window to this module; metadata and EPT extents must be outside it. */
#include <linux/bitmap.h>
#include <linux/completion.h>
#include <linux/dmaengine.h>
#include <linux/dma-mapping.h>
#include <linux/falloc.h>
#include <linux/file.h>
#include <linux/fs.h>
#include <linux/memremap.h>
#include <linux/miscdevice.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/pfn_t.h>
#include <linux/shmem_fs.h>
#include <linux/slab.h>
#include <linux/uaccess.h>
#include <linux/xxhash.h>
#include <asm/cacheflush.h>

static unsigned long base, bytes, first, count;
/* PCI BDF of the operator's NUMA 0 idxd, with one kernel WQ. */
static char *scrub_device;
module_param(scrub_device, charp, 0400);
static bool lock_stats;
module_param(lock_stats, bool, 0400);
module_param(base, ulong, 0400);  /* physical byte address */
module_param(bytes, ulong, 0400);
module_param(first, ulong, 0400); /* initially local slot interval, in pages */
module_param(count, ulong, 0400);

#define NONE U32_MAX
#define MAX_PAGES (16U << 18)
#define CREATE _IOW('E', 1, __u64[3]) /* pages, first node0 page, node0 pages */
#define PRECOPY _IO('E', 2) /* node0-relative guest bitmap; returns packed copy page count */
#define FINISH  _IO('E', 3) /* dense KVM/device bitmap; revoke aliases, prepare final copy */
struct transfer { __u64 slots, changed; }; /* dense slot table + logical-page bitmap */
#define TABLE   _IO('E', 20)
#define IMPORT  _IO('E', 21)
#define DETACH  _IO('E', 5)
#define HOST_DIRTY _IO('E', 18) /* accumulated daemon destinations, dense file order */
#define ARM_DIRTY _IO('E', 19) /* first harvest before the running precopy */
#define WRITEBACK _IO('E', 25) /* flush the current harvest and retain the peer's union */
#define ACQUIRE _IO('E', 26) /* invalidate claimed homes before allowing guest faults */
#define REVOKE _IO('E', 23) /* before the final dirty-log harvest */
#define COPY_DONE _IO('E', 22) /* all staged writes have completed */
#define PROMOTE _IO('E', 7) /* node0 chunk, in dense file chunks */
#define PROMOTE_CHECK _IO('E', 12) /* stopped copy and compare */
#define STANDBY _IO('E', 8) /* dispose of disposable destination boot */
#define RESERVE _IO('E', 11) /* reserve remaining node0 worst-case homes */
#define POOL_SAMPLE _IOR('E', 51, __u64[3])
#define LEND_FREE _IOWR('E', 52, __u32[3])
#define TAKE_FREE _IOW('E', 53, __u32[3])
#define FREE_PAGES _IOR('E', 10, __u64) /* host-wide unreserved slots */
#define LOCK_STATS _IOR('E', 13, __u64[3]) /* calls, contended calls, wait ns */
#define USAGE   _IOR('E', 9, __u64[5])
#define AUDIT_SOURCE _IO('E', 15)
#define AUDIT_EXPECT _IOW('E', 16, __u64[2])
struct handoff_audit {
	u64 source_node0, home[2], pages[2];
	u64 stale_precopy, first_stale, extra_nonzero, first_extra;
};
#define AUDIT_READ _IOR('E', 17, struct handoff_audit)

static DEFINE_MUTEX(pool_lock);
static unsigned long *available, *busy, *virgin;
static struct dma_chan *scrub_chan;
static DEFINE_MUTEX(submit_lock); /* idxd assigns channel cookies under caller serialization */
static struct page *zero_source;
static dma_addr_t zero_dma;
static atomic64_t dma_pages, cpu_pages;
#define SCRUB_STATS _IOR('E', 14, __u64[2]) /* returned slots only */
/* Keep a reference to each device backing the verified contiguous HPA range. */
static struct dev_pagemap *pgmaps[64];
static unsigned int nr_pgmaps;

static void put_maps(void)
{
	while (nr_pgmaps)
		put_dev_pagemap(pgmaps[--nr_pgmaps]);
}
static u32 capacity, cursor, free_pages_count, reserved;
struct ram {
	struct mutex lock;
	u32 pages, n0, n0pages, reservation;
	u32 *slot;
	struct page **dram;
	unsigned long *local_chunks;
	/* local_dirty selects DRAM for recopy. cached selects homes for WB.
	 * changed also includes zero/reassigned homes for peer invalidation. */
	unsigned long *local_dirty, *cached, *changed;
	u32 *plan, plan_count, dram_count;
	bool copying, sealed;
	bool frozen, copied, stopped;
	bool auditing, claimed, import_failed;
	struct handoff_audit audit;
	u64 expected[2];
	u64 returned, scrub_ns, lock_calls, contended, wait_ns;
};

static bool node0(struct ram *r, u32 i)
{
	return i >= r->n0 && i - r->n0 < r->n0pages;
}
static void *address(u32 s)
{
	return __va(base + ((unsigned long)s << PAGE_SHIFT));
}
/* idxd on these 6.6 kernels exposes MEMMOVE through DMAengine. One fully
 * mapped, read-only 2 MiB zero source serves every VM. A dedicated kernel WQ
 * shares the device engines with the fleet user WQ; completion is an IRQ. */
static bool scrub_channel(struct dma_chan *chan, void *unused)
{
	struct device *dev = dmaengine_get_dma_device(chan);

	return dev->driver && !strcmp(dev->driver->name, "idxd") &&
		dev_to_node(dev) == 0 && !strcmp(dev_name(dev), scrub_device);
}

static void start_scrub(void)
{
	dma_cap_mask_t mask;
	struct device *dev;

	if (!scrub_device || !*scrub_device)
		return;
	dma_cap_zero(mask);
	dma_cap_set(DMA_MEMCPY, mask);
	scrub_chan = dma_request_channel(mask, scrub_channel, NULL);
	if (!scrub_chan)
		goto fallback;
	dev = dmaengine_get_dma_device(scrub_chan);
	zero_source = alloc_pages_node(0, GFP_KERNEL | __GFP_THISNODE | __GFP_ZERO | __GFP_NORETRY |
				       __GFP_NOWARN, get_order(SZ_2M));
	if (zero_source) {
		zero_dma = dma_map_page(dev, zero_source, 0, SZ_2M, DMA_TO_DEVICE);
		if (!dma_mapping_error(dev, zero_dma))
			return;
		__free_pages(zero_source, get_order(SZ_2M));
	}
	dma_release_channel(scrub_chan);
	scrub_chan = NULL;
fallback:
	pr_info("e2pool: CPU scrub fallback for %s\n", scrub_device);
}

static void stop_scrub(void)
{
	if (!scrub_chan)
		return;
	dma_unmap_page(dmaengine_get_dma_device(scrub_chan), zero_dma, SZ_2M, DMA_TO_DEVICE);
	__free_pages(zero_source, get_order(SZ_2M));
	dma_release_channel(scrub_chan);
}

struct scrub_request {
	struct completion done;
	enum dmaengine_tx_result result;
};
static void scrub_done(void *data, const struct dmaengine_result *result)
{
	struct scrub_request *req = data;

	req->result = result->result;
	complete(&req->done);
}

static bool dma_zero(u32 slot, size_t len)
{
	struct dma_async_tx_descriptor *tx;
	struct scrub_request req;
	struct device *dev;
	dma_addr_t dst;
	dma_cookie_t cookie;
	bool ok = false;

	if (!scrub_chan)
		return false;
	dev = dmaengine_get_dma_device(scrub_chan);
	/* These PFNs are cacheable system memory with a dev_pagemap reference,
	 * accessed by the local coherent idxd. Use its normal RAM IOMMU mapping. */
	dst = dma_map_page(dev, pfn_to_page(PHYS_PFN(base) + slot), 0, len, DMA_FROM_DEVICE);
	if (dma_mapping_error(dev, dst))
		return false;
	tx = dmaengine_prep_dma_memcpy(scrub_chan, dst, zero_dma, len,
				       DMA_PREP_INTERRUPT | DMA_CTRL_ACK);
	if (tx) {
		init_completion(&req.done);
		tx->callback_result = scrub_done;
		tx->callback_param = &req;
		mutex_lock(&submit_lock);
		cookie = dmaengine_submit(tx);
		mutex_unlock(&submit_lock);
		if (!dma_submit_error(cookie)) {
			dma_async_issue_pending(scrub_chan);
			/* Never publish or CPU-retry an in-flight DMA write. */
			wait_for_completion(&req.done);
			ok = req.result == DMA_TRANS_NOERROR;
		}
	}
	dma_unmap_page(dev, dst, len, DMA_FROM_DEVICE);
	return ok;
}

static bool scrub_slots(u32 slot, u32 nr)
{
	size_t len = (size_t)nr << PAGE_SHIFT;
	bool dma = dma_zero(slot, len);

	if (!dma) {
		unsigned long *p = address(slot);
		size_t i;
		for (i = 0; i < len/sizeof(*p); i++)
			asm volatile("movnti %1,%0" : "=m"(p[i]) : "r"(0UL));
		asm volatile("sfence" ::: "memory");
	}
	/* idxd CC=0 is only a placement hint. Write back and invalidate every
	 * local CPU line, with the x86 helper's fences, before advertising zero.
	 * The peer invalidates on IMPORT and cannot write these local slots. */
	clflush_cache_range(address(slot), len);
	return dma;
}

/* Per-file counters for home allocation/return. The VM lock (or last file
 * release) serializes writers. The normal path has no per-fault clock read. */
static void lock_home(struct ram *r)
{
	u64 start;
	if (!lock_stats) {
		mutex_lock(&pool_lock);
		return;
	}
	r->lock_calls++;
	if (mutex_trylock(&pool_lock))
		return;
	start = ktime_get_ns();
	mutex_lock(&pool_lock);
	r->contended++;
	r->wait_ns += ktime_get_ns() - start;
}
static int allocate(struct ram *r, u32 i, bool overwrite)
{
	unsigned long s;
	bool first_use;
	if (r->slot[i] != NONE)
		return 0;
	lock_home(r);
	if (free_pages_count <= reserved && !(node0(r,i) && r->reservation)) {
		mutex_unlock(&pool_lock);
		return -ENOSPC;
	}
	s = find_next_bit_wrap(available, capacity, cursor);
	if (s >= capacity) {
		mutex_unlock(&pool_lock);
		return -ENOSPC;
	}
	__clear_bit(s, available);
	__set_bit(s, busy);
	first_use = test_bit(s, virgin);
	__clear_bit(s, virgin);
	free_pages_count--;
	if (node0(r,i) && r->reservation) {
		r->reservation--;
		reserved--;
	}
	cursor = (s + 1) % capacity;
	mutex_unlock(&pool_lock);
	/* Initial free slots may contain bytes left by an earlier lab run. */
	if (first_use && !overwrite)
		scrub_slots(s, 1);
	r->slot[i] = s;
	__set_bit(i, r->changed);
	return 0;
}
/* All aliases and EPT mappings for this range have been invalidated.
 * The slots remain busy through the DMA completion, cache flush and fence.
 * VM locks serialize same-file requests; other VMs can submit concurrently. */
static void give_back(struct ram *r, u32 begin, u32 end)
{
	u32 i = begin;

	while (i < end) {
		u32 slot = r->slot[i], nr = 1;
		u64 start;

		if (slot == NONE) {
			i++;
			continue;
		}
		while (nr < end - i && nr < capacity - slot && nr < SZ_2M / PAGE_SIZE &&
		       r->slot[i + nr] == slot + nr)
			nr++;
		start = ktime_get_ns();
		if (scrub_slots(slot, nr))
			atomic64_add(nr, &dma_pages);
		else
			atomic64_add(nr, &cpu_pages);
		r->scrub_ns += ktime_get_ns() - start;
		r->returned += nr;
		memset(r->slot + i, 0xff, nr * sizeof(*r->slot));
		bitmap_clear(r->changed, i, nr);
		bitmap_clear(r->cached, i, nr);
		lock_home(r);
		bitmap_clear(busy, slot, nr);
		bitmap_set(available, slot, nr);
		cursor = slot;
		free_pages_count += nr;
		mutex_unlock(&pool_lock);
		i += nr;
	}
}
static vm_fault_t ram_fault(struct vm_fault *vmf)
{
	struct ram *r = vmf->vma->vm_file->private_data;
	unsigned long i = vmf->pgoff;
	vm_fault_t ret = VM_FAULT_SIGBUS;
	mutex_lock(&r->lock);
	/* Only the drained copy daemon maps these packed apertures. Their
	 * offsets never overlap a guest alias or a KVM memslot. */
	if (i >= r->pages) {
		unsigned long j = i - r->pages;
		bool dst = j >= r->n0pages;
		if (dst) j -= r->n0pages;
		if (!r->copying || j >= r->plan_count || r->frozen)
			goto out;
		i = r->plan[j];
		if (dst) {
			pfn_t pfn = phys_to_pfn_t(base + ((unsigned long)r->slot[i] << PAGE_SHIFT),
						 PFN_DEV | PFN_MAP);
			ret = vmf_insert_mixed(vmf->vma, vmf->address, pfn);
		} else {
			ret = vmf_insert_page(vmf->vma, vmf->address, r->dram[i-r->n0]);
		}
		goto out;
	}
	if (r->frozen || r->stopped)
		goto out;
	if (node0(r, i) && test_bit((i-r->n0)/512, r->local_chunks)) {
		struct page **p = &r->dram[i-r->n0];
		if (!*p) {
			*p = alloc_page(GFP_KERNEL | __GFP_ZERO);
			if (*p) r->dram_count++;
		}
		ret = *p ? vmf_insert_page(vmf->vma, vmf->address, *p) : VM_FAULT_OOM;
	} else if (!allocate(r, i, false)) {
		pfn_t pfn = phys_to_pfn_t(base + ((unsigned long)r->slot[i] << PAGE_SHIFT),
					  PFN_DEV | PFN_MAP);
		ret = vmf_insert_mixed(vmf->vma, vmf->address, pfn);
	}
out:
	mutex_unlock(&r->lock);
	return ret;
}
static const struct vm_operations_struct vmops = { .fault = ram_fault };
static int ram_mmap(struct file *f, struct vm_area_struct *vma)
{
	struct ram *r = f->private_data;
	unsigned long start = vma->vm_pgoff, limit = r->pages;
	if (start >= limit) {
		unsigned long off = start - limit;
		bool dst = off >= r->n0pages;
		if (!dst && (vma->vm_flags & VM_WRITE)) return -EINVAL;
		if (!dst) vm_flags_clear(vma, VM_MAYWRITE);
		limit += (dst ? r->n0pages : 0) + READ_ONCE(r->plan_count);
	}
	if (!(vma->vm_flags & VM_SHARED) || start >= limit || vma_pages(vma) > limit - start)
		return -EINVAL;
	vm_flags_set(vma, VM_MIXEDMAP | VM_DONTEXPAND | VM_DONTDUMP | VM_NOHUGEPAGE);
	vma->vm_ops = &vmops;
	return 0;
}
static long punch(struct file *f, int mode, loff_t off, loff_t len)
{
	struct ram *r = f->private_data;
	unsigned long i, end;
	if (mode != (FALLOC_FL_PUNCH_HOLE | FALLOC_FL_KEEP_SIZE))
		return -EOPNOTSUPP;
	if (off < 0 || len <= 0 || (off | len) & (PAGE_SIZE-1) ||
	    off > i_size_read(file_inode(f)) - len)
		return -EINVAL;
	i = off >> PAGE_SHIFT;
	end = (off + len) >> PAGE_SHIFT;
	if (i < r->n0+r->n0pages && end > r->n0)
		return -EINVAL;
	mutex_lock(&r->lock);
	if (r->frozen || r->stopped) {
		mutex_unlock(&r->lock);
		return -EBUSY;
	}
	/* Notifies KVM as well as unmapping every alias of this logical inode.
	 * The caller holds the balloon pages and serializes COPY and DISCARD. */
	unmap_mapping_range(f->f_mapping, off, len, 1);
	give_back(r, i, end);
	mutex_unlock(&r->lock);
	return 0;
}
static void drop_dram(struct ram *r)
{
	u32 i;
	for (i = 0; i < r->n0pages; i++)
		if (r->dram[i]) {
			put_page(r->dram[i]);
			r->dram[i] = NULL;
		}
	r->dram_count = 0;
}
/* The daemon reports before unregister ACK. PML and the FC device ledger
 * are harvested at arm and after pause. Classify by the physical backing
 * while holding the same lock that changes it during promotion. */
static int note_writes(struct ram *r, unsigned long arg)
{
	unsigned long *bits, i;

	bits = vmemdup_user((void __user *)arg, BITS_TO_LONGS(r->pages) * sizeof(*bits));
	if (IS_ERR(bits)) return PTR_ERR(bits);
	for_each_set_bit(i, bits, r->pages) {
		if (node0(r, i) && test_bit((i-r->n0)/512, r->local_chunks))
			__set_bit(i-r->n0, r->local_dirty);
		else if (r->slot[i] != NONE)
			__set_bit(i, r->cached);
	}
	kvfree(bits);
	return 0;
}

/* Build the two packed VMAs in matching order. Guest execution can overlap
 * PRECOPY. Every write since ARM is harvested again at the stopped fence. */
static int plan_copy(struct ram *r, unsigned long arg, bool final)
{
	unsigned long *selected = NULL, j;
	u32 count = 0;
	int ret = 0;

	if (final) {
		ret = note_writes(r, arg);
		if (ret) return ret;
	} else if (arg) {
		selected = vmemdup_user((void __user *)arg, BITS_TO_LONGS(r->n0pages) * sizeof(*selected));
		if (IS_ERR(selected)) return PTR_ERR(selected);
	} else {
		bitmap_fill(r->local_dirty, r->n0pages);
	}
	if (selected) bitmap_or(r->local_dirty, r->local_dirty, selected, r->n0pages);
	r->plan = kvmalloc_array(bitmap_weight(r->local_dirty, r->n0pages), sizeof(u32), GFP_KERNEL);
	if (!r->plan) { ret = -ENOMEM; goto out; }
	for_each_set_bit(j, r->local_dirty, r->n0pages) {
		u32 i = r->n0+j;
		if (!r->dram[j]) continue;
		/* A historically dirty page outside the guest's live set can be
		 * a zero hole. Only inspect such candidates while the VM runs. */
		if (selected && !test_bit(j, selected) && r->slot[i] == NONE &&
		    !memchr_inv(page_address(r->dram[j]), 0, PAGE_SIZE))
			continue;
		ret = allocate(r, i, true);
		if (ret) break;
		r->plan[count++] = i;
		__set_bit(i, r->cached);
	}
	if (!ret) {
		bitmap_zero(r->local_dirty, r->n0pages);
		r->plan_count = count;
		r->copying = true;
	}
out:
	if (ret) { kvfree(r->plan); r->plan = NULL; }
	kvfree(selected);
	return ret ? ret : count;
}
/* Hash in dense page order, binding the content to both the GPA offset and
 * physical home. Never fault in a hole or touch another VM's free slots. */
static u64 hash_page_at(const void *data, u32 page, u32 slot, u64 previous)
{
	return xxh64(data, PAGE_SIZE, previous ^ ((u64)page << 32 | slot));
}
static void audit_source_dram(struct ram *r)
{
	u32 i;
	u64 hash = 0;
	for (i = r->n0; i < r->n0 + r->n0pages; i++) {
		struct page *p = r->dram[i-r->n0];
		if (r->slot[i] == NONE && p && memchr_inv(page_address(p), 0, PAGE_SIZE)) {
			if (!r->audit.extra_nonzero++) r->audit.first_extra = i;
		}
		if (r->slot[i] != NONE) {
			if (p && memcmp(page_address(p), address(r->slot[i]), PAGE_SIZE) &&
			    !r->audit.stale_precopy++) r->audit.first_stale = i;
			hash = hash_page_at(p ? page_address(p) : address(r->slot[i]),
					    i, r->slot[i], hash);
		}
	}
	r->audit.source_node0 = hash;
}
static void audit_homes(struct ram *r)
{
	u32 i;
	memset(r->audit.pages, 0, sizeof(r->audit.pages));
	memset(r->audit.home, 0, sizeof(r->audit.home));
	for (i = 0; i < r->pages; i++) {
		u32 slot = r->slot[i];
		unsigned int node = !node0(r, i);
		if (slot == NONE)
			continue;
		r->audit.pages[node]++;
		r->audit.home[node] = hash_page_at(address(slot), i, slot, r->audit.home[node]);
	}
}
/* PML has 4 KiB granularity. Fence once per set, including an empty set. */
static unsigned int maintain_homes(struct ram *r, const unsigned long *bits, bool invalidate)
{
	unsigned long i;
	unsigned int count = 0;

	mb();
	for_each_set_bit(i, bits, r->pages) {
		char *p;
		unsigned int off;

		if (r->slot[i] == NONE) continue;
		p = address(r->slot[i]);
		for (off = 0; off < PAGE_SIZE; off += 64) {
			if (invalidate) clflushopt(p+off);
			else clwb(p+off);
		}
		count++;
	}
	mb();
	return count;
}
/* Caller owns pool_lock. Consumed reservations became real busy slots. */
static void release_reservation(struct ram *r)
{
	reserved -= r->reservation;
	r->reservation = 0;
}
static int import_table(struct ram *r, const struct transfer *t)
{
	u32 *slots, i;
	unsigned long *seen;
	int ret = -EINVAL;
	slots = vmemdup_user(u64_to_user_ptr(t->slots), array_size(r->pages,sizeof(*slots)));
	if (IS_ERR(slots))
		return PTR_ERR(slots);
	if (copy_from_user(r->changed, u64_to_user_ptr(t->changed), BITS_TO_LONGS(r->pages)*sizeof(long))) {
		kvfree(slots); return -EFAULT;
	}
	seen = bitmap_zalloc(capacity, GFP_KERNEL);
	if (!seen) { kvfree(slots); return -ENOMEM; }
	/* Parse the dense per-VM table before blocking unrelated VM faults. */
	for (i = 0; i < r->pages; i++) {
		u32 s = slots[i];
		if (s != NONE && (s >= capacity || test_and_set_bit(s, seen)))
			goto done;
	}
	mutex_lock(&pool_lock);
	if (!bitmap_intersects(available, seen, capacity) &&
	    !bitmap_intersects(busy, seen, capacity)) {
		bitmap_or(busy, busy, seen, capacity);
		ret = 0;
	}
	mutex_unlock(&pool_lock);
done:
	bitmap_free(seen);
	if (!ret) {
		memcpy(r->slot, slots, r->pages * sizeof(*slots));
		r->claimed = true;
	}
	kvfree(slots);
	return ret;
}
static int acquire_homes(struct ram *r)
{
	int ret = maintain_homes(r, r->changed, true);
	bitmap_zero(r->changed, r->pages);
	bitmap_zero(r->cached, r->pages);
	bitmap_zero(r->local_dirty, r->n0pages);
	if (r->auditing) audit_homes(r);
	if (r->auditing && memcmp(r->audit.home, r->expected, sizeof(r->expected))) {
		/* Keep faults disabled and the claimed slots busy until file release. */
		r->import_failed = true;
		ret = -EILSEQ;
	} else {
		bitmap_zero(r->local_chunks,r->n0pages/512);
		r->frozen = r->stopped = r->copied = r->sealed = false;
	}
	r->auditing = r->claimed = false;
	return ret;
}
static long ram_ioctl(struct file *f, unsigned int op, unsigned long arg)
{
	struct ram *r = f->private_data;
	u32 i, begin;
	struct transfer t;
	long ret = 0;
	u64 usage[5] = {};
	mutex_lock(&r->lock);
	switch (op) {
	case AUDIT_SOURCE:
	case AUDIT_EXPECT:
		if ((op == AUDIT_EXPECT) != r->frozen || r->import_failed) { ret = -EBUSY; break; }
		if (op == AUDIT_EXPECT && copy_from_user(r->expected, (void __user *)arg, sizeof(r->expected))) {
			ret = -EFAULT; break;
		}
		memset(&r->audit, 0, sizeof(r->audit));
		r->audit.first_stale = r->audit.first_extra = NONE;
		r->auditing = true;
		break;
	case AUDIT_READ:
		if (copy_to_user((void __user *)arg, &r->audit, sizeof(r->audit)))
			ret = -EFAULT;
		break;
	case RESERVE:
		if (r->frozen || r->stopped || r->copied) { ret = -EBUSY; break; }
		mutex_lock(&pool_lock);
		if (r->reservation || free_pages_count - reserved < r->n0pages)
			ret = -ENOSPC;
		else {
			r->reservation = r->n0pages;
			reserved += r->reservation;
		}
		mutex_unlock(&pool_lock);
		break;
	case LOCK_STATS:
		usage[0] = r->lock_calls;
		usage[1] = r->contended;
		usage[2] = r->wait_ns;
		if (copy_to_user((void __user *)arg,usage,3*sizeof(*usage)))
			ret = -EFAULT;
		break;
	case _IO('E', 24):
		ret = r->dram_count;
		break;
	case USAGE:
		for (i = 0; i < r->pages; i++)
			usage[node0(r,i) ? 0 : 1] += r->slot[i] != NONE;
		usage[2] = READ_ONCE(free_pages_count);
		usage[3] = r->returned;
		usage[4] = r->scrub_ns;
		if (copy_to_user((void __user *)arg,usage,sizeof(usage)))
			ret = -EFAULT;
		break;
	case HOST_DIRTY:
	case ARM_DIRTY:
		if (r->frozen || r->stopped) { ret = -EBUSY; break; }
		ret = note_writes(r, arg);
		break;
	case WRITEBACK:
		if (!r->copied || r->copying || (r->stopped && !r->sealed) || r->frozen) { ret = -EBUSY; break; }
		ret = maintain_homes(r, r->cached, false);
		bitmap_or(r->changed, r->changed, r->cached, r->pages);
		bitmap_zero(r->cached, r->pages);
		break;
	case REVOKE:
		if (r->frozen || r->copying || !r->copied || r->stopped) { ret = -EBUSY; break; }
		r->stopped = true;
		unmap_mapping_range(f->f_mapping, (loff_t)r->n0<<PAGE_SHIFT, (loff_t)r->n0pages<<PAGE_SHIFT, 1);
		break;
	case PRECOPY:
	case FINISH:
		if (r->frozen || r->copying || r->sealed ||
		    r->stopped != (op == FINISH) || r->copied != (op == FINISH)) {
			ret = -EBUSY; break;
		}
		ret = plan_copy(r, arg, op == FINISH);
		break;
	case COPY_DONE:
		if (!r->copying) { ret = -EBUSY; break; }
		r->copying = false;
		r->copied = true;
		/* The daemon unmaps both windows before ACK. */
		unmap_mapping_range(f->f_mapping, (loff_t)r->pages<<PAGE_SHIFT, 0, 1);
		kvfree(r->plan);
		r->plan = NULL;
		r->plan_count = 0;
		if (r->stopped) {
			if (r->auditing) {
				audit_source_dram(r);
				if (r->audit.extra_nonzero || r->audit.stale_precopy) {
					ret = -EILSEQ; break;
				}
			}
			r->sealed = true;
			drop_dram(r);
			bitmap_zero(r->local_chunks, r->n0pages/512);
		}
		break;
	case TABLE:
		if (!r->sealed || r->frozen) { ret = -EBUSY; break; }
		if (copy_from_user(&t, (void __user *)arg, sizeof(t))) { ret = -EFAULT; break; }
		/* A successful final WRITEBACK is required before publishing. */
		if (!bitmap_empty(r->cached, r->pages)) { ret = -EBUSY; break; }
		if (r->auditing) {
			audit_homes(r);
			if (r->audit.home[0] != r->audit.source_node0) { ret = -EILSEQ; break; }
		}
		if (copy_to_user(u64_to_user_ptr(t.slots), r->slot, r->pages*sizeof(u32)) ||
		    copy_to_user(u64_to_user_ptr(t.changed), r->changed, BITS_TO_LONGS(r->pages)*sizeof(long)))
			ret = -EFAULT;
		break;
	case DETACH:
	case STANDBY:
		if (r->frozen || (op == DETACH && !r->sealed)) { ret = -EBUSY; break; }
		r->frozen = true;
		r->auditing = false;
		unmap_mapping_range(f->f_mapping,0,0,1);
		drop_dram(r);
		if (op == DETACH) {
			mutex_lock(&pool_lock);
			release_reservation(r);
			mutex_unlock(&pool_lock);
			/* Detached slots never enter the local free map. Other VM
			 * faults can proceed between 2 MiB chunks of this table. */
			for (begin = 0; begin < r->pages; begin += 512) {
				u32 end = min_t(u32, r->pages, begin + 512);
				mutex_lock(&pool_lock);
				for (i = begin; i < end; i++)
					if (r->slot[i] != NONE) {
						__clear_bit(r->slot[i],busy);
						r->slot[i] = NONE;
					}
				mutex_unlock(&pool_lock);
				cond_resched();
			}
		} else {
			give_back(r, 0, r->pages);
		}
		break;
	case IMPORT:
		if (!r->frozen || r->claimed || r->import_failed) { ret = -EBUSY; break; }
		if (copy_from_user(&t, (void __user *)arg, sizeof(t))) { ret = -EFAULT; break; }
		ret = import_table(r, &t);
		break;
	case ACQUIRE:
		if (!r->frozen || !r->claimed || r->import_failed) { ret = -EBUSY; break; }
		ret = acquire_homes(r);
		break;
	case PROMOTE_CHECK:
	case PROMOTE:
		if (r->frozen || r->stopped || r->copied ||
		    arg < r->n0/512 || arg-r->n0/512 >= r->n0pages/512) {
			ret = -EINVAL; break;
		}
		begin = arg*512;
		if (test_bit((begin-r->n0)/512,r->local_chunks)) break;
		for (i = begin; i < begin+512; i++)
			if (r->slot[i] != NONE) {
				struct page **p = &r->dram[i-r->n0];
				if (!*p) {
					*p = alloc_page(GFP_KERNEL);
					if (*p) r->dram_count++;
				}
				if (!*p) { ret = -ENOMEM; break; }
				copy_page(page_address(*p),address(r->slot[i]));
				__set_bit(i-r->n0, r->local_dirty);
				if (op == PROMOTE_CHECK && memcmp(page_address(*p),
						address(r->slot[i]), PAGE_SIZE)) {
					ret = -EIO;
					break;
				}
			}
		if (ret) break;
		unmap_mapping_range(f->f_mapping,(loff_t)begin<<PAGE_SHIFT,SZ_2M,1);
		give_back(r, begin, begin + 512);
		__set_bit((begin-r->n0)/512,r->local_chunks);
		break;
	default:
		ret = -ENOTTY;
	}
	mutex_unlock(&r->lock);
	return ret;
}
static int release(struct inode *inode, struct file *f)
{
	struct ram *r = f->private_data;
	mutex_lock(&pool_lock);
	release_reservation(r);
	mutex_unlock(&pool_lock);
	if (r->slot && r->changed && r->cached)
		give_back(r, 0, r->pages);
	if (r->dram) drop_dram(r);
	kvfree(r->plan);
	bitmap_free(r->local_dirty);
	bitmap_free(r->cached);
	bitmap_free(r->changed);
	kvfree(r->dram);
	kvfree(r->slot);
	bitmap_free(r->local_chunks);
	kfree(r);
	return 0;
}
static const struct file_operations ram_ops = {
	.owner = THIS_MODULE, .mmap = ram_mmap, .unlocked_ioctl = ram_ioctl,
	.fallocate = punch, .release = release, .llseek = noop_llseek,
};
/* The sole two-host controller passes a disjoint, idle slot interval. It
 * never retries an ambiguous RPC. No VM mapping or data is transferred. */
static int transfer_free(unsigned int op, void __user *arg)
{
	u32 range[3], start, end, pages, keep;
	int ret = 0;
	if (copy_from_user(range, arg, sizeof(range))) return -EFAULT;
	start = range[0]; pages = range[1]; keep = range[2];
	if (!pages || pages > capacity) return -EINVAL;
	mutex_lock(&pool_lock);
	if (op == LEND_FREE) {
		u32 free = free_pages_count - reserved;
		pages = min(pages, free - min(free, keep));
		start = find_first_bit(available, capacity);
		/* Prefer a contiguous run of at least 2 MiB to amortize the RPC. */
		while (pages && start < capacity) {
			end = find_next_zero_bit(available, capacity, start);
			if (end-start >= min(pages, 512U)) break;
			start = find_next_bit(available, capacity, end);
		}
		pages = start < capacity && pages ? min(pages, end-start) : 0;
		range[0] = start; range[1] = pages;
		if (copy_to_user(arg, range, sizeof(range))) { ret = -EFAULT; goto out; }
		if (!pages) goto out;
		bitmap_clear(available, start, pages);
		bitmap_clear(virgin, start, pages);
		free_pages_count -= pages;
	} else {
		if (start > capacity-pages || find_next_bit(available, capacity, start) < start+pages ||
		    find_next_bit(busy, capacity, start) < start+pages) { ret = -EINVAL; goto out; }
		/* First use on the new host performs the normal zero and flush. */
		bitmap_set(virgin, start, pages);
		bitmap_set(available, start, pages);
		free_pages_count += pages;
	}
out:
	mutex_unlock(&pool_lock);
	return ret;
}

static long create(struct file *ctl, unsigned int op, unsigned long arg)
{
	u64 g[3];
	struct file *f;
	struct ram *r;
	int fd;
	if (op == LEND_FREE || op == TAKE_FREE) return transfer_free(op, (void __user *)arg);
	if (op == POOL_SAMPLE) {
		u64 sample[3];
		mutex_lock(&pool_lock);
		sample[0] = free_pages_count;
		sample[1] = reserved;
		sample[2] = bitmap_weight(busy, capacity);
		mutex_unlock(&pool_lock);
		return copy_to_user((void __user *)arg, sample, sizeof(sample)) ? -EFAULT : 0;
	}
	if (op == FREE_PAGES) {
		u64 free;
		mutex_lock(&pool_lock);
		free = free_pages_count - reserved;
		mutex_unlock(&pool_lock);
		return copy_to_user((void __user *)arg, &free, sizeof(free)) ? -EFAULT : 0;
	}
	if (op == SCRUB_STATS) {
		u64 stats[] = { atomic64_read(&dma_pages), atomic64_read(&cpu_pages) };
		return copy_to_user((void __user *)arg, stats, sizeof(stats)) ? -EFAULT : 0;
	}
	if (op != CREATE) return -ENOTTY;
	if (copy_from_user(g,(void __user *)arg,sizeof(g))) return -EFAULT;
	if (!g[0] || g[0] > MAX_PAGES || !g[2] || g[2] >= g[0] ||
	    ((g[0]|g[1]|g[2]) & 511) || (g[1] && g[1] != g[0]-g[2]))
		return -EINVAL;
	r = kzalloc(sizeof(*r),GFP_KERNEL);
	if (!r) return -ENOMEM;
	f = shmem_file_setup("fc-e2-ram", g[0]<<PAGE_SHIFT, VM_NORESERVE);
	if (IS_ERR(f)) { kfree(r); return PTR_ERR(f); }
	mutex_init(&r->lock);
	r->pages = g[0]; r->n0 = g[1]; r->n0pages = g[2];
	f->private_data = r;
	__module_get(THIS_MODULE);
	replace_fops(f,&ram_ops);
	r->slot = kvmalloc_array(r->pages,sizeof(u32),GFP_KERNEL);
	if (r->slot) memset(r->slot,0xff,r->pages*sizeof(u32));
	r->dram = kvcalloc(r->n0pages,sizeof(struct page *),GFP_KERNEL);
	r->local_chunks = bitmap_zalloc(r->n0pages/512,GFP_KERNEL);
	r->local_dirty = bitmap_zalloc(r->n0pages, GFP_KERNEL);
	r->cached = bitmap_zalloc(r->pages, GFP_KERNEL);
	r->changed = bitmap_zalloc(r->pages, GFP_KERNEL);
	if (!r->slot || !r->dram || !r->local_chunks || !r->local_dirty || !r->cached || !r->changed) { fput(f); return -ENOMEM; }
	bitmap_fill(r->local_chunks,r->n0pages/512);
	fd = get_unused_fd_flags(O_CLOEXEC);
	if (fd < 0) { fput(f); return fd; }
	fd_install(fd,f);
	return fd;
}
static const struct file_operations ctl_ops = { .owner=THIS_MODULE, .unlocked_ioctl=create };
static struct miscdevice device = { .minor=MISC_DYNAMIC_MINOR,.name="fc-e2pool",.fops=&ctl_ops,.mode=0600 };
static int __init pool_init(void)
{
	unsigned long pos;
	unsigned int i;
	int ret = -EXDEV;
	if (PAGE_SIZE != 4096 || !base || !bytes || !IS_ALIGNED(base|bytes,SZ_2M) ||
	    bytes >> PAGE_SHIFT >= NONE || base+bytes < base)
		return -EINVAL;
	capacity = bytes >> PAGE_SHIFT;
	if (!count || count > capacity || first > capacity-count)
		return -EINVAL;
	for (pos = base; pos < base + bytes; ) {
		struct dev_pagemap *pgmap;
		if (nr_pgmaps == ARRAY_SIZE(pgmaps)) goto fail;
		pgmap = get_dev_pagemap(PHYS_PFN(pos), NULL);
		if (!pgmap) goto fail;
		pgmaps[nr_pgmaps++] = pgmap;
		if (pgmap->type != MEMORY_DEVICE_GENERIC || pgmap->vmemmap_shift) goto fail;
		for (i = 0; i < pgmap->nr_range; i++)
			if (pos >= pgmap->ranges[i].start && pos <= pgmap->ranges[i].end)
				break;
		if (i == pgmap->nr_range) goto fail;
		pos = min_t(u64, base + bytes - 1, pgmap->ranges[i].end) + 1;
	}
	for (i=0; i<capacity; i++)
		if (!pfn_valid(PHYS_PFN(base)+i) || !virt_addr_valid(address(i))) goto fail;
	available=bitmap_zalloc(capacity,GFP_KERNEL);
	busy=bitmap_zalloc(capacity,GFP_KERNEL);
	virgin=bitmap_zalloc(capacity,GFP_KERNEL);
	if (!available || !busy || !virgin) { ret=-ENOMEM; goto fail; }
	bitmap_set(available,first,count);
	bitmap_set(virgin,first,count);
	start_scrub();
	free_pages_count=count;
	ret=misc_register(&device);
	if (!ret) return 0;
fail:
	stop_scrub();
	bitmap_free(virgin); bitmap_free(available); bitmap_free(busy); put_maps();
	return ret;
}
static void __exit pool_exit(void)
{
	misc_deregister(&device);
	stop_scrub();
	bitmap_free(virgin); bitmap_free(available); bitmap_free(busy); put_maps();
}
module_init(pool_init);
module_exit(pool_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Experiment 47d sparse device-DAX E2 RAM files");

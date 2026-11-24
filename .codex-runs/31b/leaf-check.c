
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <errno.h>
typedef uint64_t u64;
typedef uint8_t u8;
typedef uint64_t gfn_t;
typedef uint64_t kvm_pfn_t;
#define BIT_ULL(x) (1ULL << (x))
#define PAGE_SHIFT 12
#define PG_LEVEL_4K 1
#define PT_WRITABLE_MASK 2
#define PT_PAGE_SIZE_MASK 128
#define SPTE_MMU_PRESENT_MASK BIT_ULL(11)
#define SPTE_TDP_AD_SHIFT 52
#define SPTE_TDP_AD_MASK (3ULL << SPTE_TDP_AD_SHIFT)
#define SPTE_TDP_AD_DISABLED (1ULL << SPTE_TDP_AD_SHIFT)
#define SPTE_TDP_AD_WRPROT_ONLY (2ULL << SPTE_TDP_AD_SHIFT)
#define ACC_EXEC_MASK 1
#define ACC_WRITE_MASK 2
#define ACC_USER_MASK 4
#define ACC_ALL 7
#define SHADOW_ACC_TRACK_SAVED_BITS_MASK 5ULL
#define SHADOW_ACC_TRACK_SAVED_BITS_SHIFT 54
#define MTRR_TYPE_UNCACHABLE 0
#define MTRR_TYPE_WRBACK 6
#define VMX_EPT_MT_EPTE_SHIFT 3
#define VMX_EPT_IPAT_BIT 64
#define X86_CR0_CD BIT_ULL(30)
#define KVM_X86_QUIRK_CD_NW_CLEARED 1
#define E820_TYPE_RAM 1
#define KBUILD_MODNAME "leaf-check"
#define WARN_ON_ONCE(x) ({ bool bad = !!(x); assert(!bad); bad; })
#define WARN_ONCE(x, ...) WARN_ON_ONCE(x)
#define KVM_MMU_WARN_ON(x) assert(!(x))
#define unlikely(x) (x)
#define WRITE_ONCE(x, y) ((x) = (y))
#define smp_rmb() ((void)0)
#define static_call(x) vmx_get_mt_mask
struct kvm { bool dma, quirk; unsigned long mmu_invalidate_seq; int mmu_invalidate_in_progress; };
struct kvm_memory_slot { bool dirty; };
struct kvm_mmu { int shadow_zero_check; };
struct kvm_vcpu { struct kvm *kvm; struct { struct kvm_mmu *mmu; } arch; };
struct kvm_mmu_page { struct { int level; bool ad_disabled, guest_mode; } role; u64 spt[512]; };
static struct { int cpu_dirty_log_size; } kvm_x86_ops = {512};
static u64 shadow_present_mask, shadow_accessed_mask=256, shadow_dirty_mask=512;
static u64 shadow_x_mask=4, shadow_nx_mask, shadow_user_mask=1, shadow_memtype_mask=0x78;
static u64 shadow_host_writable_mask=BIT_ULL(57), shadow_mmu_writable_mask=BIT_ULL(58);
static u64 shadow_me_value, shadow_acc_track_mask=7;
/* Environmental inputs and observation sinks, not leaf algorithms. */
static bool fixture_mmio, fixture_dma, fixture_cd, fixture_quirk, fixture_wrprot;
static bool fixture_marks[4096];
static unsigned int mark_calls, mt_calls;
static bool pfn_valid(kvm_pfn_t pfn) { (void)pfn; return true; }
static bool is_zero_pfn(kvm_pfn_t pfn) { return pfn == 0; }
static void *pfn_to_page(kvm_pfn_t pfn) { return (void *)(uintptr_t)pfn; }
static bool PageReserved(void *page) { (void)page; return true; }
static bool pat_enabled(void) { return true; }
static bool pat_pfn_immune_to_uc_mtrr(kvm_pfn_t pfn) { (void)pfn; return fixture_mmio; }
static u64 pfn_to_hpa(kvm_pfn_t pfn) { return pfn << PAGE_SHIFT; }
static bool e820__mapped_raw_any(u64 a,u64 b,int t) { (void)a;(void)b;(void)t;return true; }
static bool kvm_arch_has_noncoherent_dma(struct kvm *kvm) { (void)kvm; return fixture_dma; }
static u64 kvm_read_cr0_bits(struct kvm_vcpu *v,u64 mask) { (void)v; return fixture_cd ? mask : 0; }
static bool kvm_check_has_quirk(struct kvm *k,int q) { (void)k;(void)q;return fixture_quirk; }
static u8 kvm_mtrr_get_guest_memory_type(struct kvm_vcpu *v,gfn_t gfn) { (void)v;mt_calls++;return gfn & 1 ? 0 : 6; }
static bool is_nx_huge_page_enabled(struct kvm *k) { (void)k;return false; }
static int mmu_try_to_unsync_pages(struct kvm *k,const struct kvm_memory_slot *s,gfn_t g,bool u,bool p) {
    (void)k;(void)s;(void)g;assert(u);assert(p);return fixture_wrprot;
}
static bool is_rsvd_spte(int *z,u64 s,int level) { (void)z;(void)s;assert(level==1);return false; }
static __attribute__((unused)) u64 get_rsvd_bits(int *z,u64 s,int level) { (void)z;(void)s;(void)level;return 0; }
static bool kvm_slot_dirty_track_enabled(const struct kvm_memory_slot *s) { return s->dirty; }
static void mark_page_dirty_in_slot(struct kvm *k,const struct kvm_memory_slot *s,gfn_t g) {
    (void)k;assert(s->dirty);assert(g<4096);fixture_marks[g]=true;mark_calls++;
}
static inline bool is_shadow_present_pte(u64 pte)
{
	return !!(pte & SPTE_MMU_PRESENT_MASK);
}
static inline bool spte_ad_enabled(u64 spte)
{
	KVM_MMU_WARN_ON(!is_shadow_present_pte(spte));
	return (spte & SPTE_TDP_AD_MASK) != SPTE_TDP_AD_DISABLED;
}
static inline u64 spte_shadow_accessed_mask(u64 spte)
{
	KVM_MMU_WARN_ON(!is_shadow_present_pte(spte));
	return spte_ad_enabled(spte) ? shadow_accessed_mask : 0;
}
static inline u64 spte_shadow_dirty_mask(u64 spte)
{
	KVM_MMU_WARN_ON(!is_shadow_present_pte(spte));
	return spte_ad_enabled(spte) ? shadow_dirty_mask : 0;
}
static inline bool is_access_track_spte(u64 spte)
{
	return !spte_ad_enabled(spte) && (spte & shadow_acc_track_mask) == 0;
}
static inline bool is_writable_pte(unsigned long pte)
{
	return pte & PT_WRITABLE_MASK;
}
static inline void check_spte_writable_invariants(u64 spte)
{
	if (spte & shadow_mmu_writable_mask)
		WARN_ONCE(!(spte & shadow_host_writable_mask),
			  KBUILD_MODNAME ": MMU-writable SPTE is not Host-writable: %llx",
			  spte);
	else
		WARN_ONCE(is_writable_pte(spte),
			  KBUILD_MODNAME ": Writable SPTE is not MMU-writable: %llx", spte);
}
static inline bool kvm_mmu_page_ad_need_write_protect(struct kvm_mmu_page *sp)
{
	/*
	 * When using the EPT page-modification log, the GPAs in the CPU dirty
	 * log would come from L2 rather than L1.  Therefore, we need to rely
	 * on write protection to record dirty pages, which bypasses PML, since
	 * writes now result in a vmexit.  Note, the check on CPU dirty logging
	 * being enabled is mandatory as the bits used to denote WP-only SPTEs
	 * are reserved for PAE paging (32-bit KVM).
	 */
	return kvm_x86_ops.cpu_dirty_log_size && sp->role.guest_mode;
}
static bool kvm_is_mmio_pfn(kvm_pfn_t pfn)
{
	if (pfn_valid(pfn))
		return !is_zero_pfn(pfn) && PageReserved(pfn_to_page(pfn)) &&
			/*
			 * Some reserved pages, such as those from NVDIMM
			 * DAX devices, are not for MMIO, and can be mapped
			 * with cached memory type for better performance.
			 * However, the above check misconceives those pages
			 * as MMIO, and results in KVM mapping them with UC
			 * memory type, which would hurt the performance.
			 * Therefore, we check the host memory type in addition
			 * and only treat UC/UC-/WC pages as MMIO.
			 */
			(!pat_enabled() || pat_pfn_immune_to_uc_mtrr(pfn));

	return !e820__mapped_raw_any(pfn_to_hpa(pfn),
				     pfn_to_hpa(pfn + 1) - 1,
				     E820_TYPE_RAM);
}
static u8 vmx_get_mt_mask(struct kvm_vcpu *vcpu, gfn_t gfn, bool is_mmio)
{
	u8 cache;

	/* We wanted to honor guest CD/MTRR/PAT, but doing so could result in
	 * memory aliases with conflicting memory types and sometimes MCEs.
	 * We have to be careful as to what are honored and when.
	 *
	 * For MMIO, guest CD/MTRR are ignored.  The EPT memory type is set to
	 * UC.  The effective memory type is UC or WC depending on guest PAT.
	 * This was historically the source of MCEs and we want to be
	 * conservative.
	 *
	 * When there is no need to deal with noncoherent DMA (e.g., no VT-d
	 * or VT-d has snoop control), guest CD/MTRR/PAT are all ignored.  The
	 * EPT memory type is set to WB.  The effective memory type is forced
	 * WB.
	 *
	 * Otherwise, we trust guest.  Guest CD/MTRR/PAT are all honored.  The
	 * EPT memory type is used to emulate guest CD/MTRR.
	 */

	if (is_mmio)
		return MTRR_TYPE_UNCACHABLE << VMX_EPT_MT_EPTE_SHIFT;

	if (!kvm_arch_has_noncoherent_dma(vcpu->kvm))
		return (MTRR_TYPE_WRBACK << VMX_EPT_MT_EPTE_SHIFT) | VMX_EPT_IPAT_BIT;

	if (kvm_read_cr0_bits(vcpu, X86_CR0_CD)) {
		if (kvm_check_has_quirk(vcpu->kvm, KVM_X86_QUIRK_CD_NW_CLEARED))
			cache = MTRR_TYPE_WRBACK;
		else
			cache = MTRR_TYPE_UNCACHABLE;

		return (cache << VMX_EPT_MT_EPTE_SHIFT) | VMX_EPT_IPAT_BIT;
	}

	return kvm_mtrr_get_guest_memory_type(vcpu, gfn) << VMX_EPT_MT_EPTE_SHIFT;
}
u64 mark_spte_for_access_track(u64 spte)
{
	if (spte_ad_enabled(spte))
		return spte & ~shadow_accessed_mask;

	if (is_access_track_spte(spte))
		return spte;

	check_spte_writable_invariants(spte);

	WARN_ONCE(spte & (SHADOW_ACC_TRACK_SAVED_BITS_MASK <<
			  SHADOW_ACC_TRACK_SAVED_BITS_SHIFT),
		  "Access Tracking saved bit locations are not zero\n");

	spte |= (spte & SHADOW_ACC_TRACK_SAVED_BITS_MASK) <<
		SHADOW_ACC_TRACK_SAVED_BITS_SHIFT;
	spte &= ~shadow_acc_track_mask;

	return spte;
}
bool make_spte(struct kvm_vcpu *vcpu, struct kvm_mmu_page *sp,
	       const struct kvm_memory_slot *slot,
	       unsigned int pte_access, gfn_t gfn, kvm_pfn_t pfn,
	       u64 old_spte, bool prefetch, bool can_unsync,
	       bool host_writable, u64 *new_spte)
{
	int level = sp->role.level;
	u64 spte = SPTE_MMU_PRESENT_MASK;
	bool wrprot = false;

	WARN_ON_ONCE(!pte_access && !shadow_present_mask);

	if (sp->role.ad_disabled)
		spte |= SPTE_TDP_AD_DISABLED;
	else if (kvm_mmu_page_ad_need_write_protect(sp))
		spte |= SPTE_TDP_AD_WRPROT_ONLY;

	/*
	 * For the EPT case, shadow_present_mask is 0 if hardware
	 * supports exec-only page table entries.  In that case,
	 * ACC_USER_MASK and shadow_user_mask are used to represent
	 * read access.  See FNAME(gpte_access) in paging_tmpl.h.
	 */
	spte |= shadow_present_mask;
	if (!prefetch)
		spte |= spte_shadow_accessed_mask(spte);

	/*
	 * For simplicity, enforce the NX huge page mitigation even if not
	 * strictly necessary.  KVM could ignore the mitigation if paging is
	 * disabled in the guest, as the guest doesn't have any page tables to
	 * abuse.  But to safely ignore the mitigation, KVM would have to
	 * ensure a new MMU is loaded (or all shadow pages zapped) when CR0.PG
	 * is toggled on, and that's a net negative for performance when TDP is
	 * enabled.  When TDP is disabled, KVM will always switch to a new MMU
	 * when CR0.PG is toggled, but leveraging that to ignore the mitigation
	 * would tie make_spte() further to vCPU/MMU state, and add complexity
	 * just to optimize a mode that is anything but performance critical.
	 */
	if (level > PG_LEVEL_4K && (pte_access & ACC_EXEC_MASK) &&
	    is_nx_huge_page_enabled(vcpu->kvm)) {
		pte_access &= ~ACC_EXEC_MASK;
	}

	if (pte_access & ACC_EXEC_MASK)
		spte |= shadow_x_mask;
	else
		spte |= shadow_nx_mask;

	if (pte_access & ACC_USER_MASK)
		spte |= shadow_user_mask;

	if (level > PG_LEVEL_4K)
		spte |= PT_PAGE_SIZE_MASK;

	if (shadow_memtype_mask)
		spte |= static_call(kvm_x86_get_mt_mask)(vcpu, gfn,
							 kvm_is_mmio_pfn(pfn));
	if (host_writable)
		spte |= shadow_host_writable_mask;
	else
		pte_access &= ~ACC_WRITE_MASK;

	if (shadow_me_value && !kvm_is_mmio_pfn(pfn))
		spte |= shadow_me_value;

	spte |= (u64)pfn << PAGE_SHIFT;

	if (pte_access & ACC_WRITE_MASK) {
		spte |= PT_WRITABLE_MASK | shadow_mmu_writable_mask;

		/*
		 * Optimization: for pte sync, if spte was writable the hash
		 * lookup is unnecessary (and expensive). Write protection
		 * is responsibility of kvm_mmu_get_page / kvm_mmu_sync_roots.
		 * Same reasoning can be applied to dirty page accounting.
		 */
		if (is_writable_pte(old_spte))
			goto out;

		/*
		 * Unsync shadow pages that are reachable by the new, writable
		 * SPTE.  Write-protect the SPTE if the page can't be unsync'd,
		 * e.g. it's write-tracked (upper-level SPs) or has one or more
		 * shadow pages and unsync'ing pages is not allowed.
		 */
		if (mmu_try_to_unsync_pages(vcpu->kvm, slot, gfn, can_unsync, prefetch)) {
			wrprot = true;
			pte_access &= ~ACC_WRITE_MASK;
			spte &= ~(PT_WRITABLE_MASK | shadow_mmu_writable_mask);
		}
	}

	if (pte_access & ACC_WRITE_MASK)
		spte |= spte_shadow_dirty_mask(spte);

out:
	if (prefetch)
		spte = mark_spte_for_access_track(spte);

	WARN_ONCE(is_rsvd_spte(&vcpu->arch.mmu->shadow_zero_check, spte, level),
		  "spte = 0x%llx, level = %d, rsvd bits = 0x%llx", spte, level,
		  get_rsvd_bits(&vcpu->arch.mmu->shadow_zero_check, spte, level));

	if ((spte & PT_WRITABLE_MASK) && kvm_slot_dirty_track_enabled(slot)) {
		/* Enforced by kvm_mmu_hugepage_adjust. */
		WARN_ON_ONCE(level > PG_LEVEL_4K);
		mark_page_dirty_in_slot(vcpu->kvm, slot, gfn);
	}

	*new_spte = spte;
	return wrprot;
}
static int ept_tier_fill_pt(struct kvm_vcpu *vcpu,
                            struct kvm_memory_slot *slot,
                            struct kvm_mmu_page *sp,
                            gfn_t gfn, kvm_pfn_t first)
{
    int i;

    for (i = 0; i < 512; i++) {
        u64 leaf;
        /* Same arguments as the eager write/prefetch fault. In particular,
         * retain its bitmap marks so GET_DIRTY_LOG rearms D=1 for PML. */
        if (make_spte(vcpu, sp, slot, ACC_ALL, gfn + i, first + i,
                      0, true, true, true, &leaf) || !is_writable_pte(leaf))
            return -EINVAL;
        WRITE_ONCE(sp->spt[i], leaf);
    }
    return 0;
}
static inline int mmu_invalidate_retry(struct kvm *kvm, unsigned long mmu_seq)
{
	if (unlikely(kvm->mmu_invalidate_in_progress))
		return 1;
	/*
	 * Ensure the read of mmu_invalidate_in_progress happens before
	 * the read of mmu_invalidate_seq.  This interacts with the
	 * smp_wmb() in mmu_notifier_invalidate_range_end to make sure
	 * that the caller either sees the old (non-zero) value of
	 * mmu_invalidate_in_progress or the new (incremented) value of
	 * mmu_invalidate_seq.
	 *
	 * PowerPC Book3s HV KVM calls this under a per-page lock rather
	 * than under kvm->mmu_lock, for scalability, so can't rely on
	 * kvm->mmu_lock to keep things ordered.
	 */
	smp_rmb();
	if (kvm->mmu_invalidate_seq != mmu_seq)
		return 1;
	return 0;
}

int main(void) {
    struct kvm k={0}; struct kvm_mmu mmu={0};
    struct kvm_vcpu v={.kvm=&k,.arch.mmu=&mmu};
    struct kvm_memory_slot slot={.dirty=true};
    struct kvm_mmu_page sp={.role.level=1};
    const kvm_pfn_t first=0x200000; const gfn_t gfn=512;
    int cases=0;
    assert(ept_tier_fill_pt(&v,&slot,&sp,gfn,first)==0);
    for (int i=0;i<512;i++) {
        assert(sp.spt[i]==((first+i)<<12 | 0x0600000000000a77ULL));
        assert(fixture_marks[gfn+i]);
        assert(!(sp.spt[i] & 256)); /* prefetch A=0 */
        assert(sp.spt[i] & 512);    /* same D=1 as eager */
        u64 fault_leaf;
        assert(!make_spte(&v,&sp,&slot,ACC_ALL,gfn+i,first+i,0,true,true,true,&fault_leaf));
        assert(sp.spt[i]==fault_leaf);
    }
    assert(mark_calls==1024); cases++;
    printf("WB first leaf=0x%016llx last=0x%016llx; 512 dirty marks\n",
           (unsigned long long)sp.spt[0],(unsigned long long)sp.spt[511]);
    fixture_mmio=true;
    assert(ept_tier_fill_pt(&v,&slot,&sp,gfn,first)==0);
    assert((sp.spt[0]&0x78)==0); cases++;
    fixture_mmio=false;fixture_dma=true;
    assert(ept_tier_fill_pt(&v,&slot,&sp,gfn,first)==0);
    assert(mt_calls==512);assert((sp.spt[0]&0x78)==0x30);assert((sp.spt[1]&0x78)==0);cases++;
    fixture_cd=true;
    assert(ept_tier_fill_pt(&v,&slot,&sp,gfn,first)==0);
    assert((sp.spt[0]&0x78)==0x40);cases++;
    fixture_quirk=true;
    assert(ept_tier_fill_pt(&v,&slot,&sp,gfn,first)==0);
    assert((sp.spt[0]&0x78)==0x70);cases++;
    fixture_wrprot=true;
    assert(ept_tier_fill_pt(&v,&slot,&sp,gfn,first)==-EINVAL);cases++;
    fixture_wrprot=false;
    sp.role.ad_disabled=true;
    assert(ept_tier_fill_pt(&v,&slot,&sp,gfn,first)==-EINVAL);cases++;
    sp.role.ad_disabled=false;fixture_dma=false;fixture_cd=false;fixture_quirk=false;
    shadow_present_mask=1; /* hardware without execute-only EPT */
    assert(ept_tier_fill_pt(&v,&slot,&sp,gfn,first)==0);
    assert(sp.spt[0]==(first<<12 | 0x0600000000000a77ULL));cases++;
    /* Real notifier retry predicate; environment barriers have no threading. */
    assert(!mmu_invalidate_retry(&k,0));cases++;
    k.mmu_invalidate_seq=1;assert(mmu_invalidate_retry(&k,0));cases++;
    assert(!mmu_invalidate_retry(&k,1));cases++;
    k.mmu_invalidate_in_progress=1;assert(mmu_invalidate_retry(&k,1));cases++;
    k.mmu_invalidate_in_progress=2;assert(mmu_invalidate_retry(&k,1));cases++;
    printf("actual fill_pt/make_spte/vmx memtype/notifier predicate: %d cases passed\n",cases);
}

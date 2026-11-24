"""Compile byte-for-byte kernel functions against userspace environment fixtures."""
from pathlib import Path
import hashlib
import json
import subprocess

here = Path(__file__).resolve().parent
src = here.parents[1] / 'implementation/virtual_machine/.local/31b-kvm/source'
def function(path, signature):
    text = (src / path).read_text()
    start = text.index(signature)
    brace = text.index('{', start)
    depth, end = 1, brace + 1
    while depth:
        depth += (text[end] == '{') - (text[end] == '}')
        end += 1
    return text[start:end] + '\n'

functions = {}
def take(path, signature):
    body = function(path, signature)
    functions[signature] = hashlib.sha256(body.encode()).hexdigest()
    return body
spte_h = 'arch/x86/kvm/mmu/spte.h'
spte_c = 'arch/x86/kvm/mmu/spte.c'
# All leaf construction and memtype decisions below come from the kernel.
actual = ''.join(take(spte_h, sig) for sig in [
    'static inline bool is_shadow_present_pte(',
    'static inline bool spte_ad_enabled(',
    'static inline u64 spte_shadow_accessed_mask(',
    'static inline u64 spte_shadow_dirty_mask(',
    'static inline bool is_access_track_spte(',
    'static inline bool is_writable_pte(',
    'static inline void check_spte_writable_invariants('])
actual += take('arch/x86/kvm/mmu/mmu_internal.h', 'static inline bool kvm_mmu_page_ad_need_write_protect(')
actual += take(spte_c, 'static bool kvm_is_mmio_pfn(')
actual += take('arch/x86/kvm/vmx/vmx.c', 'static u8 vmx_get_mt_mask(')
actual += take(spte_c, 'u64 mark_spte_for_access_track(')
actual += take(spte_c, 'bool make_spte(')
actual += take('arch/x86/kvm/mmu/tdp_mmu.c', 'static int ept_tier_fill_pt(')
actual += take('include/linux/kvm_host.h', 'static inline int mmu_invalidate_retry(')
header = r'''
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
static u64 get_rsvd_bits(int *z,u64 s,int level) { (void)z;(void)s;(void)level;return 0; }
static bool kvm_slot_dirty_track_enabled(const struct kvm_memory_slot *s) { return s->dirty; }
static void mark_page_dirty_in_slot(struct kvm *k,const struct kvm_memory_slot *s,gfn_t g) {
    (void)k;assert(s->dirty);assert(g<4096);fixture_marks[g]=true;mark_calls++;
}
'''
# get_rsvd_bits occurs only in WARN printf args: avoid a fixture unused warning.
header = header.replace('static u64 get_rsvd_bits(', 'static __attribute__((unused)) u64 get_rsvd_bits(')
main = r'''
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
'''
(here/'leaf-check.c').write_text(header+actual+main)
(here/'leaf-functions.json').write_text(json.dumps(functions,indent=2)+'\n')
subprocess.run(['gcc','-std=gnu11','-O2','-Wall','-Wextra','-Werror',here/'leaf-check.c','-o',here/'leaf-check'],check=True)
subprocess.run([here/'leaf-check'],check=True)

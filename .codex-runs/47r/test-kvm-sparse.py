"""Exercise the two production KVM checks with ordinary slot/root iterators."""
from pathlib import Path
import subprocess
import sys
import tempfile

source=Path(sys.argv[1])
def function(path,name):
    text=(source/path).read_text()
    start=text.index('int '+name+'(')
    return text[start:text.index('\n}',start)+2]

shim=r'''
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "include/uapi/linux/kvm_dax.h"
typedef uint64_t u64;
typedef uint32_t u32;
#define PAGE_SHIFT 12
#define U32_MAX UINT32_MAX
#define PG_LEVEL_4K 1
#define __user
#define capable(x) true
#define mutex_lock(p) ((void)0)
#define mutex_unlock(p) ((void)0)
#define read_lock(p) ((void)0)
#define read_unlock(p) ((void)0)
#define rcu_read_lock() ((void)0)
#define rcu_read_unlock() ((void)0)
#define u64_to_user_ptr(x) ((void *)(uintptr_t)(x))
#define copy_from_user(d,s,n) (memcpy(d,s,n),0)
#define copy_to_user(d,s,n) (memcpy(d,s,n),0)
#define IS_ERR(x) (!(x))
#define PTR_ERR(x) (-ENOMEM)
#define kvfree free
static void *vmemdup_user(const void *p,size_t n) {void *q=malloc(n); assert(q); return memcpy(q,p,n);}
struct kvm_ept_adopt_state { bool sparse,failed,released; u64 data_bytes,data_base,window_bytes; };
struct tdp_iter { u64 gfn,old_spte; int level; };
struct kvm_mmu_page { struct {bool invalid;} role; struct kvm_ept_adopt_state *ept_adopt; struct tdp_iter leaves[2]; };
struct kvm_memory_slot { u64 userspace_addr,base_gfn,npages; };
struct kvm { int nr; struct kvm_memory_slot slots[2]; struct { struct kvm_ept_adopt_state *ept_adopt; struct kvm_mmu_page *tdp_mmu_roots; } arch; };
#define list_is_singular(p) (*(p)!=NULL)
#define list_first_entry(p,t,m) (*(p))
#define tdp_root_for_each_leaf_pte(it,r,a,b) for (int j=0;j<2 && ((it)=(r)->leaves[j],1);j++)
#define spte_to_pfn(x) ((x)>>12)
#define kvm_memslots(k) (k)
#define kvm_for_each_memslot(s,b,k) for ((b)=0;(b)<(k)->nr && ((s)=&(k)->slots[b],1);(b)++)
'''
test=r'''
int main(void) {
    const u64 low=3ULL<<18,high=4ULL<<18,base=0x400000000000ULL;
    for (u64 mib=4608; mib<=5632; mib+=1024) {
        u64 pages=mib*256,span=pages+high-low;
        struct kvm_ept_adopt_state state={.sparse=true,.data_bytes=span<<12,.data_base=1ULL<<40,.window_bytes=64ULL<<20};
        struct kvm_mmu_page root={.ept_adopt=&state};
        struct kvm k={.nr=2,.arch={&state,&root},.slots={{base+(high<<12),high,pages-low},{base,0,low}}};
        assert(!kvm_ept_adopt_mapped(&k,state.data_bytes,true));
        assert(kvm_ept_adopt_mapped(&k,state.data_bytes,false)==-EXDEV);
        k.slots[0].userspace_addr-=1ULL<<30;
        assert(kvm_ept_adopt_mapped(&k,state.data_bytes,true)==-EXDEV);
        u32 *table=malloc(pages*4); assert(table); memset(table,0xff,pages*4);
        struct kvm_ept_sparse_check q={(uintptr_t)table,pages,0};
        assert(KVM_EPT_SPARSE_CHECK==0xc018aef9UL);
        table[low-1]=7; table[pages-1]=9;
        root.leaves[0]=(struct tdp_iter){low-1,state.data_base+(7<<12),1};
        root.leaves[1]=(struct tdp_iter){span-1,state.data_base+(9<<12),1};
        assert(!kvm_ept_sparse_check(&k,(uintptr_t)&q) && q.present==2);
        table[pages-1]=UINT32_MAX;
        assert(kvm_ept_sparse_check(&k,(uintptr_t)&q)==-EINVAL);
        table[pages-1]=8;
        assert(kvm_ept_sparse_check(&k,(uintptr_t)&q)==-EINVAL);
        table[pages-1]=9;root.leaves[1].gfn=low;
        assert(kvm_ept_sparse_check(&k,(uintptr_t)&q)==-EINVAL);
        root.leaves[1].gfn=span-1;root.leaves[1].level=2;
        assert(kvm_ept_sparse_check(&k,(uintptr_t)&q)==-EINVAL);
        free(table);
    }
}
'''
code=shim+function('virt/kvm/kvm_main.c','kvm_ept_adopt_mapped')+function('arch/x86/kvm/mmu/tdp_mmu.c','kvm_ept_sparse_check')+test
with tempfile.TemporaryDirectory() as tmp:
    exe=Path(tmp)/'test'
    subprocess.run(['cc','-Wall','-Werror','-O2','-x','c','-I'+str(source),'-o',exe,'-'],input=code,text=True,check=True)
    subprocess.run([exe],check=True)
print('Large sparse KVM slot geometry and transferred shared-root leaf checks passed')

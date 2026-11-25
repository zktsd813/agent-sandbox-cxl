"""Call the exact production debug ioctl function with host fixtures."""
from pathlib import Path
import hashlib,json,subprocess
here=Path(__file__).resolve().parent
k=here.parents[1]/'implementation/virtual_machine/.local/37-kvm/source'
s=(k/'arch/x86/kvm/mmu/tdp_mmu.c').read_text()
def take(name):
 start=s.index(name);brace=s.index('{',start);depth=1;end=brace+1
 while depth:
  depth+=(s[end]=='{')-(s[end]=='}');end+=1
 return s[start:end]
functions=[take('int kvm_ept_leaf_query_ioctl(')]
fixture=r'''
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include "include/uapi/linux/kvm_dax.h"
typedef uint64_t u64;typedef uint64_t gfn_t;
#define PAGE_SHIFT 12
#define PG_LEVEL_2M 2
#define CAP_SYS_ADMIN 1
#define __user
#define atomic_read(x) (*(x))
#define max(a,b) ((a)>(b)?(a):(b))
#define min(a,b) ((a)<(b)?(a):(b))
#define KVM_PAGES_PER_HPAGE(l) (1ULL << (9*((l)-1)))
#define VALID_PAGE(x) ((x)!=~0ULL)
#define IS_ERR(x) (!(x))
#define PTR_ERR(x) (-ENOMEM)
static bool admin=true;
static bool capable(int x) {(void)x;return admin;}
static void *memdup_user(void *p,size_t n) {void *q=malloc(n);if(q)memcpy(q,p,n);return q;}
static int copy_to_user(void *p,void *q,size_t n) {memcpy(p,q,n);return 0;}
#define kfree free
static void mutex_lock(int *p) {assert(!*p);*p=1;}
static void mutex_unlock(int *p) {assert(*p);*p=0;}
static bool mutex_trylock(int *p) {if(*p)return false;*p=1;return true;}
#define write_lock mutex_lock
#define write_unlock mutex_unlock
#define rcu_read_lock() ((void)0)
#define rcu_read_unlock() ((void)0)
struct entry {gfn_t gfn;u64 spte;int level;};
struct kvm_mmu_page {struct entry e[8];int n;struct kvm_mmu_page *link;};
struct mmu {struct {u64 hpa;} root;struct kvm_mmu_page *table;};
struct kvm_vcpu {int mutex;struct {struct mmu *mmu;} arch;};
struct kvm_ept_adopt_state {bool failed,released;u64 data_bytes;};
struct kvm {int slots_lock,online_vcpus,mmu_lock;struct {struct kvm_ept_adopt_state *ept_adopt;struct kvm_mmu_page *tdp_mmu_roots;} arch;struct kvm_vcpu cpu;};
static struct kvm_vcpu *kvm_get_vcpu(struct kvm *k,u64 i) {assert(i==0);return &k->cpu;}
struct tdp_iter {int at,level;gfn_t gfn;u64 old_spte;struct kvm_mmu_page *p;};
static bool step(struct tdp_iter *i,struct kvm_mmu_page *p,gfn_t start,gfn_t end) {
 while(i->at<p->n) {
  struct entry e=p->e[i->at++];
  if(e.gfn>=end || e.gfn+KVM_PAGES_PER_HPAGE(e.level)<=start)continue;
  i->level=e.level;i->gfn=e.gfn;i->old_spte=e.spte;i->p=p;return true;
 }return false;
}
#define tdp_root_for_each_pte(i,r,s,e) for((i).at=0;step(&(i),(r),(s),(e));)
#define tdp_mmu_for_each_pte(i,m,s,e) tdp_root_for_each_pte(i,(m)->table,s,e)
#define list_for_each_entry(p,h,member) for((p)=*(h);(p);(p)=(p)->member)
static bool is_shadow_present_pte(u64 spte) {return spte&1;}
static bool is_last_spte(u64 spte,int level) {return level==1 || (spte&128);}
static u64 spte_to_pfn(u64 spte) {return spte>>12;}
'''
main=r'''
int main(void) {
 _Static_assert(sizeof(struct kvm_ept_leaf_query)==4120,"ABI size");
 _Static_assert(KVM_EPT_LEAF_QUERY==0xd018aefd,"ABI command");
 struct kvm_ept_adopt_state s={.data_bytes=8ULL<<20};
 struct kvm_mmu_page root={.n=2,.e={{1024,(7000ULL<<12)|1,1},{1535,(9000ULL<<12)|1,1}}};
 struct mmu m={.root={.hpa=0x123000},.table=&root};
 struct kvm k={.online_vcpus=1,.arch={.ept_adopt=&s,.tdp_mmu_roots=&root},.cpu={.arch={.mmu=&m}}};
 struct kvm_ept_leaf_query q={.chunk=2};
 assert(kvm_ept_leaf_query_ioctl(&k,(unsigned long)&q)==0);
 assert(q.root==0x123000 && q.pfns[0]==7000 && q.pfns[511]==9000 && q.pfns[1]==~0ULL);
 assert(root.e[0].spte==((7000ULL<<12)|1));
 root.n=1;root.e[0]=(struct entry){0,(100000ULL<<12)|129,3};
 assert(kvm_ept_leaf_query_ioctl(&k,(unsigned long)&q)==0);
 for(int i=0;i<512;i++)assert(q.pfns[i]==100000+1024+(u64)i);
 m.root.hpa=~0ULL;assert(kvm_ept_leaf_query_ioctl(&k,(unsigned long)&q)==0);
 for(int i=0;i<512;i++)assert(q.pfns[i]==~0ULL);
 admin=false;assert(kvm_ept_leaf_query_ioctl(&k,(unsigned long)&q)==-EPERM);admin=true;
 s.released=true;assert(kvm_ept_leaf_query_ioctl(&k,(unsigned long)&q)==-EINVAL);s.released=false;
 k.cpu.mutex=1;assert(kvm_ept_leaf_query_ioctl(&k,(unsigned long)&q)==-EBUSY);k.cpu.mutex=0;
 assert(!k.slots_lock && !k.cpu.mutex && !k.mmu_lock);
 return 0;
}
'''
source=here/'kernel-functions.c';source.write_text(fixture+'\n'+'\n'.join(functions)+'\n'+main)
binary=here/'kernel-functions'
subprocess.run(['gcc','-O2','-Wall','-Wextra','-Wno-sign-compare','-Werror','-I'+str(k),str(source),'-o',str(binary)],check=True)
subprocess.run([str(binary)],check=True)
(here/'kernel-unit-check.json').write_text(json.dumps(dict(scope='exact production functions with fixture locks/iterator; no KVM/device access',functions={body.split('{')[0].strip():hashlib.sha256(body.encode()).hexdigest() for body in functions},checks=['ABI','4K boundary PFNs','1G leaf PFN offsets','absent root','CAP_SYS_ADMIN','released owner','busy vCPU','no query leaf mutation']),indent=2)+'\n')
binary.unlink()
print('Production KVM leaf query fixture checks passed')

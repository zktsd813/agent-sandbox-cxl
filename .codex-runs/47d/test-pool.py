"""Run the driver's allocation, bitmap/dirty copy, transfer and punch C on ordinary pages."""
from pathlib import Path
import subprocess
import tempfile
import argparse

src=(Path(__file__).resolve().parents[2]/'implementation/virtual_machine/e2pool/e2pool.c').read_text()
def section(first,after):
    return src[src.index(first):src.index(after)]

shim=r'''
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/types.h>
typedef uint32_t u32, __u32;
typedef uint64_t u64, __u64;
#define copy_from_user copy_to_user
#define u64_to_user_ptr(x) ((void *)(uintptr_t)(x))
#define kvmalloc_array(n,size,gfp) calloc((n)+1,size)
#define mb() __sync_synchronize()
#define clflushopt(p) ((void)(p))
#define clwb(p) ((void)(p))
#define for_each_set_bit(i,w,n) for ((i)=0;(i)<(n);(i)++) if (test_bit(i,w))
static void *memchr_inv(const void *p, int v, size_t n) {
    for (size_t i=0;i<n;i++) if (((unsigned char *)p)[i]!=v) return (char *)p+i;
    return NULL;
}
#define __user
#define GFP_KERNEL 0
#define U32_MAX UINT32_MAX
#define PAGE_SHIFT 12
#define PAGE_SIZE 4096
#define SZ_2M (2<<20)
#define BITS_TO_LONGS(n) (((n)+63)/64)
#define IS_ERR(p) (!(p))
#define PTR_ERR(p) (-ENOMEM)
#define READ_ONCE(v) (v)
#define FALLOC_FL_KEEP_SIZE 1
#define FALLOC_FL_PUNCH_HOLE 2
#define array_size(a,b) ((a)*(b))
#define swap(a,b) do { __typeof__(a) tmp=a; a=b; b=tmp; } while(0)
#define min(a,b) ((a)<(b)?(a):(b))
static unsigned long next_bit(unsigned long *, unsigned long, unsigned long, bool);
#define for_each_set_bitrange(i,j,w,n) for(i=next_bit(w,n,0,true), j=next_bit(w,n,i,false); \
    i<(n); i=next_bit(w,n,j,true), j=next_bit(w,n,i,false))
#define bitmap_empty(w,n) (!bitmap_weight(w,n))
#define bitmap_free free
#define kvfree free
#define ktime_get_ns() 0
#define mutex_lock(p) ((void)(p))
#define mutex_trylock(p) 1
#define cond_resched() ((void)0)
#define min_t(t,a,b) ((a)<(b)?(a):(b))
#define mutex_unlock(p) ((void)(p))
#define clflush_cache_range(p,s) ((void)(p))
static loff_t unmapped_start, unmapped_len;
#define unmap_mapping_range(m,o,n,c) do { (void)(m); unmapped_start=(o); unmapped_len=(n); } while(0)
#define copy_page(d,s) memcpy(d,s,PAGE_SIZE)
#define clear_page(p) memset(p,0,PAGE_SIZE)
struct page { unsigned char data[PAGE_SIZE]; };
#define page_address(p) ((p)->data)
#define put_page(p) free(p)
#define alloc_page(gfp) calloc(1,sizeof(struct page))
struct file { void *private_data,*f_mapping; loff_t size; };
#define file_inode(f) (f)
#define i_size_read(f) ((f)->size)
struct mutex {int dummy;};
static struct mutex pool_lock;
static struct ram *ram_ids[8];
#define idr_find(ids,id) ram_ids[id]
static u64 tags[2][2048], *booking;
static u32 busy_count;
static bool lock_stats=true;
static unsigned long *available,*busy,*virgin;
static long dma_pages,cpu_pages;
#define atomic64_add(n,p) (*(p) += (n))
static int scrub_calls;
static bool dma_zero(u32 slot,size_t len) {scrub_calls++;return false;}
static u32 capacity,cursor,free_pages_count,reserved;
static unsigned char memory[2048][PAGE_SIZE];
static void *address(u32 s) {return memory[s];}
static int test_bit(u32 i, const unsigned long *w) {return !!(w[i/64] & (1UL<<(i%64)));}
static void __set_bit(u32 i, unsigned long *w) {w[i/64] |= 1UL<<(i%64);}
static void __clear_bit(u32 i, unsigned long *w) {w[i/64] &= ~(1UL<<(i%64));}
static void bitmap_set(unsigned long *w,u32 a,u32 n) {while(n--) __set_bit(a++,w);}
static void bitmap_clear(unsigned long *w,u32 a,u32 n) {while(n--) __clear_bit(a++,w);}
static unsigned long next_bit(unsigned long *bits,unsigned long n,unsigned long start,bool set) {
    while(start<n && test_bit(start,bits)!=set) start++;
    return start;
}
#define find_next_bit(bits,n,start) next_bit(bits,n,start,true)
#define find_first_bit(bits,n) next_bit(bits,n,0,true)
#define find_next_zero_bit(bits,n,start) next_bit(bits,n,start,false)
static u32 find_next_bit_wrap(unsigned long *w,u32 n,u32 start) {
    for(u32 j=0;j<n;j++){u32 i=(j+start)%n;if(test_bit(i,w))return i;} return n;
}
static void bitmap_fill(unsigned long *w,u32 n) { bitmap_set(w,0,n); }
static u32 bitmap_weight(unsigned long *w,u32 n) {u32 sum=0; for(u32 i=0;i<n;i++)sum+=test_bit(i,w);return sum;}
static void bitmap_zero(unsigned long *w,u32 n) {memset(w,0,BITS_TO_LONGS(n)*8);}
static void bitmap_or(unsigned long *w,unsigned long *a,unsigned long *b,u32 n) {
    for(u32 i=0;i<BITS_TO_LONGS(n);i++)w[i]=a[i]|b[i];
}
static void *vmemdup_user(void *src,size_t n) {void *p=malloc(n+1);if(n && p)memcpy(p,src,n);return p;}
static int copy_to_user(void *dst,void *src,size_t n) {memcpy(dst,src,n);return 0;}
'''
check=r'''
static void copy_window(struct file *f) {
    struct ram *r=f->private_data;
    for(u32 j=0;j<r->plan_count;j++) {
        u32 i=r->plan[j];
        copy_page(address(r->slot[i]),page_address(r->dram[i-r->n0]));
    }
    assert(!ram_ioctl(f,COPY_DONE,0));
}
static void round_trip(bool high) {
    unsigned long avail[2][32]={}, occupied[2][32]={};
    unsigned long fresh[2][32]={};
    u32 table[1024], a_slots[1024];
    u32 *b_slots=malloc(sizeof(table));
    struct page *a_pages[512]={}, *b_pages[512]={};
    unsigned long ac=1,bc=1,mask[8]={},dirty[16]={};
    u32 start=high?512:0, cxl=high?1:513;
    struct ram a={.pages=1024,.n0=start,.n0pages=512,.slot=a_slots,.dram=a_pages,.local_chunks=&ac};
    struct ram b={.pages=1024,.n0=start,.n0pages=512,.slot=b_slots,.dram=b_pages,.local_chunks=&bc};
    struct file af={.private_data=&a,.size=4<<20},bf={.private_data=&b,.size=4<<20};
    unsigned long local[2][8]={}, cached[2][16]={}, changed[2][16]={}, record[16]={};
    a.local_dirty=local[0];a.cached=cached[0];a.changed=changed[0];
    b.local_dirty=local[1];b.cached=cached[1];b.changed=changed[1];
    unsigned long late[2][16]={}, remap[2][16]={}, unbooked[2][16]={}, mapped[2][16]={};
    a.late=late[0]; a.remapped=remap[0]; a.unbooked=unbooked[0]; a.mapped=mapped[0];
    b.late=late[1]; b.remapped=remap[1]; b.unbooked=unbooked[1]; b.mapped=mapped[1];
    a.id=1; b.id=2; ram_ids[1]=&a; ram_ids[2]=&b;
    busy_count=0; memset(tags,0,sizeof(tags)); booking=tags[0];
    struct transfer x={(uintptr_t)table,(uintptr_t)record};
    capacity=2048; free_pages_count=1024; reserved=cursor=0; available=avail[0]; busy=occupied[0]; virgin=fresh[0];
    memset(a_slots,0xff,sizeof a_slots); memset(b_slots,0xff,sizeof(table));
    for(u32 i=0;i<capacity;i++){ __set_bit(i,avail[i/1024]); __set_bit(i,fresh[i/1024]); }
    memset(memory,0xa5,sizeof(memory));
    assert(!allocate(&a,cxl,false));
    for(u32 j=0;j<PAGE_SIZE;j++)assert(!memory[a.slot[cxl]][j]);
    memset(address(a.slot[cxl]),'C',PAGE_SIZE);
    for(u32 i=0;i<4;i++){a_pages[i]=alloc_page(0);if (i!=2) memset(a_pages[i]->data,'1'+i,PAGE_SIZE);}
    assert(!ram_ioctl(&af,RESERVE,0) && reserved==512);
    __set_bit(0,mask);__set_bit(3,mask);
    assert(ram_ioctl(&af,PRECOPY,(unsigned long)mask)==2 && reserved==510);
    copy_window(&af);
    assert(ram_ioctl(&af,WRITEBACK,0)==2);
    a.dram_count=4;
    assert(!ram_ioctl(&af,PRELOG,(unsigned long)&x));
    unsigned long pre[16]; memcpy(pre,record,sizeof(pre));
    u32 source_busy=busy_count;
    busy_count=0; booking=tags[1]; available=avail[1]; busy=occupied[1];
    assert(!ram_ioctl(&bf,STANDBY,0));
    assert(!ram_ioctl(&bf,STAGE_TABLE,(unsigned long)table) && !busy_count);
    assert(ram_ioctl(&bf,ACQUIRE,0)==-EBUSY);
    booking=tags[0]; busy_count=source_busy; available=avail[0]; busy=occupied[0];
    assert(!punch(&af,3,(loff_t)cxl*PAGE_SIZE,PAGE_SIZE));
    assert(!allocate(&a,cxl+1,false));  /* returned home reused by another logical page */
    memset(address(a.slot[cxl+1]),'C',PAGE_SIZE);
    a_pages[0]->data[0]='X'; a_pages[1]->data[0]='Y';
    __set_bit(start+1,dirty);
    assert(!ram_ioctl(&af,HOST_DIRTY,(unsigned long)dirty));
    bitmap_zero(dirty,1024); __set_bit(start,dirty); __set_bit(cxl+1,dirty);
    unsigned long local_chunks=0;
    assert(!ram_ioctl(&af,REVOKE,(unsigned long)&local_chunks) && local_chunks==1);
    assert(ram_ioctl(&af,FINISH,(unsigned long)dirty)==2);
    copy_window(&af);
    assert(ram_ioctl(&af,TABLE,(unsigned long)&x)==-EBUSY);
    assert(ram_ioctl(&af,WRITEBACK,0)==3);
    unsigned long edits[16]={}, late_log[16];
    u64 q[]={ (uintptr_t)table,(uintptr_t)record,(uintptr_t)edits };
    assert(ram_ioctl(&af,DELTA_TABLE,(unsigned long)q)==3);
    assert(ram_ioctl(&af,LATE,(unsigned long)late_log)==0);
    assert(table[cxl]==NONE && table[start+2]==NONE && bitmap_weight(record,1024)==4);
    assert(bitmap_weight(edits,1024)==3 && test_bit(cxl,edits) && test_bit(cxl+1,edits));
    assert(!test_bit(cxl,late_log) && test_bit(cxl+1,late_log));
    assert(!ram_ioctl(&af,DETACH,0) && !reserved && free_pages_count==1020);
    u32 source_free=free_pages_count;
    available=avail[1]; busy=occupied[1]; virgin=fresh[1]; free_pages_count=1024; cursor=1024;
    booking=tags[1]; assert(!busy_count);
    struct slot_edit delta[3]; u32 nr=0;
    for(u32 i=0;i<1024;i++) if(test_bit(i,edits)) delta[nr++]=(struct slot_edit){i,table[i]};
    for(u32 i=0;i<16;i++) record[i]=(record[i] & ~pre[i]) | late_log[i];
    u64 iq[]={ (uintptr_t)delta,nr,(uintptr_t)record };
    assert(!ram_ioctl(&bf,IMPORT_DELTA,(unsigned long)iq) && b.frozen && busy_count==4);
    assert(!memcmp(table,b.slot,sizeof(table)));
    assert(ram_ioctl(&bf,IMPORT,(unsigned long)&x)==-EBUSY);
    assert(ram_ioctl(&bf,ACQUIRE,0)==3);
    assert(!ram_ioctl(&bf,PROMOTE,start/512));
    assert(b_pages[0]->data[0]=='X' && b_pages[1]->data[0]=='Y' && !b_pages[2] && b_pages[3]->data[0]=='4');
    assert(punch(&bf,3,(loff_t)start*PAGE_SIZE,PAGE_SIZE)==-EINVAL);
    assert(memory[table[cxl+1]][0]=='C' && !punch(&bf,3,(loff_t)(cxl+1)*PAGE_SIZE,PAGE_SIZE));
    for(u32 i=0;i<PAGE_SIZE;i++)assert(!memory[table[cxl+1]][i]);
    assert(source_free+free_pages_count==capacity && b.returned==4);
    u64 metrics[3]={};
    assert(!ram_ioctl(&bf,LOCK_STATS,(unsigned long)metrics));
    assert(metrics[0]==4 && !metrics[1]);
    drop_dram(&b); free(b.slot);
    booking=tags[0]; busy=occupied[0];
    assert(a.slot_state==SLOTS_RETIRED && a.held==4);
    available=avail[0];
    u32 adopted=a.slot[cxl+1];
    struct ram next={.id=3,.slot=&adopted,.slot_state=SLOTS_PRE};
    ram_ids[3]=&next;
    assert(book_slot(&next,0,false) && a.held==3 && next.held==1);
    cancel_stage(&a);
    assert(!a.held && test_bit(adopted,busy) && booking[adopted]==tag(&next,0));
}
static void reuse_run(void) {
    unsigned long avail[16]={}, occupied[16]={}, fresh[16]={};
    u32 slots[1024];
    struct ram r={.pages=1024,.slot=slots};
    struct file f={.private_data=&r,.size=sizeof(memory)/2};
    unsigned long mapped[16]={}; r.mapped=mapped; busy_count=0; booking=tags[0];
    unsigned long cached[16]={},changed[16]={};r.cached=cached;r.changed=changed;
    capacity=free_pages_count=1024; cursor=reserved=0;
    available=avail; busy=occupied; virgin=fresh;
    bitmap_set(available,0,capacity); bitmap_set(virgin,0,capacity);
    memset(slots,0xff,sizeof slots);
    for(u32 i=0;i<1024;i++) {
        assert(!allocate(&r,i,false));
        memset(address(slots[i]),0xb6,PAGE_SIZE);
    }
    int calls=scrub_calls;
    long returned=cpu_pages;
    assert(!punch(&f,3,0,f.size));
    assert(scrub_calls==calls+2 && cpu_pages==returned+1024 && dma_pages==0);
    assert(r.returned==1024 && free_pages_count==capacity);
    for(u32 i=0;i<1024;i++) {
        assert(!allocate(&r,i,false));
        for(u32 j=0;j<PAGE_SIZE;j++) assert(!memory[slots[i]][j]);
    }
    assert(scrub_calls==calls+2 && !free_pages_count);
}
static void revoke_local_only(void) {
    unsigned long chunks=6, snapshot=0;
    struct ram r={.n0=512,.n0pages=2048,.copied=true,.local_chunks=&chunks};
    struct file f={.private_data=&r};
    assert(!ram_ioctl(&f,REVOKE,(unsigned long)&snapshot) && snapshot==6);
    assert(unmapped_start==2*SZ_2M && unmapped_len==2*SZ_2M);
    r.stopped=false; chunks=0; unmapped_len=-1;
    assert(!ram_ioctl(&f,REVOKE,(unsigned long)&snapshot) && !snapshot && unmapped_len==-1);
}
static void displaced_pre(void) {
    unsigned long avail[32]={}, occupied[32]={}, fresh[32]={}, bits[16]={}, maps[16]={}, miss[16]={};
    struct ram r={.id=3,.pages=1024,.slot=malloc(4096),.mapped=maps,.unbooked=miss,.changed=bits};
    u32 slots[1024]; memset(slots,0xff,sizeof(slots)); slots[0]=3; slots[9]=7;
    ram_ids[3]=&r; virgin=fresh; available=avail; busy=occupied; booking=tags[0]; busy_count=0;
    assert(!stage_table(&r,(uintptr_t)slots) && r.held==2);
    u32 loan[]={3,1,0};
    assert(!transfer_free(TAKE_FREE,loan) && test_bit(0,miss));
    struct slot_edit edit[]={{0,7},{9,8}};
    assert(!commit_table(&r,edit,2,(uintptr_t)bits) && busy_count==2);
    assert(test_bit(3,avail) && test_bit(7,busy) && test_bit(8,busy));
    assert(transfer_free(TAKE_FREE,(u32[]){7,1,0})==-EINVAL);
    free(r.slot);
}
static void failed_delta_and_full_import(void) {
    unsigned long avail[32]={}, occupied[32]={}, dirty[16]={}, maps[16]={}, miss[16]={};
    struct ram r={.id=4,.pages=1024,.slot=malloc(4096),.mapped=maps,.unbooked=miss,
                  .changed=dirty,.frozen=true};
    struct file f={.private_data=&r};
    ram_ids[4]=&r; available=avail; busy=occupied; booking=tags[0]; busy_count=0;
    memset(booking,0,sizeof(tags[0]));
    u32 slots[1024]; memset(slots,0xff,sizeof(slots)); slots[7]=5; slots[9]=6;
    struct transfer x={(uintptr_t)slots,(uintptr_t)dirty};
    assert(!ram_ioctl(&f,STAGE_TABLE,(uintptr_t)slots));
    struct slot_edit conflict={9,5};
    u64 q[]={ (uintptr_t)&conflict,1,(uintptr_t)dirty };
    assert(ram_ioctl(&f,IMPORT_DELTA,(uintptr_t)q)==-EINVAL);
    assert(!r.held && !busy_count && !test_bit(5,busy) && !test_bit(6,busy));
    assert(ram_ioctl(&f,ACQUIRE,0)==-EBUSY);
    assert(!ram_ioctl(&f,IMPORT,(uintptr_t)&x) && r.held==2 && busy_count==2);
    free(r.slot);
}
int main(void) {round_trip(false);round_trip(true);reuse_run();revoke_local_only();displaced_pre();failed_delta_and_full_import();return 0;}
'''
body=(section('#define NONE','static DEFINE_MUTEX')+section('enum slot_state','static void *address')+
      section('static bool scrub_slots','static u64 tag')+section('static u64 tag','static vm_fault_t ram_fault')+section('static long punch','static int release(')+section('static int transfer_free','static long create'))
parser=argparse.ArgumentParser()
parser.add_argument('--binary',type=Path,help='retain a static test executable for TCG')
args=parser.parse_args()
with tempfile.TemporaryDirectory() as tmp:
    exe=args.binary or Path(tmp)/'pool'
    subprocess.run(['cc','-static','-x','c','-std=gnu11','-O2','-Wall','-Werror','-o',exe,'-'],
                   input=shim+body+check,text=True,check=True)
    subprocess.run([exe],check=True)
print('PRE, delta import and displaced PRE booking passed. Both node-zero layouts passed bitmap, dirty recopy, transfer, promotion, scrub and pool conservation; 1,024 returned slots coalesced into two scrubs and were clean on reuse')

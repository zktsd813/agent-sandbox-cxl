"""Run the driver's allocation, bitmap/dirty copy, transfer and punch C on ordinary pages."""
from pathlib import Path
import subprocess
import tempfile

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
typedef uint32_t u32;
typedef uint64_t u64, __u64;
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
#define bitmap_free free
#define kvfree free
#define ktime_get_ns() 0
#define mutex_lock(p) ((void)(p))
#define mutex_trylock(p) 1
#define cond_resched() ((void)0)
#define min_t(t,a,b) ((a)<(b)?(a):(b))
#define mutex_unlock(p) ((void)(p))
#define clflush_cache_range(p,s) ((void)(p))
#define unmap_mapping_range(m,o,n,c) ((void)(m))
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
static bool lock_stats=true;
static unsigned long *available,*busy;
static u32 capacity,cursor,free_pages_count,reserved;
static unsigned char memory[2048][PAGE_SIZE];
static void *address(u32 s) {return memory[s];}
static int test_bit(u32 i, const unsigned long *w) {return !!(w[i/64] & (1UL<<(i%64)));}
static void __set_bit(u32 i, unsigned long *w) {w[i/64] |= 1UL<<(i%64);}
static void __clear_bit(u32 i, unsigned long *w) {w[i/64] &= ~(1UL<<(i%64));}
static int test_and_set_bit(u32 i,unsigned long *w) {int b=test_bit(i,w); __set_bit(i,w); return b;}
static u32 find_next_bit_wrap(unsigned long *w,u32 n,u32 start) {
    for(u32 j=0;j<n;j++){u32 i=(j+start)%n;if(test_bit(i,w))return i;} return n;
}
static unsigned long *bitmap_zalloc(u32 n,int gfp) {return calloc(BITS_TO_LONGS(n),8);}
static void bitmap_zero(unsigned long *w,u32 n) {memset(w,0,BITS_TO_LONGS(n)*8);}
static bool bitmap_intersects(unsigned long *a,unsigned long *b,u32 n) {
    for(u32 i=0;i<BITS_TO_LONGS(n);i++) if(a[i]&b[i]) return true;
    return false;
}
static void bitmap_or(unsigned long *w,unsigned long *a,unsigned long *b,u32 n) {
    for(u32 i=0;i<BITS_TO_LONGS(n);i++)w[i]=a[i]|b[i];
}
static void *vmemdup_user(void *src,size_t n) {void *p=malloc(n);return p?memcpy(p,src,n):NULL;}
static int copy_to_user(void *dst,void *src,size_t n) {memcpy(dst,src,n);return 0;}
'''
check=r'''
static void round_trip(bool high) {
    unsigned long avail[2][32]={}, occupied[2][32]={};
    u32 table[1024], a_slots[1024], b_slots[1024];
    struct page *a_pages[512]={}, *b_pages[512]={};
    unsigned long ac=1,bc=1,mask[8]={},dirty[16]={};
    u32 start=high?512:0, cxl=high?1:513;
    struct ram a={.pages=1024,.n0=start,.n0pages=512,.slot=a_slots,.dram=a_pages,.local_chunks=&ac};
    struct ram b={.pages=1024,.n0=start,.n0pages=512,.slot=b_slots,.dram=b_pages,.local_chunks=&bc};
    struct file af={.private_data=&a,.size=4<<20},bf={.private_data=&b,.size=4<<20};
    capacity=2048; free_pages_count=1024; reserved=cursor=0; available=avail[0]; busy=occupied[0];
    memset(a_slots,0xff,sizeof a_slots); memset(b_slots,0xff,sizeof b_slots);
    for(u32 i=0;i<capacity;i++)__set_bit(i,avail[i/1024]);
    assert(!allocate(&a,cxl)); memset(address(a.slot[cxl]),'C',PAGE_SIZE);
    for(u32 i=0;i<4;i++){a_pages[i]=alloc_page(0);memset(a_pages[i]->data,'1'+i,PAGE_SIZE);}
    assert(!ram_ioctl(&af,RESERVE,0) && reserved==512);
    __set_bit(0,mask);__set_bit(3,mask);
    assert(ram_ioctl(&af,PRECOPY,(unsigned long)mask)==2 && reserved==510);
    a_pages[0]->data[0]='X'; a_pages[1]->data[0]='Y';
    __set_bit(start,dirty);__set_bit(start+1,dirty);
    assert(ram_ioctl(&af,FINISH,(unsigned long)dirty)==2);
    assert(!ram_ioctl(&af,TABLE,(unsigned long)table) && table[start+2]==NONE);
    assert(!ram_ioctl(&af,DETACH,0) && !reserved && free_pages_count==1020);
    u32 source_free=free_pages_count;
    available=avail[1]; busy=occupied[1]; free_pages_count=1024; cursor=1024;
    assert(!ram_ioctl(&bf,STANDBY,0));
    assert(!ram_ioctl(&bf,IMPORT,(unsigned long)table));
    assert(!ram_ioctl(&bf,PROMOTE_CHECK,start/512));
    assert(b_pages[0]->data[0]=='X' && b_pages[1]->data[0]=='Y' && !b_pages[2] && b_pages[3]->data[0]=='4');
    assert(punch(&bf,3,(loff_t)start*PAGE_SIZE,PAGE_SIZE)==-EINVAL);
    assert(memory[table[cxl]][0]=='C' && !punch(&bf,3,(loff_t)cxl*PAGE_SIZE,PAGE_SIZE));
    for(u32 i=0;i<PAGE_SIZE;i++)assert(!memory[table[cxl]][i]);
    assert(source_free+free_pages_count==capacity && b.returned==4);
    u64 metrics[3]={};
    assert(!ram_ioctl(&bf,LOCK_STATS,(unsigned long)metrics));
    assert(metrics[0]==4 && !metrics[1]);
    drop_dram(&b);
}
int main(void) {round_trip(false);round_trip(true);return 0;}
'''
body=(section('#define NONE','static DEFINE_MUTEX')+section('struct ram {','static void *address')+
      section('static void lock_home','static vm_fault_t ram_fault')+section('static long punch','static int release('))
with tempfile.TemporaryDirectory() as tmp:
    exe=Path(tmp)/'pool'
    subprocess.run(['cc','-x','c','-std=gnu11','-O2','-Wall','-Werror','-o',exe,'-'],
                   input=shim+body+check,text=True,check=True)
    subprocess.run([exe],check=True)
print('Both node-zero layouts passed bitmap, dirty recopy, transfer, promotion, scrub and pool conservation')

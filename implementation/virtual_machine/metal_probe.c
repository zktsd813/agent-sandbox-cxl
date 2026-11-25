// SPDX-License-Identifier: Apache-2.0
/* Persistent mapping: no cache instruction is issued by read/fill. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <cpuid.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <linux/idxd.h>
#include <stdatomic.h>
static uint64_t ns(void) {struct timespec t;clock_gettime(CLOCK_MONOTONIC_RAW,&t);return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;}
static uint64_t clean(void *p,size_t n,int inv) {
    uint64_t lines=0;
    for(size_t i=0;i<n;i+=64) {
        if(inv) __asm__ volatile("clflushopt (%0)"::"r"((char*)p+i):"memory");
        else __asm__ volatile("clwb (%0)"::"r"((char*)p+i):"memory");
        lines++;
    }
    if(inv) __asm__ volatile("mfence":::"memory");else __asm__ volatile("sfence":::"memory");
    return lines;
}
static uint64_t number(const char *s) {char *end;errno=0;uint64_t n=strtoull(s,&end,0);if(errno||*end||!s[0]||s[0]=='-'){fprintf(stderr,"invalid number\n");exit(2);}return n;}
/* Operator-only command. CPU tests never open a device or write sysfs. */
static uint64_t cpu_ns(void) {struct timespec t;clock_gettime(CLOCK_THREAD_CPUTIME_ID,&t);return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;}
static int require_attr(const char *base,const char *name,const char *want) {
    char path[256],value[128];snprintf(path,sizeof(path),"%s/%s",base,name);
    FILE *f=fopen(path,"r");if(!f)return -1;
    int ok=fgets(value,sizeof(value),f)!=NULL;fclose(f);if(!ok)return -1;
    value[strcspn(value,"\n")]=0;return strcmp(value,want)?-1:0;
}
static int dsa_invalidate(void *target,size_t bytes,const char *path) {
    const char *prefix="/dev/dsa/wq0.";size_t n=strlen(prefix);
    if(strncmp(path,prefix,n)||!path[n])return -1;
    for(const char *c=path+n;*c;c++)if(*c<'0'||*c>'9')return -1;
    unsigned a,b,c,d;if(!__get_cpuid_count(7,0,&a,&b,&c,&d)||!(c&(1u<<28)))return -1;
    char base[256];snprintf(base,sizeof(base),"/sys/bus/dsa/devices/%s",path+9);
    if(require_attr("/sys/bus/dsa/devices/dsa0","numa_node","0")||
       require_attr(base,"mode","dedicated")||require_attr(base,"type","user")||
       require_attr(base,"state","enabled")||require_attr(base,"block_on_fault","1"))return -1;
    int fd=open(path,O_RDWR|O_CLOEXEC);if(fd<0)return -1;
    void *portal=mmap(NULL,4096,PROT_WRITE,MAP_SHARED,fd,0);
    if(portal==MAP_FAILED){close(fd);return -1;}
    struct dsa_hw_desc desc __attribute__((aligned(64)));
    struct dsa_completion_record done __attribute__((aligned(64)));
    int rc=0;
    for(size_t off=0;off<bytes;off+=2*1024*1024) {
        size_t size=bytes-off;if(size>2*1024*1024)size=2*1024*1024;
        memset(&desc,0,sizeof(desc));memset(&done,0,sizeof(done));
        desc.opcode=DSA_OPCODE_CFLUSH;desc.flags=IDXD_OP_FLAG_BOF|IDXD_OP_FLAG_CRAV|IDXD_OP_FLAG_RCR;
        desc.completion_addr=(uintptr_t)&done;desc.dst_addr=(uintptr_t)target+off;desc.xfer_size=size;
        uint64_t start=ns();__asm__ volatile("sfence\n\tmovdir64b (%1), %0"::"r"(portal),"r"(&desc):"memory");
        uint64_t delay=size*271000000ULL/(1ULL<<30)*4/5;
        struct timespec req={.tv_sec=0,.tv_nsec=delay};while(nanosleep(&req,&req)&&errno==EINTR){}
        while(!(done.status&0x7f)&&ns()-start<30000000000ULL) {
            req=(struct timespec){.tv_sec=0,.tv_nsec=50000};while(nanosleep(&req,&req)&&errno==EINTR){}
        }
        atomic_thread_fence(memory_order_acquire);
        if((done.status&0x7f)!=DSA_COMP_SUCCESS||done.bytes_completed!=0) {
            fprintf(stderr,"DSA flush failed status=%u bytes=%u\n",done.status,done.bytes_completed);rc=-1;break;
        }
    }
    /* close+unmap drains the dedicated WQ before completion/target storage dies. */
    munmap(portal,4096);close(fd);return rc;
}
int main(int argc,char **argv) {
    if(argc!=4){fprintf(stderr,"usage: metal-probe FILE OFFSET BYTES (stdin: fill N/read/wb/inv/bench/quit)\n");return 2;}
    uint64_t off=number(argv[2]),bytes=number(argv[3]);
    if(!bytes||bytes>64*1024*1024||((off|bytes)&4095)||off+bytes<off)return 2;
    unsigned a,b,c,d;if(!__get_cpuid_count(7,0,&a,&b,&c,&d)||(b&(3u<<23))!=(3u<<23))return 2;
    int fd=open(argv[1],O_RDWR|O_CLOEXEC);struct stat st;
    if(fd<0||fstat(fd,&st)){perror("open");return 1;}
    if(S_ISREG(st.st_mode)&&off+bytes>(uint64_t)st.st_size)return 2;
    volatile uint64_t *p=mmap(NULL,bytes,PROT_READ|PROT_WRITE,MAP_SHARED,fd,off);
    if(p==MAP_FAILED){perror("mmap");return 1;}close(fd);
    puts("{\"ready\":true}");fflush(stdout);
    char line[128];
    while(fgets(line,sizeof(line),stdin)) {
        line[strcspn(line,"\n")]=0;uint64_t start=ns(),start_cpu=cpu_ns(),lines=0,value=0;
        if(!strncmp(line,"fill ",5)){value=number(line+5);for(size_t i=0;i<bytes/8;i++)p[i]=value^i;}
        else if(!strncmp(line,"dsa-inv ",8)){if(dsa_invalidate((void*)p,bytes,line+8))return 1;lines=bytes/64;}
        else if(!strcmp(line,"zero")){memset((void*)p,0,bytes);}
        else if(!strcmp(line,"read")) {
            value=p[0];uint64_t errors=0;for(size_t i=0;i<bytes/8;i++)if(p[i]!=(value^i))errors++;
            printf("{\"op\":\"read\",\"value\":%"PRIu64",\"errors\":%"PRIu64",\"ns\":%"PRIu64"}\n",value,errors,ns()-start);fflush(stdout);continue;
        } else if(!strcmp(line,"wb")||!strcmp(line,"inv"))lines=clean((void*)p,bytes,!strcmp(line,"inv"));
        else if(!strcmp(line,"bench")) {
            for(size_t n=4096;n<=bytes;n*=2) {
                for(int inv=0;inv<2;inv++) {
                    for(size_t i=0;i<n/8;i+=8)p[i]=i;
                    start=ns();uint64_t emitted=clean((void*)p,n,inv),elapsed=ns()-start;
                    printf("{\"op\":\"%s\",\"bytes\":%zu,\"lines\":%"PRIu64",\"ns\":%"PRIu64",\"GB_s\":%.6f}\n",inv?"clflushopt+mfence":"clwb+sfence",n,emitted,elapsed,(double)n/(elapsed?elapsed:1));
                }
                start=ns();for(size_t i=0;i<n/8;i++)value+=p[i];uint64_t read_ns=ns()-start;
                start=ns();for(size_t i=0;i<n/8;i++)p[i]=i;uint64_t write_ns=ns()-start;
                printf("{\"op\":\"bandwidth\",\"bytes\":%zu,\"read_ns\":%"PRIu64",\"write_ns\":%"PRIu64",\"sum\":%"PRIu64"}\n",n,read_ns,write_ns,value);
            }
            /* Serial dependent 64-byte pointer chase, then uncached store+fence. */
            for(size_t i=0;i<bytes/64;i++)p[i*8]=((i+1)%(bytes/64))*8;
            clean((void*)p,bytes,1);size_t index=0;start=ns();
            for(size_t i=0;i<100000;i++)index=p[index];
            uint64_t elapsed=ns()-start;
            start=ns();for(size_t i=0;i<1000;i++){p[0]=i;clean((void*)p,64,0);}uint64_t store_ns=ns()-start;
            printf("{\"op\":\"latency\",\"dependent_load_ns\":%.3f,\"store_clwb_sfence_ns\":%.3f,\"index\":%zu}\n",elapsed/100000.,store_ns/1000.,index);
            puts("{\"bench_done\":true}");fflush(stdout);continue;
        } else if(!strcmp(line,"quit"))break;else {fprintf(stderr,"unknown command\n");return 2;}
        printf("{\"op\":\"%s\",\"lines\":%"PRIu64",\"ns\":%"PRIu64",\"cpu_ns\":%"PRIu64"}\n",line,lines,ns()-start,cpu_ns()-start_cpu);fflush(stdout);
    }
    munmap((void*)p,bytes);return 0;
}

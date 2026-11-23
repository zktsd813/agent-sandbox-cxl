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
        line[strcspn(line,"\n")]=0;uint64_t start=ns(),lines=0,value=0;
        if(!strncmp(line,"fill ",5)){value=number(line+5);for(size_t i=0;i<bytes/8;i++)p[i]=value^i;}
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
        printf("{\"op\":\"%s\",\"lines\":%"PRIu64",\"ns\":%"PRIu64"}\n",line,lines,ns()-start);fflush(stdout);
    }
    munmap((void*)p,bytes);return 0;
}

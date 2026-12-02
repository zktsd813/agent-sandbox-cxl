/* Guest helpers for bare-metal NUMA, heartbeat and node 0 timing. */
#define _GNU_SOURCE
#include <inttypes.h>
#include <cpuid.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/futex.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <sys/io.h>
#include <time.h>
#include <unistd.h>
#include CXL_KVM_DAX_HEADER

static void die(const char *message)
{
    perror(message);
    exit(1);
}

static int env_enabled(const char *name)
{
    const char *value = getenv(name);
    return value && !strcmp(value, "1");
}


static uint64_t monotonic_ns(void)
{
    struct timespec t;
    if(clock_gettime(CLOCK_MONOTONIC,&t))die("clock_gettime monotonic ns");
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}

#define HB_MAGIC UINT64_C(0x48424d4943524f56)
struct smp_cpu {
    _Atomic uint64_t sequence, acknowledged, timer, ipi, ping, reserved[3];
};
struct heartbeat {
    _Atomic uint64_t magic, sequence, epoch, acknowledged, reserved[2];
    _Atomic uint64_t clock_ns, reserved_clock;
    _Atomic uint64_t tsc, reserved_tsc;
    _Atomic uint64_t ack_tsc, ack_epoch;
    /* Guest workload fields; offsets are shared with the lab ACK observer. */
    _Atomic uint64_t working_set_bytes, available_bytes, instance_id;
    _Atomic uint64_t first_sweep_ns, warm_sweep_ns, warm_done;
    struct smp_cpu cpus[KVM_EPT_MAX_VCPUS];
    _Atomic uint64_t epoch_detect_tsc, writers_ready_tsc;
};
_Static_assert(sizeof(struct heartbeat) <= 4096, "heartbeat page");

static void bench_print_json_string(const char *value)
{
    putchar('"');
    for (const unsigned char *p = (const unsigned char *)value; *p; p++) {
        if (*p == '"' || *p == '\\') printf("\\%c", *p);
        else if (*p < 0x20) printf("\\u%04x", *p);
        else putchar(*p);
    }
    putchar('"');
}

static uint64_t sample_tsc(void)
{
    unsigned low, high;
    __asm__ __volatile__("lfence; rdtsc" : "=a"(low), "=d"(high) :: "memory");
    return ((uint64_t)high << 32) | low;
}

/* One memory writer and one futex ring thread
 * pinned to each CPU. Writers keep every vCPU busy; ring wakeups exercise IPIs. */
static struct heartbeat *smp_hb;
static unsigned smp_count;
static _Atomic int smp_turn[KVM_EPT_MAX_VCPUS];
static void smp_pin(unsigned cpu)
{
    cpu_set_t mask; CPU_ZERO(&mask); CPU_SET(cpu, &mask);
    if (sched_setaffinity(0, sizeof(mask), &mask)) die("SMP CPU affinity");
}
static void *smp_ping(void *arg)
{
    unsigned cpu = (uintptr_t)arg, next = (cpu + 1) % smp_count;
    smp_pin(cpu);
    for (;;) {
        while (!atomic_load_explicit(&smp_turn[cpu], memory_order_acquire))
            syscall(SYS_futex, &smp_turn[cpu], FUTEX_WAIT_PRIVATE, 0, NULL);
        atomic_store(&smp_turn[cpu], 0);
        atomic_fetch_add(&smp_hb->cpus[cpu].ping, 1);
        atomic_store_explicit(&smp_turn[next], 1, memory_order_release);
        syscall(SYS_futex, &smp_turn[next], FUTEX_WAKE_PRIVATE, 1);
    }
    return NULL;
}
static void *smp_write(void *arg)
{
    unsigned cpu = (uintptr_t)arg;
    smp_pin(cpu);
    struct smp_cpu *s = &smp_hb->cpus[cpu];
    const size_t words = 65536;
    volatile uint64_t *data = calloc(words, sizeof(*data));
    if (!data) die("SMP retained memory");
    uint64_t generation = 0;
    for (;;) {
        for (size_t i = 0; i < words; i++) {
            data[i] = (generation + 1) ^ (i * UINT64_C(0x9e3779b97f4a7c15)) ^ cpu;
        }
        generation++;
        atomic_store_explicit(&s->sequence, generation, memory_order_release);
        atomic_store_explicit(&s->acknowledged, atomic_load(&smp_hb->epoch), memory_order_release);
    }
    return NULL;
}
static void smp_interrupts(void)
{
    FILE *f = fopen("/proc/interrupts", "r");
    if (!f) die("SMP interrupts");
    char line[2048];
    while (fgets(line, sizeof(line), f)) {
        char *colon = strchr(line, ':');
        if (!colon) continue;
        int timer = strstr(line, "LOC:") != NULL;
        int ipi = strstr(line, "RES:") != NULL || strstr(line, "CAL:") != NULL;
        if (!timer && !ipi) continue;
        for (unsigned cpu = 0; cpu < smp_count; cpu++) {
            char *end; uint64_t value = strtoull(colon + 1, &end, 10);
            if (end == colon + 1) { fprintf(stderr, "SMP interrupt columns missing\n"); exit(1); }
            if (timer) atomic_store(&smp_hb->cpus[cpu].timer, value);
            else atomic_fetch_add(&smp_hb->cpus[cpu].ipi, value);
            colon = end - 1;
        }
    }
    fclose(f);
}
static void guest_smp_heartbeat(unsigned count)
{
    if (!count || count > KVM_EPT_MAX_VCPUS) {
        fprintf(stderr, "Invalid SMP CPU count\n"); exit(1);
    }
    int fd = open("/dev/mem", O_RDWR | O_SYNC);
    if (fd < 0) die("SMP /dev/mem");
    int race = env_enabled("LAB_HEARTBEAT_RACE_PAGES");
    smp_hb = mmap(NULL, race ? 17*4096 : 4096, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 64 * 1024 * 1024);
    if (smp_hb == MAP_FAILED) die("SMP heartbeat map");
    close(fd); memset(smp_hb, 0, sizeof(*smp_hb)); smp_count = count;
    pthread_t writers[8], pings[8];
    for (unsigned cpu = 0; cpu < count; cpu++) {
        int rc = pthread_create(&writers[cpu], NULL, smp_write, (void *)(uintptr_t)cpu);
        if (!rc) rc = pthread_create(&pings[cpu], NULL, smp_ping, (void *)(uintptr_t)cpu);
        if (rc) { errno = rc; die("SMP thread"); }
    }
    atomic_store(&smp_turn[0], 1);
    syscall(SYS_futex, &smp_turn[0], FUTEX_WAKE_PRIVATE, 1);
    for (unsigned cpu = 0; cpu < count; cpu++)
        while (!atomic_load(&smp_hb->cpus[cpu].sequence) || !atomic_load(&smp_hb->cpus[cpu].ping)) usleep(1000);
    smp_pin(0); smp_interrupts();
    atomic_store_explicit(&smp_hb->magic, HB_MAGIC, memory_order_release);
    uint64_t previous = 0;
    for (;;) {
        uint64_t epoch = atomic_load_explicit(&smp_hb->epoch, memory_order_acquire);
        atomic_fetch_add(&smp_hb->sequence, 1);
        if (race) {
            uint64_t value=atomic_load(&smp_hb->sequence);
            for (unsigned page=1;page<=16;page++)
                *(volatile uint64_t *)((char *)smp_hb+page*4096)=value;
        }
        if (epoch != previous) {
            atomic_store(&smp_hb->epoch_detect_tsc, sample_tsc());
            for (unsigned cpu = 0; cpu < count; cpu++)
                while (atomic_load_explicit(&smp_hb->cpus[cpu].acknowledged, memory_order_acquire) != epoch) usleep(50);
            atomic_store(&smp_hb->writers_ready_tsc, sample_tsc());
            for (unsigned cpu = 0; cpu < count; cpu++) atomic_store(&smp_hb->cpus[cpu].ipi, 0);
            smp_interrupts();
            atomic_store(&smp_hb->ack_tsc, sample_tsc());
            atomic_store(&smp_hb->ack_epoch, epoch);
            atomic_store_explicit(&smp_hb->acknowledged, epoch, memory_order_release);
            previous = epoch;
        }
        usleep(50);
    }
}

static void guest_heartbeat(int sleeping, int quiet)
{
    unsigned vcpus = getenv("LAB_HEARTBEAT_VCPUS") ? strtoul(getenv("LAB_HEARTBEAT_VCPUS"), NULL, 10) : 1;
    if (vcpus > 1 || env_enabled("LAB_HEARTBEAT_SMP")) { guest_smp_heartbeat(vcpus); return; }
    int fd = open("/dev/mem", O_RDWR | O_SYNC);
    if (fd < 0) die("guest /dev/mem");
    struct heartbeat *hb = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 64 * 1024 * 1024);
    if (hb == MAP_FAILED) die("guest heartbeat mmap");
    close(fd);
    const char *dirty_setting=getenv("LAB_HEARTBEAT_DIRTY_MIB");
    atomic_store(&hb->sequence, 0);
    atomic_store(&hb->epoch, 0);
    atomic_store(&hb->acknowledged, 0);
    atomic_store(&hb->ack_tsc,0);atomic_store(&hb->ack_epoch,0);
    atomic_store(&hb->warm_done, 0);
    char *dirty_end=NULL;
    errno=0;
    unsigned long dirty_value=dirty_setting?strtoul(dirty_setting,&dirty_end,10):0;
    if(dirty_setting && (errno || dirty_end==dirty_setting || *dirty_end || dirty_setting[0]=='-' || dirty_value>1024)) {
        fprintf(stderr,"Unsupported controlled dirty size\n");exit(1);
    }
    unsigned dirty_mib=(unsigned)dirty_value;
    size_t dirty_words=(size_t)dirty_mib*1024*1024/8;
    volatile uint64_t *dirty=NULL;
    const char *line_setting=getenv("LAB_HEARTBEAT_DIRTY_LINES");
    unsigned dirty_lines=line_setting?strtoul(line_setting,NULL,10):0;
    const char *dirty_mode=getenv("LAB_HEARTBEAT_DIRTY_MODE");
    int read_only=dirty_mode && !strcmp(dirty_mode,"read");
    int same_value=dirty_mode && !strcmp(dirty_mode,"same");
    if (dirty_lines && dirty_lines!=1 && dirty_lines!=8 && dirty_lines!=64) {fprintf(stderr,"dirty line count\n");exit(1);}
    if (dirty_lines && dirty_words) {
        int payload_fd=open("/dev/mem",O_RDWR|O_CLOEXEC);
        if (payload_fd<0) die("open controlled physical payload");
        const char *gpa_setting=getenv("LAB_HEARTBEAT_DIRTY_GPA");
        uint64_t gpa=gpa_setting?strtoull(gpa_setting,NULL,10):128*1024*1024;
        dirty=mmap(NULL,dirty_words*8,PROT_READ|PROT_WRITE,MAP_SHARED,payload_fd,gpa);
        close(payload_fd);
        if ((void *)dirty==MAP_FAILED) die("controlled physical payload");
    } else if (dirty_words) {
        dirty=mmap(NULL,dirty_words*8,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
        if ((void *)dirty==MAP_FAILED) die("controlled dirty memory");
    }
    for(size_t i=0;i<dirty_words;i++) dirty[i]=i;
    const char *page_setting=getenv("LAB_HEARTBEAT_DIRTY_PAGES");
    size_t changed_pages=page_setting?strtoul(page_setting,NULL,10):dirty_words/512;
    if(changed_pages>dirty_words/512) {fprintf(stderr,"dirty page count outside payload\n");exit(1);}
    int timing=env_enabled("LAB_HEARTBEAT_TIMING");
    const char *poll_setting=getenv("LAB_HEARTBEAT_POLL_US");
    unsigned poll_us=poll_setting?strtoul(poll_setting,NULL,10):(sleeping==2?1000:100);
    if (poll_us>1000000) {fprintf(stderr,"heartbeat polling interval\n");exit(1);}
    const unsigned spins=128;
    atomic_store_explicit(&hb->magic, HB_MAGIC, memory_order_release);
    if(dirty_setting){printf("L2_DIRTY_READY mib=%u\n",dirty_mib);fflush(stdout);}
    uint64_t previous = 0;
    for (;;) {
        uint64_t epoch = atomic_load_explicit(&hb->epoch, memory_order_acquire);
        atomic_fetch_add_explicit(&hb->sequence, 1, memory_order_release);
        if(timing && epoch!=previous){
            unsigned low,high;
            __asm__ __volatile__("lfence; rdtsc":"=a"(low),"=d"(high)::"memory");
            atomic_store_explicit(&hb->ack_tsc,((uint64_t)high<<32)|low,memory_order_relaxed);
            atomic_store_explicit(&hb->ack_epoch,epoch,memory_order_relaxed);
        }
        atomic_store_explicit(&hb->acknowledged, epoch, memory_order_release);
        if (epoch != previous) {
            if(!quiet){
                printf("L2_HANDOFF epoch=%" PRIu64 " sequence=%" PRIu64 "\n",
                       epoch, atomic_load(&hb->sequence));
                fflush(stdout);
            }
            if(dirty_setting) {
                if (!dirty_lines) for(size_t i=0;i<changed_pages*512;i++) dirty[i]=i^epoch;
                else {
                    for(size_t page=0;page<changed_pages*512;page+=512)
                        for(unsigned line=0;line<dirty_lines;line++) {
                            size_t i=page+line*8;
                            if (read_only) (void)dirty[i];
                            else dirty[i]=i^(same_value?0:epoch);
                        }
                }
                atomic_store_explicit(&hb->warm_done,epoch,memory_order_release);
            }
            previous = epoch;
        }
        if (sleeping) usleep(poll_us);
        else for (unsigned spin = 0; spin < spins; spin++) __asm__ __volatile__("pause");
    }
}

static void heartbeat_status(uint64_t epoch, int payload)
{
    int fd=open("/dev/mem",O_RDONLY|O_CLOEXEC);
    if(fd<0) die("heartbeat status");
    struct heartbeat *h=mmap(NULL,4096,PROT_READ,MAP_SHARED,fd,64*1024*1024);
    if(h==MAP_FAILED) die("heartbeat status mmap");
    close(fd);uint64_t deadline=monotonic_ns()+180000000000ULL;
    while(atomic_load(&h->acknowledged)!=epoch || (payload && atomic_load(&h->warm_done)!=epoch)) {
        if(monotonic_ns()>deadline) {fprintf(stderr,"guest heartbeat timeout\n");exit(1);}usleep(1000);
    }
    printf("{\"epoch\":%"PRIu64"}\n",epoch);
    munmap(h,4096);
}

static volatile sig_atomic_t node0_bench_stop;
static void stop_node0_bench(int sig) { (void)sig;node0_bench_stop=1; }
static uint64_t bench_number(const char *text)
{
    char *end=NULL;errno=0;
    uint64_t n=text?strtoull(text,&end,10):0;
    if(!text || !*text || *text=='-' || errno || *end) {
        fprintf(stderr,"Invalid node0 benchmark number\n");exit(1);
    }
    return n;
}
/* Use only the frequency exposed to this guest; zero means unavailable. */
static uint64_t bench_tsc_khz(void)
{
    unsigned denom,numer,crystal,unused;
    if(!__get_cpuid_count(0x15,0,&denom,&numer,&crystal,&unused) || !denom || !numer || !crystal)return 0;
    return (uint64_t)crystal*numer/denom/1000;
}
static void node0_bench(const char *passes_text,const char *ms_text,const char *label,
                        const char *window_text,const char *stride_text)
{
    uint64_t gpa=bench_number(getenv("LAB_NODE0_BENCH_GPA"));
    uint64_t bytes=bench_number(getenv("LAB_NODE0_BENCH_BYTES"));
    uint64_t node0=bench_number(getenv("LAB_GUEST_NODE0_MIB"))*1024*1024;
    uint64_t passes=bench_number(passes_text),ms=bench_number(ms_text);
    uint64_t window=bench_number(window_text),stride=bench_number(stride_text);
    uint64_t hb=64ULL*1024*1024;
    if(node0<4*1024*1024 || gpa<16*1024*1024 || !bytes || bytes>256ULL*1024*1024 ||
       gpa%4096 || bytes%4096 || gpa>node0-2*1024*1024 || bytes>node0-2*1024*1024-gpa ||
       (gpa<hb+2*1024*1024 && hb<gpa+bytes) || !ms || ms>3600000 || !window || window>3600000 || (stride!=64 && stride!=4096)) {
        fprintf(stderr,"Unsafe node0 benchmark reservation or duration\n");exit(1);
    }
    const char *dirty_text=getenv("LAB_HEARTBEAT_DIRTY_MIB");
    if(dirty_text) {
        uint64_t dirty=bench_number(dirty_text)*1024*1024;
        const char *setting=getenv("LAB_HEARTBEAT_DIRTY_GPA");
        uint64_t start=setting?bench_number(setting):128ULL*1024*1024;
        if(dirty && gpa<start+dirty && start<gpa+bytes) {
            fprintf(stderr,"node0 benchmark overlaps dirty payload\n");exit(1);
        }
    }
    for(const char *p=label;*p;p++)
        if(!((*p>='a' && *p<='z') || (*p>='0' && *p<='9') || *p=='_' || *p=='-'))exit(1);
    int fd=open("/dev/mem",O_RDWR|O_CLOEXEC);
    if(fd<0)die("node0 bench open");
    volatile uint64_t *data=mmap(NULL,bytes,PROT_READ|PROT_WRITE,MAP_SHARED,fd,gpa);
    if((void *)data==MAP_FAILED)die("node0 bench map");
    close(fd);
    signal(SIGTERM,stop_node0_bench);signal(SIGINT,stop_node0_bench);
    uint64_t start=monotonic_ns(),count=0,window_start=start,window_passes=0,index=0,end=start;
    uint64_t tsc_start=sample_tsc(),window_tsc=tsc_start,end_tsc=tsc_start,tsc_khz=bench_tsc_khz();
    printf("{\"event\":\"trace_node0_bench\",\"label\":\"%s\",\"start_ns\":%"PRIu64"}\n",label,start);
    fflush(stdout);
    do {
        for(size_t i=0;i<bytes/8;i+=stride/8)data[i]=data[i]+1;
        count++;window_passes++;end=monotonic_ns();end_tsc=sample_tsc();
        int done=node0_bench_stop || (passes && count>=passes) || end-start>=ms*1000000;
        if(end-window_start>=window*1000000 || done) {
            printf("NODE0_BENCH_JSON {\"window\":%"PRIu64",\"start_ns\":%"PRIu64",\"ns\":%"PRIu64",\"passes\":%"PRIu64",\"bytes\":%"PRIu64",\"stride\":%"PRIu64",\"partial\":%s,\"tsc_start\":%"PRIu64",\"tsc_cycles\":%"PRIu64",\"tsc_khz\":%"PRIu64"}\n",
                   index++,window_start,end-window_start,window_passes,window_passes*bytes,stride,
                   end-window_start<window*1000000?"true":"false",window_tsc,end_tsc-window_tsc,tsc_khz);
            fflush(stdout);window_start=end;window_tsc=end_tsc;window_passes=0;
        }
        if(done)break;
    } while(1);
    printf("NODE0_BENCH_JSON {\"summary\":true,\"passes\":%"PRIu64",\"start_ns\":%"PRIu64",\"end_ns\":%"PRIu64",\"ns\":%"PRIu64",\"bytes\":%"PRIu64",\"stride\":%"PRIu64"}\n",
           count,start,end,end-start,count*bytes,stride);
    munmap((void *)data,bytes);
}

static void guest_numa(int boot)
{
    if(boot)printf("GUEST_NUMA_JSON ");
    printf("{\"nodes\":[");
    unsigned found=0;
    for(unsigned node=0;node<64;node++) {
        char path[160],cpus[1024],line[1024];
        snprintf(path,sizeof(path),"/sys/devices/system/node/node%u/cpulist",node);
        FILE *f=fopen(path,"r");if(!f)continue;
        cpus[0]=0;if(fgets(cpus,sizeof(cpus),f))cpus[strcspn(cpus,"\n")]=0;fclose(f);
        snprintf(path,sizeof(path),"/sys/devices/system/node/node%u/meminfo",node);
        f=fopen(path,"r");if(!f)die("node meminfo");
        uint64_t total=0,free_kib=0;
        while(fgets(line,sizeof(line),f)) {
            unsigned n;uint64_t value;
            if(sscanf(line,"Node %u MemTotal: %"SCNu64" kB",&n,&value)==2)total=value;
            if(sscanf(line,"Node %u MemFree: %"SCNu64" kB",&n,&value)==2)free_kib=value;
        }
        fclose(f);
        printf("%s{\"node\":%u,\"cpulist\":",found++?",":"",node);bench_print_json_string(cpus);
        printf(",\"mem_total_kib\":%"PRIu64",\"mem_free_kib\":%"PRIu64",\"distance\":[",total,free_kib);
        snprintf(path,sizeof(path),"/sys/devices/system/node/node%u/distance",node);
        f=fopen(path,"r");if(!f)die("node distance");
        unsigned distance,count=0;
        while(fscanf(f,"%u",&distance)==1)printf("%s%u",count++?",":"",distance);
        fclose(f);printf("]}");
    }
    printf("]}\n");
    if(!found)exit(1);
}

int main(int argc, char **argv)
{
    if((argc==5 || argc==7) && !strcmp(argv[1],"node0-bench")) {
        node0_bench(argv[2],argv[3],argv[4],argc==7?argv[5]:"100",argc==7?argv[6]:"4096");return 0;}
    if (argc==2 && (!strcmp(argv[1],"numa-info") || !strcmp(argv[1],"numa-meminfo"))) {guest_numa(!strcmp(argv[1],"numa-info"));return 0;}
    if (argc==4 && !strcmp(argv[1],"heartbeat-status")) {heartbeat_status(strtoull(argv[2],NULL,10),atoi(argv[3]));return 0;}
    if (argc < 3 || strlen(argv[2])!=1 || (argv[2][0]!='A' && argv[2][0]!='B')) return 2;
    if (!strcmp(argv[1],"heartbeat") && argc>=3 && argc<=5)
        guest_heartbeat(argc==3?1:(!strcmp(argv[3],"2")?2:!strcmp(argv[3],"1")),argc==5 && !strcmp(argv[4],"1"));
    else return 2;
    return 0;
}

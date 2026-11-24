#define _GNU_SOURCE
#include <arpa/inet.h>
#include <cpuid.h>
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <immintrin.h>
#include <inttypes.h>
#include <linux/idxd.h>
#include <netinet/in.h>
#include <pthread.h>
#include <sched.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define CHUNK (2UL * 1024 * 1024)
#define MAX_BATCH 1024
#define MAX_WQ 4
#define LINE 64
_Static_assert(sizeof(struct dsa_hw_desc) == 64, "idxd descriptor ABI");
_Static_assert(sizeof(struct dsa_completion_record) == 32, "idxd completion ABI");
_Static_assert(offsetof(struct dsa_hw_desc, dst_addr) == 24, "idxd destination ABI");
_Static_assert(offsetof(struct dsa_hw_desc, xfer_size) == 32, "idxd length ABI");

enum operation { MOVE, BATCH, FLUSH, COPY, NT, WB, INV };
struct options {
    enum operation op;
    const char *op_name, *direction, *dram, *dax, *cache_state;
    const char *probe, *peer, *fake_file;
    const char *wq[MAX_WQ];
    unsigned nwq, chunks, batch, repeat, threads, cc, bof, invalidate, dirty;
    unsigned cpus[MAX_WQ], ncpu, port, timeout_ms, fake_status;
    uint64_t offset;
    bool verify, fake, fake_timeout, retain, legacy_retain, selftest;
};
static struct options o = {
    .op = MOVE, .op_name = "memmove", .direction = "d2d", .dram = "anon",
    .cache_state = "cold", .chunks = 1, .batch = 16, .repeat = 3,
    .threads = 1, .cpus = {24,25,26,27}, .ncpu = 4, .port = 19331,
    .timeout_ms = 30000, .invalidate = 1
};
/* A distinct cache line per completion avoids false sharing with device writes. */
struct completion {
    struct dsa_completion_record r;
    unsigned char padding[32];
} __attribute__((aligned(64)));
struct queue {
    int fd;
    void *portal;
    unsigned max_batch, engines;
    size_t max_xfer;
    struct dsa_hw_desc top __attribute__((aligned(64)));
    struct completion done;
    struct dsa_hw_desc leaves[MAX_BATCH] __attribute__((aligned(64)));
    struct completion leaf_done[MAX_BATCH];
    unsigned count;
};
static struct queue queues[MAX_WQ];
static unsigned opened;
static volatile unsigned char warm_sink;
static struct {
    unsigned payload_descriptors, padded_noops, batch_min, batch_max, wq_mask;
} stats;

static void close_queues(void)
{
    /* close drains the dedicated WQ in idxd before any backing memory is freed.
     * In particular a timeout never permits immediate CPU fallback or unmap. */
    for (unsigned i = 0; i < opened; i++) {
        if (queues[i].fd >= 0) {
            close(queues[i].fd);
            queues[i].fd = -1;
        }
        if (queues[i].portal && queues[i].portal != MAP_FAILED) {
            munmap(queues[i].portal, 4096);
            queues[i].portal = NULL;
        }
    }
    opened = 0;
}

static void json_string(const char *s)
{
    putchar('"');
    for (; *s; s++) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == '\\') printf("\\%c", c);
        else if (c < 32) printf("\\u%04x", c);
        else putchar(c);
    }
    putchar('"');
}

static void fail(const char *fmt, ...) __attribute__((noreturn, format(printf,1,2)));
static void fail(const char *fmt, ...)
{
    char message[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(message, sizeof(message), fmt, ap);
    va_end(ap);
    fprintf(stderr, "dsa-bench: %s\n", message);
    printf("{\"kind\":\"error\",\"fake\":%s,\"op\":\"%s\",\"direction\":",
           o.fake ? "true" : "false",o.op_name);
    json_string(o.direction);
    printf(",\"chunks\":%u,\"cc\":%u,\"bof\":%u,\"message\":",o.chunks,o.cc,o.bof);
    json_string(message);
    puts("}");
    fflush(stdout);
    exit(1);
}

static uint64_t ns(clockid_t clock)
{
    struct timespec t;
    if (clock_gettime(clock, &t)) fail("clock_gettime: %s", strerror(errno));
    return (uint64_t)t.tv_sec * 1000000000 + (uint64_t)t.tv_nsec;
}

static unsigned long long number(const char *s, unsigned long long max)
{
    char *end;
    errno = 0;
    unsigned long long n = strtoull(s, &end, 0);
    if (!*s || *s == '-' || errno || *end || n > max) fail("invalid number: %s", s);
    return n;
}

static void help(void)
{
    puts("dsa-bench --op memmove|batch|flush|memcpy|nt|clwb|clflushopt\n"
         "  --direction d2c|c2d|d2d --chunks N (2 MiB units, 1..512)\n"
         "  --dax /dev/daxN.0 --offset BYTES --dram anon|memfd\n"
         "  --wq /dev/dsa/wq0.Y (repeat for up to 4 dedicated queues)\n"
         "  --batch N (2..1024) --cc 0|1 --bof 0|1\n"
         "  --flush invalidate|retain [--legacy-retain] (1.x experimental only)\n"
         "  --threads 1|4 --cpus 24,25,26,27 --repeat N --timeout-ms N\n"
         "  --cache-state cold|warm|dirty --verify (lab byte comparison)\n"
         "  --probe a|b --peer IPv4 --port N --invalidate 0|1 --dirty 0|1\n"
         "    A listens on --peer (default 127.0.0.1); B connects to A.\n"
         "  --fake [--fake-file regular-file] [--fake-status N|--fake-timeout]\n"
         "  --selftest (no mappings or device access). See DESIGN.md.");
}

static void parse(int argc, char **argv)
{
    enum { OP=1000, DIR, CHUNKS, DAX, OFFSET, DRAM, WQ, BS, CC, BOF, FL,
           THREADS, CPUS, REPEAT, TIMEOUT, STATE, VERIFY, FAKE, SELFTEST,
           PROBE, PEER, PORT, INVALIDATE, DIRTY, LEGACY, FAKE_FILE, STATUS, STALL };
    const struct option opts[] = {
        {"op",1,0,OP},{"direction",1,0,DIR},{"chunks",1,0,CHUNKS},
        {"dax",1,0,DAX},{"offset",1,0,OFFSET},{"dram",1,0,DRAM},
        {"wq",1,0,WQ},{"batch",1,0,BS},{"cc",1,0,CC},{"bof",1,0,BOF},
        {"flush",1,0,FL},{"threads",1,0,THREADS},{"cpus",1,0,CPUS},
        {"repeat",1,0,REPEAT},{"timeout-ms",1,0,TIMEOUT},{"cache-state",1,0,STATE},
        {"verify",0,0,VERIFY},{"fake",0,0,FAKE},{"selftest",0,0,SELFTEST},
        {"probe",1,0,PROBE},{"peer",1,0,PEER},{"port",1,0,PORT},
        {"invalidate",1,0,INVALIDATE},{"dirty",1,0,DIRTY},
        {"legacy-retain",0,0,LEGACY},{"fake-file",1,0,FAKE_FILE},
        {"fake-status",1,0,STATUS},{"fake-timeout",0,0,STALL},
        {"help",0,0,'h'},{0,0,0,0}
    };
    int c;
    while ((c = getopt_long(argc, argv, "h", opts, NULL)) != -1) {
        switch (c) {
        case OP: {
            const char *names[] = {"memmove","batch","flush","memcpy","nt","clwb","clflushopt"};
            unsigned i;
            for (i=0; i<7 && strcmp(names[i], optarg); i++) {}
            if (i==7) fail("unknown op: %s", optarg);
            o.op = (enum operation)i; o.op_name = names[i]; break;
        }
        case DIR: o.direction=optarg; break;
        case CHUNKS: o.chunks=number(optarg,512); break;
        case DAX: o.dax=optarg; break;
        case OFFSET: o.offset=number(optarg,INT64_MAX); break;
        case DRAM: o.dram=optarg; break;
        case WQ:
            if (o.nwq==MAX_WQ) fail("at most four WQs");
            if (strlen(optarg)!=14 || strncmp(optarg,"/dev/dsa/wq0.",13) ||
                optarg[13]<'0' || optarg[13]>'7') fail("only /dev/dsa/wq0.0..7 permitted");
            for (unsigned i=0;i<o.nwq;i++) if (!strcmp(o.wq[i],optarg)) fail("duplicate WQ");
            o.wq[o.nwq++]=optarg; break;
        case BS: o.batch=number(optarg,MAX_BATCH); break;
        case CC: o.cc=number(optarg,1); break;
        case BOF: o.bof=number(optarg,1); break;
        case FL:
            if (strcmp(optarg,"retain") && strcmp(optarg,"invalidate")) fail("invalid flush mode");
            o.retain=!strcmp(optarg,"retain"); break;
        case THREADS: o.threads=number(optarg,4); break;
        case CPUS: {
            char *s=strdup(optarg), *save=NULL, *p;
            if (!s) fail("strdup failed");
            o.ncpu=0;
            if (!*s || s[0]==',' || s[strlen(s)-1]==',' || strstr(s,",,")) fail("empty CPU element");
            for (p=strtok_r(s,",",&save);p;p=strtok_r(NULL,",",&save)) {
                if (o.ncpu==4) fail("at most four worker CPUs");
                unsigned cpu=number(p,31);
                for (unsigned i=0;i<o.ncpu;i++) if (o.cpus[i]==cpu) fail("duplicate CPU");
                o.cpus[o.ncpu++]=cpu;
            }
            free(s); break;
        }
        case REPEAT: o.repeat=number(optarg,10000); break;
        case TIMEOUT: o.timeout_ms=number(optarg,3600000); break;
        case STATE: o.cache_state=optarg; break;
        case VERIFY: o.verify=true; break;
        case FAKE: o.fake=true; break;
        case SELFTEST: o.selftest=true; break;
        case PROBE: o.probe=optarg; break;
        case PEER: o.peer=optarg; break;
        case PORT: o.port=number(optarg,65535); break;
        case INVALIDATE: o.invalidate=number(optarg,1); break;
        case DIRTY: o.dirty=number(optarg,1); break;
        case LEGACY: o.legacy_retain=true; break;
        case FAKE_FILE: o.fake_file=optarg; break;
        case STATUS: o.fake_status=number(optarg,255); break;
        case STALL: o.fake_timeout=true; break;
        case 'h': help(); exit(0);
        default: fail("invalid arguments; see --help");
        }
    }
    if (optind!=argc || !o.chunks || o.batch<2 || !o.repeat || !o.timeout_ms || !o.port)
        fail("invalid argument range or trailing argument");
    if (strcmp(o.direction,"d2c") && strcmp(o.direction,"c2d") && strcmp(o.direction,"d2d"))
        fail("invalid direction");
    if (strcmp(o.dram,"anon") && strcmp(o.dram,"memfd")) fail("invalid DRAM backing");
    if (strcmp(o.cache_state,"cold") && strcmp(o.cache_state,"warm") && strcmp(o.cache_state,"dirty"))
        fail("invalid cache state");
    if (o.threads!=1 && o.threads!=4) fail("threads must be 1 or 4");
    if (!o.ncpu || o.ncpu<o.threads) fail("insufficient worker CPUs");
    if (o.offset%4096 || o.offset>INT64_MAX-o.chunks*CHUNK) fail("offset must be page aligned and not overflow");
    if (o.retain && !o.legacy_retain) fail("retain requires --legacy-retain: removed in DSA Rev 2.0");
    if ((o.fake_file || o.fake_status || o.fake_timeout) && !o.fake) fail("fake controls require --fake");
    if (o.probe && strcmp(o.probe,"a") && strcmp(o.probe,"b")) fail("probe must be a or b");
    if (o.probe && (o.cc || o.retain || o.op!=MOVE || o.threads!=1))
        fail("probe requires memmove CC=0, one thread, no retain");
    if (o.selftest) return;
    bool needs_dsa = (!o.probe && o.op<=FLUSH) || (o.probe && !strcmp(o.probe,"a"));
    if (needs_dsa && !o.nwq) {
        o.wq[0]="/dev/dsa/wq0.0"; o.nwq=1;
    }
    if (!needs_dsa && o.nwq) fail("WQ applies only to DSA operations or probe A");
    if ((o.probe || strcmp(o.direction,"d2d")) && !o.fake && !o.dax) fail("CXL requires --dax");
    if (o.dax) {
        unsigned n; int used=0;
        if (sscanf(o.dax,"/dev/dax%u.0%n",&n,&used)!=1 || o.dax[used]) fail("expected /dev/daxN.0");
    }
    if (!o.probe && o.fake_file) fail("--fake-file is only for probe transport tests");
}

static void pin(unsigned cpu)
{
    cpu_set_t mask;
    CPU_ZERO(&mask); CPU_SET(cpu,&mask);
    if (pthread_setaffinity_np(pthread_self(),sizeof(mask),&mask)) fail("cannot pin CPU %u",cpu);
}

static void check_cpu(void)
{
    unsigned a,b,c,d;
    if (!__get_cpuid_count(7,0,&a,&b,&c,&d)) fail("CPUID leaf 7 missing");
    if (!(b & (1u<<23))) fail("clflushopt required");
    if ((o.op==WB || o.probe) && !(b & (1u<<24))) fail("clwb required");
    if (!o.fake && o.nwq && !(c & (1u<<28))) fail("movdir64b required");
    cpu_set_t allowed;
    if (sched_getaffinity(0,sizeof(allowed),&allowed)) fail("sched_getaffinity failed");
    for (unsigned i=0;i<o.ncpu;i++)
        if (!CPU_ISSET(o.cpus[i],&allowed)) fail("CPU %u outside inherited affinity",o.cpus[i]);
    pin(o.cpus[0]);
}

static void cache_range(void *p, size_t bytes, bool invalidate)
{
    for (size_t i=0;i<bytes;i+=LINE) {
        if (invalidate) __asm__ volatile("clflushopt (%0)" :: "r"((char *)p+i) : "memory");
        else __asm__ volatile("clwb (%0)" :: "r"((char *)p+i) : "memory");
    }
    if (invalidate) _mm_mfence(); else _mm_sfence();
}

static void touch_read(const void *p, size_t bytes)
{
    const volatile unsigned char *v=p;
    unsigned char x=0;
    for (size_t i=0;i<bytes;i+=LINE) x^=v[i];
    warm_sink=x;
}

static void *map_dram(size_t bytes)
{
    int fd=-1, flags=MAP_PRIVATE|MAP_ANONYMOUS|MAP_POPULATE;
    if (!strcmp(o.dram,"memfd")) {
        fd=memfd_create("dsa-bench",MFD_CLOEXEC);
        if (fd<0 || ftruncate(fd,(off_t)bytes)) fail("memfd setup: %s",strerror(errno));
        flags=MAP_SHARED|MAP_POPULATE;
    }
    void *p=mmap(NULL,bytes,PROT_READ|PROT_WRITE,flags,fd,0);
    if (fd>=0) close(fd);
    if (p==MAP_FAILED) fail("DRAM mmap: %s",strerror(errno));
    return p;
}

static void *map_cxl(size_t bytes)
{
    if (o.fake && !o.fake_file) return map_dram(bytes);
    const char *path=o.fake ? o.fake_file : o.dax;
    if (o.fake) {
        struct stat st;
        if (lstat(path,&st) || !S_ISREG(st.st_mode)) fail("fake-file must be a regular file, no symlinks");
    }
    int fd=open(path,O_RDWR|O_CLOEXEC|O_NOFOLLOW);
    if (fd<0) fail("open %s: %s",path,strerror(errno));
    struct stat st;
    if (fstat(fd,&st) || (o.fake && (!S_ISREG(st.st_mode) ||
        (uint64_t)st.st_size<o.offset+bytes))) fail("fake-file too short or not regular");
    void *p=mmap(NULL,bytes,PROT_READ|PROT_WRITE,MAP_SHARED|MAP_POPULATE,fd,(off_t)o.offset);
    close(fd);
    if (p==MAP_FAILED) fail("CXL mmap: %s (check devdax alignment and range)",strerror(errno));
    return p;
}

static uint64_t read_num(const char *path)
{
    FILE *f=fopen(path,"r");
    char s[80];
    if (!f || !fgets(s,sizeof(s),f)) fail("read sysfs %s: %s",path,strerror(errno));
    fclose(f);
    s[strcspn(s,"\n")]=0;
    return number(s,UINT64_MAX);
}

static void require_attr(const char *base, const char *name, const char *expected)
{
    char path[256], s[80];
    snprintf(path,sizeof(path),"%s/%s",base,name);
    FILE *f=fopen(path,"r");
    if (!f || !fgets(s,sizeof(s),f)) fail("read %s",path);
    fclose(f); s[strcspn(s,"\n")]=0;
    if (strcmp(s,expected)) fail("%s is %s; expected %s",path,s,expected);
}

static void open_queues(void)
{
    memset(queues,0,sizeof(queues)); /* prefault descriptors and completion storage */
    for (unsigned i=0;i<MAX_WQ;i++) queues[i].fd=-1;
    if (o.fake) {
        for (unsigned i=0;i<o.nwq;i++) {
            queues[i].max_batch=1024; queues[i].max_xfer=2UL*1024*1024*1024;
        }
        return;
    }
    require_attr("/sys/bus/dsa/devices/dsa0","numa_node","0");
    require_attr("/sys/bus/dsa/devices/dsa0","state","enabled");
    require_attr("/sys/bus/dsa/devices/dsa0","pasid_enabled","1");
    uint64_t version=read_num("/sys/bus/dsa/devices/dsa0/version");
    uint64_t cap=read_num("/sys/bus/dsa/devices/dsa0/gen_cap");
    if (o.cc && !(cap & 4)) fail("GENCAP Cache Control Support (memory writes) absent");
    if (o.retain && (version>=0x200 || version<0x100)) fail("legacy retain requires DSA 1.x");
    if (o.retain && !(cap & 8)) fail("GENCAP[3] Cache Control Support (Cache Flush) absent; use CPU clwb");
    for (unsigned i=0;i<o.nwq;i++) {
        char base[160], path[200];
        struct queue *q=&queues[i];
        snprintf(base,sizeof(base),"/sys/bus/dsa/devices/%s",o.wq[i]+9);
        require_attr(base,"mode","dedicated"); require_attr(base,"type","user");
        require_attr(base,"state","enabled"); require_attr(base,"group_id","0");
        if (o.bof) require_attr(base,"block_on_fault","1");
        snprintf(path,sizeof(path),"%s/max_batch_size",base); q->max_batch=read_num(path);
        snprintf(path,sizeof(path),"%s/max_transfer_size",base); q->max_xfer=read_num(path);
        if (q->max_xfer<CHUNK || (o.op==BATCH && q->max_batch<o.batch))
            fail("WQ limits too small; run configure.sh with requested transfer/batch limits");
        for (unsigned e=0;e<4;e++) {
            snprintf(path,sizeof(path),"/sys/bus/dsa/devices/engine0.%u",e);
            /* group_id may be -1; use text, not unsigned parsing. */
            char attr[256], s[32];
            snprintf(attr,sizeof(attr),"%s/group_id",path);
            FILE *f=fopen(attr,"r");
            if (!f || !fgets(s,sizeof(s),f)) fail("read engine group");
            fclose(f);
            if (!strcmp(s,"0\n")) q->engines++;
        }
        if (!q->engines) fail("group 0 has no engine");
        q->fd=open(o.wq[i],O_RDWR|O_CLOEXEC);
        if (q->fd<0) fail("open WQ %s: %s",o.wq[i],strerror(errno));
        opened=i+1;
        q->portal=mmap(NULL,4096,PROT_WRITE,MAP_SHARED,q->fd,0);
        if (q->portal==MAP_FAILED) fail("portal mmap: %s",strerror(errno));
    }
}

static uint32_t flags_for(unsigned opcode, bool cc, bool bof)
{
    uint32_t flags=IDXD_OP_FLAG_CRAV|IDXD_OP_FLAG_RCR;
    if (opcode==DSA_OPCODE_MEMMOVE || opcode==DSA_OPCODE_CFLUSH) {
        if (cc) flags|=IDXD_OP_FLAG_CC;
        if (bof) flags|=IDXD_OP_FLAG_BOF;
    }
    return flags;
}

static void descriptor(struct dsa_hw_desc *d, struct completion *c, unsigned opcode,
                       const void *src, void *dst, unsigned bytes, bool cc, bool bof)
{
    memset(d,0,sizeof(*d)); memset(c,0,sizeof(*c));
    /* Dedicated WQ uses WQCFG PASID established by open(), not descriptor PASID. */
    d->opcode=opcode; d->flags=flags_for(opcode,cc,bof);
    d->completion_addr=(uintptr_t)&c->r;
    if (opcode==DSA_OPCODE_MEMMOVE) d->src_addr=(uintptr_t)src;
    if (opcode==DSA_OPCODE_MEMMOVE || opcode==DSA_OPCODE_CFLUSH) {
        d->dst_addr=(uintptr_t)dst; d->xfer_size=bytes;
    }
}

static void make_batch(struct queue *q, const char *src, char *dst, unsigned chunks)
{
    q->count=chunks<2 ? 2 : chunks;
    for (unsigned i=0;i<q->count;i++)
        descriptor(&q->leaves[i],&q->leaf_done[i], i<chunks ? DSA_OPCODE_MEMMOVE : DSA_OPCODE_NOOP,
                   src+i*CHUNK,dst+i*CHUNK,i<chunks ? CHUNK : 0,o.cc,o.bof);
    descriptor(&q->top,&q->done,DSA_OPCODE_BATCH,NULL,NULL,0,false,false);
    q->top.desc_list_addr=(uintptr_t)q->leaves; q->top.desc_count=q->count;
}

static void emulate(struct dsa_hw_desc *d)
{
    struct dsa_completion_record *r=(void *)(uintptr_t)d->completion_addr;
    if (d->opcode==DSA_OPCODE_BATCH) {
        struct dsa_hw_desc *list=(void *)(uintptr_t)d->desc_list_addr;
        for (unsigned i=0;i<d->desc_count;i++) emulate(&list[i]);
        r->descs_completed=d->desc_count;
    } else if (d->opcode==DSA_OPCODE_MEMMOVE) {
        memmove((void *)(uintptr_t)d->dst_addr,(void *)(uintptr_t)d->src_addr,d->xfer_size);
        r->bytes_completed=d->xfer_size;
    } else if (d->opcode==DSA_OPCODE_CFLUSH) {
        /* Software flush is only a control-flow model, never DSA evidence. */
        cache_range((void *)(uintptr_t)d->dst_addr,d->xfer_size,!(d->flags&IDXD_OP_FLAG_CC));
        r->bytes_completed=d->xfer_size;
    }
    __atomic_store_n(&r->status,DSA_COMP_SUCCESS,__ATOMIC_RELEASE);
}

static void submit(struct queue *q)
{
    if (o.fake) {
        if (o.fake_timeout) return;
        if (o.fake_status) q->done.r.status=o.fake_status;
        else emulate(&q->top);
        return;
    }
    /* Orders source, descriptor-list and zeroed completion stores before DMA. */
    _mm_sfence();
    __asm__ volatile("movdir64b (%0), %1" :: "r"(&q->top), "r"(q->portal) : "memory");
}

static unsigned status(const struct completion *c)
{
    return DSA_COMP_STATUS(__atomic_load_n(&c->r.status,__ATOMIC_ACQUIRE));
}

static void completion_error(const struct completion *c, unsigned wq, int leaf)
{
    fail("DSA completion wq=%u leaf=%d status=0x%02x bytes_or_descs=%u fault=0x%" PRIx64
         " fault_info=0x%02x invalid_flags=0x%x", wq,leaf,c->r.status,
         c->r.bytes_completed,(uint64_t)c->r.fault_addr,c->r.fault_info,c->r.invalid_flags);
}

static unsigned run_dsa(const void *src, void *dst, size_t bytes)
{
    size_t offset=0;
    unsigned submissions=0;
    memset(&stats,0,sizeof(stats));
    while (offset<bytes) {
        unsigned active=0;
        for (unsigned i=0;i<o.nwq && offset<bytes;i++) {
            struct queue *q=&queues[i];
            size_t n;
            if (o.op==BATCH) {
                unsigned chunks=(bytes-offset)/CHUNK;
                if (chunks>o.batch) chunks=o.batch;
                n=chunks*CHUNK;
                make_batch(q,(const char *)src+offset,(char *)dst+offset,chunks);
                stats.payload_descriptors+=chunks;
                stats.padded_noops+=q->count-chunks;
                if (!stats.batch_min || q->count<stats.batch_min) stats.batch_min=q->count;
                if (q->count>stats.batch_max) stats.batch_max=q->count;
            } else {
                size_t per_queue=((bytes-offset)/CHUNK+(o.nwq-i)-1)/(o.nwq-i)*CHUNK;
                n=per_queue<q->max_xfer ? per_queue : q->max_xfer;
                if (n>bytes-offset) n=bytes-offset;
                descriptor(&q->top,&q->done,o.op==FLUSH ? DSA_OPCODE_CFLUSH : DSA_OPCODE_MEMMOVE,
                           (const char *)src+offset,(char *)dst+offset,(unsigned)n,
                           o.op==FLUSH ? o.retain : o.cc,o.bof);
                stats.payload_descriptors++;
            }
            stats.wq_mask|=1u<<i;
            offset+=n; submit(q); active++; submissions++;
        }
        uint64_t deadline=ns(CLOCK_MONOTONIC)+(uint64_t)o.timeout_ms*1000000;
        unsigned pending;
        do {
            pending=0;
            for (unsigned i=0;i<active;i++) if (!status(&queues[i].done)) pending++;
            if (pending && ns(CLOCK_MONOTONIC)>deadline) fail("DSA timeout; closing WQ to drain; no fallback");
            _mm_pause();
        } while (pending);
        for (unsigned i=0;i<active;i++) {
            struct queue *q=&queues[i];
            if (status(&q->done)!=DSA_COMP_SUCCESS) completion_error(&q->done,i,-1);
            if (o.op==BATCH) {
                if (q->done.r.descs_completed!=q->count) fail("short batch completion");
                for (unsigned j=0;j<q->count;j++)
                    if (status(&q->leaf_done[j])!=DSA_COMP_SUCCESS) completion_error(&q->leaf_done[j],i,(int)j);
            }
        }
    }
    return submissions;
}

struct copy_job { const char *src; char *dst; size_t bytes; unsigned cpu; uint64_t cpu_ns; };
static void nt_copy(const char *src, char *dst, size_t bytes)
{
    for (size_t i=0;i<bytes;i+=16) {
        __m128i x=_mm_load_si128((const __m128i *)(src+i));
        _mm_stream_si128((__m128i *)(dst+i),x);
    }
    _mm_sfence(); /* every writing worker orders its own streaming stores */
}
static void *copy_worker(void *arg)
{
    struct copy_job *j=arg;
    pin(j->cpu);
    uint64_t begin=ns(CLOCK_THREAD_CPUTIME_ID);
    nt_copy(j->src,j->dst,j->bytes);
    j->cpu_ns=ns(CLOCK_THREAD_CPUTIME_ID)-begin;
    return NULL;
}

static uint64_t cpu_operation(const void *src, void *dst, size_t bytes)
{
    if (o.op==COPY) { memcpy(dst,src,bytes); return 0; }
    if (o.op==WB || o.op==INV) { cache_range(dst,bytes,o.op==INV); return 0; }
    if (o.threads==1) { nt_copy(src,dst,bytes); return 0; }
    pthread_t workers[4]; struct copy_job jobs[4];
    for (unsigned i=0;i<4;i++) {
        size_t begin=bytes*i/4, end=bytes*(i+1)/4;
        jobs[i]=(struct copy_job){(const char *)src+begin,(char *)dst+begin,end-begin,o.cpus[i],0};
        int err=pthread_create(&workers[i],NULL,copy_worker,&jobs[i]);
        if (err) fail("pthread_create: %s",strerror(err));
    }
    uint64_t total=0;
    for (unsigned i=0;i<4;i++) {
        int err=pthread_join(workers[i],NULL);
        if (err) fail("pthread_join: %s",strerror(err));
        total+=jobs[i].cpu_ns;
    }
    return total;
}

static unsigned char pattern(size_t i)
{
    return (unsigned char)(0x69 ^ (i*17) ^ (i>>8) ^ (i>>16));
}
static void fill_pattern(void *p, size_t bytes)
{
    unsigned char *v=p;
    for (size_t i=0;i<bytes;i++) v[i]=pattern(i);
}
static size_t mismatch(const void *p, size_t bytes)
{
    const volatile unsigned char *v=p;
    size_t bad=0;
    for (size_t i=0;i<bytes;i++) bad+=v[i]!=pattern(i);
    return bad;
}

static void benchmark(void)
{
    size_t bytes=o.chunks*CHUNK;
    void *src=map_dram(bytes), *dst=map_dram(bytes), *cxl=NULL;
    if (strcmp(o.direction,"d2d")) {
        cxl=map_cxl(bytes);
        if (!strcmp(o.direction,"d2c")) { munmap(dst,bytes); dst=cxl; }
        else { munmap(src,bytes); src=cxl; }
    }
    bool maintenance=o.op==FLUSH || o.op==WB || o.op==INV;
    void *target=maintenance && cxl ? cxl : dst;
    if (o.op<=FLUSH) open_queues();
    for (unsigned r=0;r<o.repeat;r++) {
        fill_pattern(src,bytes); memset(dst,0xa5,bytes);
        cache_range(src,bytes,true);
        if (strcmp(o.cache_state,"dirty")) cache_range(dst,bytes,true);
        if (!strcmp(o.cache_state,"warm")) { touch_read(src,bytes); touch_read(dst,bytes); }
        /* For maintenance use the selected target's requested cache state too. */
        if (maintenance && !strcmp(o.cache_state,"dirty")) memset(target,0xa5,bytes);
        uint64_t proc=ns(CLOCK_PROCESS_CPUTIME_ID), cpu=ns(CLOCK_THREAD_CPUTIME_ID), wall=ns(CLOCK_MONOTONIC);
        unsigned submissions=0;
        uint64_t worker_cpu=0;
        if (o.op<=FLUSH) submissions=run_dsa(src,maintenance ? target : dst,bytes);
        else worker_cpu=cpu_operation(src,maintenance ? target : dst,bytes);
        wall=ns(CLOCK_MONOTONIC)-wall; cpu=ns(CLOCK_THREAD_CPUTIME_ID)-cpu;
        proc=ns(CLOCK_PROCESS_CPUTIME_ID)-proc;
        int verified=-1;
        if (o.verify) {
            verified=maintenance ? (mismatch(target,bytes)==0) : (memcmp(src,dst,bytes)==0);
            /* Dirty maintenance target was deliberately filled with 0xa5. */
            if (maintenance && (!strcmp(o.cache_state,"dirty") || target==dst)) {
                verified=1;
                const unsigned char *v=target;
                for (size_t i=0;i<bytes;i++) if (v[i]!=0xa5) { verified=0; break; }
            }
        }
        printf("{\"kind\":\"bench\",\"fake\":%s,\"op\":\"%s\",\"direction\":\"%s\","
               "\"bytes\":%zu,\"chunks\":%u,\"offset\":%" PRIu64 ",\"dram\":\"%s\","
               "\"repeat\":%u,\"cache_state\":\"%s\",\"cc\":%u,\"bof\":%u,"
               "\"flush\":\"%s\",\"legacy_retain\":%s,\"batch_requested\":%u,"
               "\"wqs\":%u,\"engines\":%u,\"threads\":%u,\"submissions\":%u,"
               "\"wall_ns\":%" PRIu64 ",\"submit_thread_cpu_ns\":%" PRIu64 ","
               "\"process_cpu_ns\":%" PRIu64 ",\"worker_cpu_ns\":%" PRIu64 ","
               "\"gib_per_s\":%.6f,\"verified\":%d,\"cpus\":[",
               o.fake?"true":"false",o.op_name,o.direction,bytes,o.chunks,o.offset,o.dram,r,
               o.cache_state,o.cc,o.bof,o.retain?"retain":"invalidate",o.legacy_retain?"true":"false",
               o.op==BATCH?o.batch:0,o.op<=FLUSH?o.nwq:0,o.op<=FLUSH?queues[0].engines:0,
               o.op==NT?o.threads:1,submissions,wall,cpu,proc,worker_cpu,
               (double)bytes/(1024*1024*1024)*1e9/(double)wall,verified);
        for (unsigned i=0;i<o.ncpu;i++) printf("%s%u",i?",":"",o.cpus[i]);
        printf("],\"batch_actual_min\":%u,\"batch_actual_max\":%u,"
               "\"payload_descriptors\":%u,\"padded_noops\":%u,\"wqs_used\":%u,\"wq_paths\":[",
               stats.batch_min,stats.batch_max,stats.payload_descriptors,stats.padded_noops,
               (unsigned)__builtin_popcount(stats.wq_mask));
        for (unsigned i=0;i<o.nwq;i++) { if (i) putchar(','); json_string(o.wq[i]); }
        printf("],\"dax\":"); if (o.dax) json_string(o.dax); else printf("null");
        puts("}"); fflush(stdout);
        if (verified==0) fail("byte comparison failed");
    }
    close_queues(); munmap(src,bytes); munmap(dst,bytes);
}

/* Probe control travels over TCP, never over the tested CXL cache lines.
 * Fixed network-endian words reject mismatched case/size. Local offsets may
 * differ with DAX geometry; both are recorded, not treated as physical IDs. */
static void send_word(int fd, uint64_t word)
{
    uint64_t wire=htobe64(word); const char *p=(void *)&wire;
    size_t left=8;
    while (left) {
        ssize_t n=send(fd,p,left,MSG_NOSIGNAL);
        if (n<=0) fail("probe send: %s",strerror(errno));
        p+=n; left-=(size_t)n;
    }
}
static uint64_t recv_word(int fd)
{
    uint64_t wire; char *p=(void *)&wire; size_t left=8;
    while (left) {
        ssize_t n=recv(fd,p,left,0);
        if (n<=0) fail("probe receive disconnected/timed out");
        p+=n; left-=(size_t)n;
    }
    return be64toh(wire);
}
static void expect_word(int fd, uint64_t expected)
{
    if (recv_word(fd)!=expected) fail("probe protocol mismatch");
}
static int probe_socket(bool a)
{
    int fd=socket(AF_INET,SOCK_STREAM|SOCK_CLOEXEC,0);
    if (fd<0) fail("socket: %s",strerror(errno));
    struct sockaddr_in address={.sin_family=AF_INET,.sin_port=htons(o.port)};
    if (inet_pton(AF_INET,o.peer?o.peer:"127.0.0.1",&address.sin_addr)!=1) fail("--peer requires IPv4");
    struct timeval tv={.tv_sec=o.timeout_ms/1000,.tv_usec=(o.timeout_ms%1000)*1000};
    if (setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&tv,sizeof(tv)) ||
        setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&tv,sizeof(tv))) fail("socket timeout setup");
    if (a) {
        int yes=1;
        if (setsockopt(fd,SOL_SOCKET,SO_REUSEADDR,&yes,sizeof(yes)) ||
            bind(fd,(struct sockaddr *)&address,sizeof(address)) || listen(fd,1))
            fail("probe listen: %s",strerror(errno));
        fprintf(stderr,"probe A listening on %s:%u\n",o.peer?o.peer:"127.0.0.1",o.port);
        int peer=accept4(fd,NULL,NULL,SOCK_CLOEXEC);
        if (peer<0) fail("probe accept: %s",strerror(errno));
        close(fd); fd=peer;
        if (setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&tv,sizeof(tv)) ||
            setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&tv,sizeof(tv))) fail("peer timeout setup");
    } else if (connect(fd,(struct sockaddr *)&address,sizeof(address))) {
        fail("probe connect: %s",strerror(errno));
    }
    return fd;
}

static void probe(void)
{
    bool a=!strcmp(o.probe,"a");
    size_t bytes=o.chunks*CHUNK;
    void *cxl=map_cxl(bytes), *src=a ? map_dram(bytes) : NULL;
    if (a) { fill_pattern(src,bytes); cache_range(src,bytes,true); open_queues(); }
    int fd=probe_socket(a);
    uint64_t config=((uint64_t)o.invalidate<<32)|((uint64_t)o.fake<<16)|o.dirty;
    uint64_t peer_offset;
    if (a) {
        send_word(fd,0x44534150524f4231ULL); send_word(fd,bytes);
        send_word(fd,o.offset); send_word(fd,config); expect_word(fd,1);
        peer_offset=recv_word(fd);
        memset(cxl,0x11,bytes); cache_range(cxl,bytes,false);
        send_word(fd,2); expect_word(fd,3); /* B now holds clean old data */
        if (o.dirty) { memset(cxl,0x3c,bytes); _mm_sfence(); }
        uint64_t cpu=ns(CLOCK_THREAD_CPUTIME_ID), wall=ns(CLOCK_MONOTONIC);
        run_dsa(src,cxl,bytes);
        wall=ns(CLOCK_MONOTONIC)-wall; cpu=ns(CLOCK_THREAD_CPUTIME_ID)-cpu;
        send_word(fd,4); uint64_t first_bad=recv_word(fd);
        /* Force any surviving A dirty old lines out, without first reading CXL. */
        cache_range(cxl,bytes,false);
        send_word(fd,5); uint64_t final_bad=recv_word(fd);
        printf("{\"kind\":\"probe\",\"role\":\"a\",\"fake\":%s,\"bytes\":%zu,"
               "\"offset\":%" PRIu64 ",\"peer_offset\":%" PRIu64 ",\"invalidate\":%u,\"dirty\":%u,"
               "\"first_bad\":%" PRIu64 ",\"after_a_writeback_bad\":%" PRIu64 ","
               "\"wall_ns\":%" PRIu64 ",\"submit_thread_cpu_ns\":%" PRIu64 "}\n",
               o.fake?"true":"false",bytes,o.offset,peer_offset,o.invalidate,o.dirty,first_bad,final_bad,wall,cpu);
        if ((o.invalidate && first_bad) || final_bad) fail("probe visibility/late overwrite failure");
    } else {
        expect_word(fd,0x44534150524f4231ULL); expect_word(fd,bytes);
        peer_offset=recv_word(fd); expect_word(fd,config); send_word(fd,1); send_word(fd,o.offset);
        expect_word(fd,2); cache_range(cxl,bytes,true);
        const volatile unsigned char *v=cxl;
        for (size_t i=0;i<bytes;i++) if (v[i]!=0x11) fail("probe baseline not visible");
        send_word(fd,3); expect_word(fd,4);
        if (o.invalidate) cache_range(cxl,bytes,true);
        size_t first_bad=mismatch(cxl,bytes), old=0, dirty=0;
        /* The first complete scan above is the actual measurement; these are diagnostics. */
        for (size_t i=0;i<bytes;i++) { old+=v[i]==0x11; dirty+=v[i]==0x3c; }
        send_word(fd,first_bad); expect_word(fd,5);
        cache_range(cxl,bytes,true); size_t final_bad=mismatch(cxl,bytes);
        send_word(fd,final_bad);
        printf("{\"kind\":\"probe\",\"role\":\"b\",\"fake\":%s,\"bytes\":%zu,"
               "\"offset\":%" PRIu64 ",\"peer_offset\":%" PRIu64 ",\"invalidate\":%u,\"dirty\":%u,"
               "\"first_bad\":%zu,\"old_byte_count_second_scan\":%zu,"
               "\"dirty_byte_count_second_scan\":%zu,\"after_a_writeback_bad\":%zu}\n",
               o.fake?"true":"false",bytes,o.offset,peer_offset,o.invalidate,o.dirty,first_bad,old,dirty,final_bad);
        if ((o.invalidate && first_bad) || final_bad) fail("probe visibility/late overwrite failure");
    }
    close(fd); close_queues(); munmap(cxl,bytes); if (src) munmap(src,bytes);
}

static void selftest(void)
{
    struct queue *q=&queues[0];
    descriptor(&q->top,&q->done,DSA_OPCODE_MEMMOVE,(void *)0x1122334455667788ULL,
               (void *)0x8877665544332200ULL,CHUNK,true,true);
    const unsigned char *raw=(void *)&q->top;
    if (raw[4]!=0x0e || raw[5]!=0x01 || raw[6]!=0 || raw[7]!=0x03 ||
        raw[16]!=0x88 || raw[23]!=0x11 || raw[24]!=0 || raw[31]!=0x88 ||
        raw[32]!=0 || raw[33]!=0 || raw[34]!=0x20 || raw[35]!=0 ||
        q->top.pasid || q->top.priv) fail("memmove wire descriptor selftest");
    descriptor(&q->top,&q->done,DSA_OPCODE_CFLUSH,(void *)1,(void *)0x2000,4096,false,false);
    if (q->top.src_addr || q->top.dst_addr!=0x2000 || q->top.flags!=12 || raw[7]!=0x20)
        fail("flush address/flags selftest");
    if (flags_for(DSA_OPCODE_CFLUSH,true,true)!=0x10e ||
        flags_for(DSA_OPCODE_BATCH,true,true)!=12 || flags_for(DSA_OPCODE_NOOP,true,true)!=12)
        fail("reserved flag selftest");
    /* Use real arrays: even the unused padded NOOP must avoid pointer UB. */
    char *src=map_dram(2*CHUNK), *dst=map_dram(2*CHUNK);
    fill_pattern(src,2*CHUNK);
    make_batch(q,src,dst,1);
    if (q->top.desc_count!=2 || q->top.dst_addr || q->top.flags!=12 ||
        q->leaves[1].opcode!=DSA_OPCODE_NOOP || q->leaves[1].xfer_size ||
        (uintptr_t)q->leaves%64 || (uintptr_t)&q->done%32) fail("batch padding/alignment selftest");
    emulate(&q->top);
    if (status(&q->done)!=1 || q->done.r.descs_completed!=2 || memcmp(src,dst,CHUNK))
        fail("fake batch execution selftest");
    make_batch(q,src,dst,2); emulate(&q->top);
    if (memcmp(src,dst,2*CHUNK)) fail("two-leaf fake copy selftest");
    munmap(src,2*CHUNK); munmap(dst,2*CHUNK);
    puts("{\"kind\":\"selftest\",\"fake\":true,\"passed\":true}");
}

int main(int argc, char **argv)
{
    parse(argc,argv);
    atexit(close_queues);
    if (o.selftest) { selftest(); return 0; }
    check_cpu();
    if (o.probe) probe(); else benchmark();
    return 0;
}

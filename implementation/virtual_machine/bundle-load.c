/* Replay one measured CPU/RSS pair per guest monotonic second. A resident
 * process keeps the anonymous working set across command fences and hand-off. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <signal.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define MIB (1024UL * 1024)
#define SECOND 1000000000LL
static struct sockaddr_un endpoint = {.sun_family=AF_UNIX, .sun_path="/tmp/e2-bundle-load.sock"};
static pthread_barrier_t barrier;
static int workers;
static int64_t deadline, quota;

static int64_t ns(clockid_t clock) {
    struct timespec t;
    if (clock_gettime(clock, &t)) abort();
    return t.tv_sec * SECOND + t.tv_nsec;
}

static void *burn(void *unused) {
    (void)unused;
    volatile uint32_t x = 1;
    for (;;) {
        pthread_barrier_wait(&barrier);
        int64_t stop = ns(CLOCK_THREAD_CPUTIME_ID) + quota;
        while (quota && ns(CLOCK_MONOTONIC) < deadline && ns(CLOCK_THREAD_CPUTIME_ID) < stop)
            for (int i = 0; i < 4096; i++) x = 1664525u * x + 1013904223u;
        pthread_barrier_wait(&barrier);
    }
    return NULL;
}

static size_t available_mib(void) {
    char line[160];
    unsigned long kib;
    FILE *info = fopen("/proc/meminfo", "r");
    if (!info) abort();
    while (fgets(line, sizeof(line), info)) {
        if (sscanf(line, "MemAvailable: %lu kB", &kib) == 1) {
            fclose(info);
            return kib / 1024;
        }
    }
    abort();
}

static size_t resize(unsigned char *arena, size_t resident, size_t capacity, double rss) {
    size_t limit = resident + available_mib();
    limit = limit > 96 ? limit - 96 : 0;  /* keep kernel and protocol headroom */
    size_t next = (size_t)fmin(round(rss), fmin(limit, capacity));
    if (next < resident && madvise(arena+next*MIB, (resident-next)*MIB, MADV_DONTNEED)) abort();
    for (size_t p=resident*MIB; p<next*MIB; p+=4096) arena[p]=1;
    return next;
}

static int serve(int listener, const char *trace) {
    FILE *samples = fopen(trace, "r");
    workers = sysconf(_SC_NPROCESSORS_ONLN);
    size_t capacity = sysconf(_SC_PHYS_PAGES) * (size_t)sysconf(_SC_PAGESIZE) / MIB;
    unsigned char *arena = mmap(NULL, capacity * MIB, PROT_READ|PROT_WRITE,
                                MAP_PRIVATE|MAP_ANONYMOUS|MAP_NORESERVE, -1, 0);
    if (!samples || arena == MAP_FAILED || workers < 1 || workers > 8) return 1;
    madvise(arena, capacity*MIB, MADV_NOHUGEPAGE);
    if (pthread_barrier_init(&barrier, NULL, workers+1)) return 1;
    for (int i=0; i<workers; i++) {
        pthread_t t;
        if (pthread_create(&t, NULL, burn, NULL)) return 1;
        pthread_detach(t);
    }
    size_t resident=0;
    int row=0;
    for (;;) {
        int fd=accept(listener, NULL, NULL);
        if (fd<0) return 1;
        FILE *io=fdopen(fd, "r+");
        int first, end;
        if (!io || fscanf(io, "%d %d", &first, &end)!=2) return 1;
        if (first==-1 && row==0 && end==0) {
            double cpu, rss;
            if (fscanf(samples,"%lf %lf",&cpu,&rss)!=2 || !(rss>=0)) return 1;
            resident=resize(arena,resident,capacity,rss);
            rewind(samples);
        } else if (first!=row || end<=row) return 1;
        int64_t origin=ns(CLOCK_MONOTONIC);
        for (; row<end; row++) {
            double cores, rss;
            if (fscanf(samples, "%lf %lf", &cores, &rss)!=2 || !(rss>=0)) return 1;
            /* The library's per-second CPU is a counter difference; noise can make
             * it slightly negative. Replay such a second as idle. */
            if (!(cores>=0)) cores=0;
            int64_t start_cpu=ns(CLOCK_PROCESS_CPUTIME_ID);
            deadline=ns(CLOCK_MONOTONIC)+SECOND;
            size_t next=resize(arena,resident,capacity,rss);
            /* Revisit 1/64 of the working set each second, including after promotion. */
            for (size_t p=(row%64)*4096UL; p<next*MIB; p+=64*4096UL) arena[p]++;
            resident=next;
            int64_t remaining=(int64_t)(fmin(cores,workers)*SECOND)-(ns(CLOCK_PROCESS_CPUTIME_ID)-start_cpu);
            quota=remaining>0 ? remaining/workers : 0;
            pthread_barrier_wait(&barrier);
            pthread_barrier_wait(&barrier);
            struct timespec until={deadline/SECOND,deadline%SECOND};
            while (clock_nanosleep(CLOCK_MONOTONIC,TIMER_ABSTIME,&until,NULL)==EINTR) {}
            printf("E2_SAMPLE %d %.6f %.6f %.2f %zu %.6f\n",row,cores,
                   (ns(CLOCK_PROCESS_CPUTIME_ID)-start_cpu)/(double)SECOND,rss,resident,
                   (ns(CLOCK_MONOTONIC)-origin)/(double)SECOND-(row-first+1));
            fflush(stdout);
        }
        if (write(fd,"K",1)!=1) return 1;
        fclose(io);
    }
}

int main(int argc, char **argv) {
    if ((argc==5 || argc==6) && !strcmp(argv[1], "exec")) {
        /* Commands are immutable byte ranges in the manifest's guest payload.
         * Preserve trailing newlines and avoid sending base64 over the UART. */
        int fd=open(argv[2], O_RDONLY|O_CLOEXEC);
        off_t offset=atoll(argv[3]);
        long length=atol(argv[4]);
        if (fd<0 || offset<0 || length<=0 || length>=131072) return 253;
        char *command=malloc(length+1);
        if (!command || pread(fd,command,length,offset)!=length) return 253;
        command[length]=0;
        if (argc==5) {
            execl("/bin/sh", "sh", "-c", command, (char *)NULL);
            return 253;
        }
        /* The recorded agent killed this command at its tool timeout. Do the
         * same: kill the whole process group after the limit and report 124. */
        int limit=atoi(argv[5]);
        pid_t child=fork();
        if (child<0) return 253;
        if (!child) {
            setpgid(0,0);
            execl("/bin/sh", "sh", "-c", command, (char *)NULL);
            _exit(253);
        }
        setpgid(child,child);
        int64_t until=ns(CLOCK_MONOTONIC)+(int64_t)limit*SECOND;
        for (;;) {
            int status;
            pid_t r=waitpid(child,&status,WNOHANG);
            if (r==child) return WIFEXITED(status) ? WEXITSTATUS(status) : 128+WTERMSIG(status);
            if (r<0) return 253;
            if (ns(CLOCK_MONOTONIC)>=until) {
                kill(-child,SIGKILL);
                waitpid(child,&status,0);
                return 124;
            }
            struct timespec pause={0,50*1000*1000};
            nanosleep(&pause,NULL);
        }
    }
    if (argc!=4) return 2;
    int first=atoi(argv[2]), end=atoi(argv[3]);
    if (first==-1 || (!first && access(endpoint.sun_path,F_OK))) {
        int listener=socket(AF_UNIX,SOCK_STREAM,0);
        if (listener<0 || bind(listener,(struct sockaddr *)&endpoint,sizeof(endpoint)) || listen(listener,1)) return 2;
        pid_t pid=fork();
        if (pid<0) return 2;
        if (!pid) {
            /* No serial RPC pipe is retained. Per-second observations go to the guest console. */
            if (!freopen("/dev/ttyS0","w",stdout)) return 2;
            return serve(listener,argv[1]);
        }
        close(listener);
    }
    int fd=socket(AF_UNIX,SOCK_STREAM,0);
    char result;
    if (fd<0 || connect(fd,(struct sockaddr *)&endpoint,sizeof(endpoint)) || dprintf(fd,"%d %d\n",first,end)<0) return 2;
    shutdown(fd,SHUT_WR);
    return read(fd,&result,1)==1 && result=='K' ? 0 : 2;
}

#define _GNU_SOURCE
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

int main(int argc, char **argv)
{
    if (argc != 3)
        return 2;
    size_t size = strtoul(argv[1], NULL, 10) << 20;
    long seconds = strtol(argv[2], NULL, 10);
    size_t page = sysconf(_SC_PAGESIZE);
    sigset_t signals;
    sigemptyset(&signals);
    sigaddset(&signals, SIGUSR1);
    if (sigprocmask(SIG_BLOCK, &signals, NULL))
        return 1;
    volatile unsigned char *data = mmap(NULL, size, PROT_READ | PROT_WRITE,
                                       MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (data == MAP_FAILED)
        return 1;
    for (size_t i = 0; i < size; i += page)
        data[i] = 1;
    printf("%lx\n", (unsigned long)data);
    fflush(stdout);
    int sig;
    if (sigwait(&signals, &sig))
        return 1;
    struct timespec start, now;
    clock_gettime(CLOCK_MONOTONIC, &start);
    do {
        for (size_t i = 0; i < size; i += page)
            data[i]++;
        clock_gettime(CLOCK_MONOTONIC, &now);
    } while (now.tv_sec - start.tv_sec < seconds);
    puts("touched");
    fflush(stdout);
    return sigwait(&signals, &sig);
}

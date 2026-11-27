/* Guest-side helper for the tier-ratio runs (static, copied onto each job disk).

   trx sample MS OUT         every MS ms append one line to OUT: t_ns, then node0 and node1 meminfo fields
                             (MemFree FilePages AnonPages Shmem SUnreclaim PageTables, KiB), then the VMSTAT counters.
   trx run IDX TIMEOUT CMD   run "/job/run CMD" in its own session with stdout+stderr to /job/out/IDX.out, kill the
                             session after TIMEOUT s, and append one line to /job/out/cmds.tsv:
                             idx rc t0_ns t1_ns wall_ns child_user_us child_sys_us guest_busy_ticks
                             node{0,1} {FilePages,AnonPages} before and after (KiB), VMSTAT deltas.
                             Prints "SWE_CMD_START idx" / "SWE_CMD_END idx rc" on stdout (the serial console).
   trx snap OUT              append one sample line (as `sample`) to OUT once.
   trx turn IDX K OUT        turn-end demotion (guest kernel patch, /sys/kernel/mm/page_idle/turn): node 0 folios not
                             touched for K turns move to node 1 (K = 0: only mark and count), then node 1 is counted
                             and marked. Appends "idx k <node 0 result> <node 1 result> node0_ns total_ns" to OUT and
                             prints the total seconds. IDX = -1 is the first marking before command 0.
   trx demote-all IDX FROM TO DROP_CLEAN OUT  synchronous whole-LRU demotion, result TSV + guest wall ns.
   (trx2: the run row also has node-0 MemFree before and after, KiB, after the node file/anon fields.) */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/kernel-page-flags.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "balloon-stats.h"

static const char *VMSTAT[] = {
    "pgpromote_success", "pgpromote_candidate", "pgdemote_kswapd", "pgdemote_direct", "pgdemote_khugepaged",
    "numa_hint_faults", "numa_hint_faults_local", "numa_pages_migrated", "numa_pte_updates", "pgmigrate_success",
    "pgmigrate_fail", "pgsteal_kswapd", "pgsteal_direct", "pgscan_kswapd", "pgscan_direct", "workingset_refault_anon",
    "workingset_refault_file", "pgmajfault", "pgfault", "pgalloc_normal", "pgalloc_dma32", "pgalloc_movable",
    "numa_foreign", "numa_miss", "numa_local", "numa_other", "pswpin", "pswpout", "thp_fault_alloc",
    "nr_promoted", "pgdemote_proactive", "pgsteal_proactive", "kswapd_low_wmark_hit_quickly",
    "kswapd_high_wmark_hit_quickly", "allocstall_normal", "allocstall_movable", "allocstall_dma32", "compact_stall",
    "numa_hit", "pgpgin", "pgpgout", "disk_reads", "disk_read_sectors", "disk_read_ms", NULL};
#define NV ((int)(sizeof(VMSTAT) / sizeof(VMSTAT[0])) - 1)
static const char *MEMF[] = {"MemFree:", "FilePages:", "AnonPages:", "Shmem:", "SUnreclaim:", "PageTables:",
                             "MemTotal:", "Used:", "Slab:", "KernelStack:", NULL};
#define NM ((int)(sizeof(MEMF) / sizeof(MEMF[0])) - 1)
static int mem_fields = 8;  /* Original sampler schema ends at Used. */

static long long now_ns(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

static char buf[1 << 16];

static int slurp(const char *path) {
  int fd = open(path, O_RDONLY);
  if (fd < 0) return -1;
  int n = 0, r;
  while ((r = read(fd, buf + n, sizeof(buf) - 1 - n)) > 0) n += r;
  close(fd);
  buf[n] = 0;
  return n;
}

static void vmstat(long long *v) {
  for (int i = 0; i < NV; i++) v[i] = 0;
  if (slurp("/proc/vmstat") < 0) return;
  for (char *line = buf; line && *line;) {
    char *nl = strchr(line, '\n');
    if (nl) *nl = 0;
    char *sp = strchr(line, ' ');
    if (sp) {
      *sp = 0;
      for (int i = 0; VMSTAT[i]; i++)
        if (!strcmp(line, VMSTAT[i])) { v[i] = atoll(sp + 1); break; }
    }
    line = nl ? nl + 1 : NULL;
  }
  /* Whole virtio disks only, no partition double counting. Sectors are 512 B.
     These three counters share the sample/run schema with the vmstat fields. */
  if (slurp("/proc/diskstats") < 0) return;
  for (char *line = buf; line && *line;) {
    char *nl = strchr(line, '\n'), name[32];
    long long reads, merged, sectors, ms;
    if (nl) *nl = 0;
    if (sscanf(line, "%*u %*u %31s %lld %lld %lld %lld", name,
               &reads, &merged, &sectors, &ms) == 5 &&
        strlen(name) == 3 && name[0] == 'v' && name[1] == 'd') {
      v[NV - 3] += reads;
      v[NV - 2] += sectors;
      v[NV - 1] += ms;
    }
    line = nl ? nl + 1 : NULL;
  }
}

static void nodemem(int node, long long *m) {
  char path[96];
  for (int i = 0; i < NM; i++) m[i] = -1;
  snprintf(path, sizeof(path), "/sys/devices/system/node/node%d/meminfo", node);
  if (slurp(path) < 0) return;
  for (char *line = buf; line && *line;) {
    char *nl = strchr(line, '\n');
    if (nl) *nl = 0;
    /* "Node 0 MemFree:   123 kB" */
    char key[64];
    long long val;
    int nd;
    if (sscanf(line, "Node %d %63s %lld", &nd, key, &val) == 3)
      for (int i = 0; i < mem_fields; i++)
        if (!strcmp(key, MEMF[i])) { m[i] = val; break; }
    line = nl ? nl + 1 : NULL;
  }
  if (m[0] >= 0 && m[6] >= 0) m[7] = m[6] - m[0];
}

static long long busy_ticks(void) {
  if (slurp("/proc/stat") < 0) return -1;
  long long f[10] = {0};
  sscanf(buf, "cpu %lld %lld %lld %lld %lld %lld %lld %lld", &f[0], &f[1], &f[2], &f[3], &f[4], &f[5], &f[6], &f[7]);
  return f[0] + f[1] + f[2] + f[5] + f[6] + f[7]; /* user nice system irq softirq steal */
}

/* /proc/stat is guest-wide; user includes nice, sys excludes irq/softirq. */
static const char *CPUF[] = {"cpu_user_ticks", "cpu_sys_ticks", "cpu_softirq_ticks",
                            "cpu_iowait_ticks", "cpu_irq_ticks", "cpu_steal_ticks"};
#define NC 6
static void cpu_ticks(long long *v) {
  long long f[8] = {0};
  for (int i = 0; i < NC; i++) v[i] = -1;
  if (slurp("/proc/stat") < 0) return;
  if (sscanf(buf, "cpu %lld %lld %lld %lld %lld %lld %lld %lld",
             &f[0], &f[1], &f[2], &f[3], &f[4], &f[5], &f[6], &f[7]) != 8) return;
  v[0] = f[0] + f[1]; v[1] = f[2]; v[2] = f[6];
  v[3] = f[4]; v[4] = f[5]; v[5] = f[7];
}

static void boundary(int idx, const char *phase, const char *path) {
  long long m[2][NM], cpu[NC], t = now_ns();
  cpu_ticks(cpu);
  nodemem(0, m[0]); nodemem(1, m[1]);
  FILE *out = fopen(path, "a+");
  if (!out) { perror(path); exit(1); }
  if (fseek(out, 0, SEEK_END) == 0 && ftell(out) == 0) {
    fprintf(out, "idx\tphase\tt_ns\tn0_used_kib\tn1_used_kib\tn0_file_kib\tn1_file_kib\tn0_anon_kib\tn1_anon_kib");
    for (int i = 0; i < NC; i++) fprintf(out, "\t%s", CPUF[i]);
    fprintf(out, "\n");
  }
  fprintf(out, "%d\t%s\t%lld\t%lld\t%lld\t%lld\t%lld\t%lld\t%lld",
          idx, phase, t, m[0][7], m[1][7], m[0][1], m[1][1], m[0][2], m[1][2]);
  for (int i = 0; i < NC; i++) fprintf(out, "\t%lld", cpu[i]);
  fprintf(out, "\n");
  fclose(out);
}

static void sample_line(FILE *out) {
  long long m[2][NM], v[NV], cpu[NC];
  long long t = now_ns();
  nodemem(0, m[0]);
  nodemem(1, m[1]);
  vmstat(v);
  cpu_ticks(cpu);
  fprintf(out, "%lld", t);
  for (int n = 0; n < 2; n++)
    for (int i = 0; i < mem_fields; i++) fprintf(out, "\t%lld", m[n][i]);
  for (int i = 0; i < NV; i++) fprintf(out, "\t%lld", v[i]);
  for (int i = 0; i < NC; i++) fprintf(out, "\t%lld", cpu[i]);
  fprintf(out, "\n");
}

static volatile sig_atomic_t timed_out;
static void on_alarm(int s) { (void)s; timed_out = 1; }

static int sysfs_op(const char *path, const char *cmd, char *res, size_t len) {
  int fd = open(path, O_RDWR);
  if (fd < 0) return -1;
  if (write(fd, cmd, strlen(cmd)) != (ssize_t)strlen(cmd)) {
    int saved = errno; close(fd); errno = saved; return -1;
  }
  lseek(fd, 0, SEEK_SET);
  int n = read(fd, res, len - 1);
  close(fd);
  if (n <= 0) return -1;
  res[n] = 0;
  char *nl = strchr(res, '\n');
  if (nl) *nl = 0;
  for (char *c = res; *c; c++) if (*c == ' ') *c = '\t';
  return 0;
}

static int turn_main(int idx, int k, const char *path) {
  char r0[200] = "-", r1[200] = "-", cmd[64];
  long long t0 = now_ns();
  if (k > 0 && idx >= 0) snprintf(cmd, sizeof(cmd), "0 1 %d", k);
  else snprintf(cmd, sizeof(cmd), "0 -1 1");
  if (sysfs_op("/sys/kernel/mm/page_idle/turn", cmd, r0, sizeof(r0)) < 0) snprintf(r0, sizeof(r0), "error\t%d", errno);
  long long t1 = now_ns();
  if (sysfs_op("/sys/kernel/mm/page_idle/turn", "1 -1 1", r1, sizeof(r1)) < 0) snprintf(r1, sizeof(r1), "error\t%d", errno);
  long long t2 = now_ns();
  FILE *out = fopen(path, "a");
  if (out) {
    fprintf(out, "%d\t%d\t%s\t%s\t%lld\t%lld\n", idx, k, r0, r1, t1 - t0, t2 - t0);
    fclose(out);
  }
  printf("%.3f\n", (t2 - t0) / 1e9);
  return 0;
}

/* demote: four inputs + 11 kernel fields + wall; promote: four + 13 + wall.
   operations.tsv adds exact CLOCK_MONOTONIC endpoints and this process's
   RUSAGE_SELF system CPU delta around the synchronous sysfs transaction. */
static long long op_start, op_end;
static long long system_ns(void) {
  struct rusage ru;
  getrusage(RUSAGE_SELF, &ru);
  return ru.ru_stime.tv_sec * 1000000000LL + ru.ru_stime.tv_usec * 1000LL;
}
static int migrate_main(int argc, char **argv, int promote) {
  if (argc != 7) return 2;
  long long values[4];
  for (int i = 0; i < 4; i++) {
    char *end;
    errno = 0;
    values[i] = strtoll(argv[i + 2], &end, 10);
    if (errno || !*argv[i + 2] || *end || values[i] < (i == 0 ? -1 : 0)) return 2;
  }
  if (values[1] > 2147483647 || values[2] > 2147483647 || (!promote && values[3] > 1)) return 2;
  FILE *out = fopen(argv[6], "a");
  if (!out) { perror(argv[6]); return 1; }
  char cmd[96], result[512], sysfs[128];
  const char *operation = promote ? "promote_back" : "demote_all";
  snprintf(sysfs, sizeof(sysfs), "/sys/kernel/mm/page_idle/%s", operation);
  snprintf(cmd, sizeof(cmd), "%lld %lld %lld", values[1], values[2], values[3]);
  long long cpu = system_ns();
  op_start = now_ns();
  if (sysfs_op(sysfs, cmd, result, sizeof(result)) < 0) {
    perror(operation); fclose(out); return 1;
  }
  op_end = now_ns();
  cpu = system_ns() - cpu;
  if (!promote && access("/job/promote-back", F_OK) == 0) {
    FILE *records = fopen("/sys/kernel/mm/page_idle/promote_back_records", "r");
    if (records) {
      unsigned long saved[6];
      for (int i = 0; i < 6; i++)
        if (fscanf(records, "%lu", &saved[i]) != 1) { fclose(records); fclose(out); return 1; }
      fclose(records);
      records = fopen("/job/out/records.tsv", "a+");
      if (!records) { fclose(out); return 1; }
      if (fseek(records, 0, SEEK_END) == 0 && ftell(records) == 0)
        fprintf(records, "idx\trecorded_folios\trecorded_pages\tgone_pages\tmoved_pages\tbitmap_bytes\tbitmap_nodes\n");
      fprintf(records, "%lld", values[0]);
      for (int i = 0; i < 6; i++) fprintf(records, "\t%lu", saved[i]);
      fprintf(records, "\n");
      if (fclose(records)) { fclose(out); return 1; }
    }
  }
  int rc = fprintf(out, "%lld\t%lld\t%lld\t%lld\t%s\t%lld\n",
                   values[0], values[1], values[2], values[3], result, op_end - op_start) < 0;
  if (fclose(out)) rc = 1;
  out = fopen("/job/out/operations.tsv", "a+");
  if (!out) return 1;
  if (fseek(out, 0, SEEK_END) == 0 && ftell(out) == 0) fprintf(out, "idx\toperation\tt0_ns\tt1_ns\tguest_kernel_cpu_ns\n");
  fprintf(out, "%lld\t%s\t%lld\t%lld\t%lld\n", values[0], operation, op_start, op_end, cpu);
  if (fclose(out)) rc = 1;
  printf("%.6f\n", (op_end - op_start) / 1e9);
  return rc;
}

/* One headerless TSV row per operation, like demote-all. During a decrease
   the E workload can start as soon as all releasable excess pages are free.
   An outstanding DISCARD can only become releasable after a full ACK. */
static int balloon_main(int argc, char **argv, int set) {
  struct balloon_snapshot snap = {0};
  unsigned long node = 0, pages = 0;
  char path[128], result[32], number[32], *end;
  long long start = now_ns();
  if (argc != (set ? 5 : 3)) return 2;
  if (set) {
    errno = 0;
    node = strtoul(argv[2], &end, 10);
    if (errno || argv[2][0] < '0' || argv[2][0] > '9' || *end) return 2;
    pages = strtoul(argv[3], &end, 10);
    if (errno || argv[3][0] < '0' || argv[3][0] > '9' || *end) return 2;
  }
  FILE *out = fopen(argv[argc - 1], "a");
  if (!out) { perror(argv[argc - 1]); return 1; }
  int rc = 1;
  if (set) {
    snprintf(path, sizeof(path), BALLOON_DIR "target_node%lu", node);
    snprintf(number, sizeof(number), "%lu", pages);
    if (sysfs_op(path, number, result, sizeof(result)) < 0) { perror(path); goto done; }
  }
  for (;;) {
    if (read_balloon_stats(&snap)) { perror(BALLOON_DIR "stats"); goto done; }
    if (!set) break;
    if (node >= snap.count || snap.nodes[node].target != pages) {
      fprintf(stderr, "balloon target changed during set\n");
      goto done;
    }
    if (snap.nodes[node].held <= pages || !snap.nodes[node].returned) break;
    usleep(1000);
  }
  long long finish = now_ns();
  if (set) fprintf(out, "%lu\t%lu\t", node, pages);
  fprintf(out, "%lld", start);
  for (int i = 0; i < snap.nr_counters; i++) fprintf(out, "\t%llu", snap.counters[i]);
  for (size_t i = 0; i < snap.count; i++) {
    struct balloon_node_stats *n = &snap.nodes[i];
    fprintf(out, "\t%llu\t%llu\t%llu\t%llu\t%llu",
            n->held, n->returned, n->pending, n->target, n->last_sync_target);
  }
  fprintf(out, "\t%lld\n", finish - start);
  rc = ferror(out) != 0;
done:
  free(snap.nodes);
  return fclose(out) || rc;
}

/* LLM wait starts at the previous command's measured end, including the
   background fence and all demotion/promotion/bookkeeping in that budget. */
static int wait_gap(const char *text) {
  char *end; errno = 0;
  double seconds = strtod(text, &end);
  if (errno || !*text || *end || !(seconds >= 0 && seconds < 1e8)) return 2;
  long long previous = now_ns();
  FILE *file = fopen("/job/out/last-end.txt", "r");
  if (file) { if (fscanf(file, "%lld", &previous) != 1) { fclose(file); return 1; } fclose(file); }
  long long target = previous + (long long)(seconds * 1e9);
  struct timespec deadline = {target / 1000000000LL, target % 1000000000LL};
  int result;
  do { result = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &deadline, NULL); } while (result == EINTR);
  return result ? 1 : 0;
}

/* Bitmap indices are m0 RAMBlock offsets, including across the PCI hole. Reading
   kpageflags inspects struct page; it does not fault the free guest frames in. */
static int free_map(int idx) {
  struct timespec cpu0, cpu1;
  long long start = now_ns(), before[NM], after[NM];
  clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu0);
  FILE *map = fopen("/job/hosttier-map", "r");
  int fd = open("/proc/kpageflags", O_RDONLY);
  unsigned long pages, pfn, count, offset;
  if (!map || fd < 0 || fscanf(map, "%lu", &pages) != 1 || !pages) return 1;
  size_t bytes = (pages + 7) / 8;
  unsigned char *bits = calloc(bytes, 1);
  if (!bits) return 1;
  nodemem(0, before);
  int fields;
  while ((fields = fscanf(map, "%lu %lu %lu", &pfn, &count, &offset)) == 3) {
    if (offset > pages || count > pages - offset) return 1;
    while (count) {
      uint64_t flags[4096];
      size_t n = count < 4096 ? count : 4096;
      size_t size = n * sizeof(*flags);
      if (pread(fd, flags, size, pfn * sizeof(*flags)) != (ssize_t)size) return 1;
      for (size_t i = 0; i < n; i++)
        if (flags[i] & (1UL << KPF_BUDDY))
          bits[(offset + i) / 8] |= 1U << ((offset + i) % 8);
      offset += n;
      pfn += n;
      count -= n;
    }
  }
  if (fields != EOF || ferror(map)) return 1;
  fclose(map);
  close(fd);
  nodemem(0, after);
  char path[80];
  snprintf(path, sizeof(path), "/job/out/free-%d.bin", idx);
  FILE *out = fopen(path, "wb");
  if (!out || fwrite(bits, 1, bytes, out) != bytes || fclose(out)) return 1;
  free(bits);
  clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu1);
  long long cpu_ns = (cpu1.tv_sec - cpu0.tv_sec) * 1000000000LL + cpu1.tv_nsec - cpu0.tv_nsec;
  out = fopen("/job/out/free-scan.tsv", "a+");
  if (!out) return 1;
  if (!fseek(out, 0, SEEK_END) && !ftell(out))
    fprintf(out, "idx\tmemfree_before_kib\tmemfree_after_kib\twall_ns\tcpu_ns\n");
  fprintf(out, "%d\t%lld\t%lld\t%lld\t%lld\n", idx, before[0], after[0], now_ns()-start, cpu_ns);
  return fclose(out) != 0;
}

static int save_proc(int idx, const char *name, const char *data, int size) {
  char path[96];
  snprintf(path, sizeof(path), "/job/out/%s-%d", name, idx);
  FILE *out = fopen(path, "wb");
  if (!out) return -1;
  int ok = fwrite(data, 1, size, out) == (size_t)size;
  return fclose(out) || !ok ? -1 : 0;
}

static int prepare_handoff(int idx, const char *shrink) {
  const char *zoneinfo = "/proc/zoneinfo";
  char descriptor[1024], node[4096];
  unsigned long rodata = 0;
  int check = access("/job/handoff-check", F_OK) == 0;
  if (check && slurp(zoneinfo) <= 0) return 1; /* fault in the observer buffer first */
  if (sysfs_op("/sys/kernel/mm/pv_handoff/prepare", shrink, descriptor, sizeof(descriptor)) < 0) {
    perror("pv_handoff/prepare"); return 1;
  }
  if (check) {
    /* Same live task for both samples. Don't fork cat or allocate output
       disk blocks between the kernel snapshot and the independent counts. */
    if (slurp("/proc/sys/vm/stat_refresh") < 0) return 1;
    int n = slurp("/sys/devices/system/node/node0/meminfo");
    if (n <= 0 || (size_t)n >= sizeof(node)) return 1;
    memcpy(node, buf, n);
    int z = slurp(zoneinfo);
    if (z <= 0 || (size_t)z == sizeof(buf)-1 || save_proc(idx, "zoneinfo", buf, z)
        || save_proc(idx, "node0", node, n)) return 1;
    /* A read-only kernel page can be checked again while the VM runs. */
    if (slurp("/proc/iomem") <= 0) return 1;
    for (char *line = strtok(buf, "\n"); line; line = strtok(NULL, "\n")) {
      unsigned long lo, hi;
      if (strstr(line, ": Kernel rodata") && sscanf(line, "%lx-%lx", &lo, &hi) == 2) {
        unsigned long aligned = (lo + 4095) & ~4095UL;
        if (aligned + 4095 <= hi) rodata = aligned;
        break;
      }
    }
  }
  printf("SWE_HANDOFF %d %s", idx, descriptor);
  if (check) printf(" check_ro_gpa=%#lx", rodata);
  putchar('\n');
  return 0;
}

int main(int argc, char **argv) {
  if (getenv("TRX_KERNEL_LAYOUT")) mem_fields = NM;
  if (argc == 4 && !strcmp(argv[1], "prepare-handoff")) return prepare_handoff(atoi(argv[2]), argv[3]);
  if (argc == 3 && !strcmp(argv[1], "free-map")) return free_map(atoi(argv[2]));
  if (argc >= 2 && !strcmp(argv[1], "balloon-set")) return balloon_main(argc, argv, 1);
  if (argc >= 2 && !strcmp(argv[1], "balloon-stat")) return balloon_main(argc, argv, 0);
  if (argc == 3 && !strcmp(argv[1], "wait")) return wait_gap(argv[2]);
  if (argc == 2 && !strcmp(argv[1], "hz")) { printf("%ld\n", sysconf(_SC_CLK_TCK)); return 0; }
  if (argc >= 2 && !strcmp(argv[1], "demote-all")) return migrate_main(argc, argv, 0);
  if (argc >= 2 && !strcmp(argv[1], "promote-back")) return migrate_main(argc, argv, 1);
  if (argc == 5 && !strcmp(argv[1], "boundary")) { boundary(atoi(argv[2]), argv[3], argv[4]); return 0; }
  if (argc >= 5 && !strcmp(argv[1], "turn")) return turn_main(atoi(argv[2]), atoi(argv[3]), argv[4]);
  if (argc >= 4 && !strcmp(argv[1], "sample")) {
    int ms = atoi(argv[2]);
    FILE *out = fopen(argv[3], "a");
    if (!out) return 1;
    fprintf(out, "t_ns");
    for (int n = 0; n < 2; n++)
      for (int i = 0; i < mem_fields; i++) {
        char k[64];
        snprintf(k, sizeof(k), "%s", MEMF[i]);
        k[strlen(k) - 1] = 0;
        fprintf(out, "\tn%d_%s", n, k);
      }
    for (int i = 0; i < NV; i++) fprintf(out, "\t%s", VMSTAT[i]);
    for (int i = 0; i < NC; i++) fprintf(out, "\t%s", CPUF[i]);
    fprintf(out, "\n");
    for (;;) {
      sample_line(out);
      fflush(out);
      usleep(ms * 1000);
    }
  }
  if (argc >= 3 && !strcmp(argv[1], "snap")) {
    FILE *out = fopen(argv[2], "a");
    if (!out) return 1;
    sample_line(out);
    fclose(out);
    return 0;
  }
  if (argc < 5 || strcmp(argv[1], "run")) {
    fprintf(stderr, "usage: trx sample MS OUT | trx run IDX TIMEOUT CMD | trx snap OUT\n");
    return 2;
  }
  int idx = atoi(argv[2]);
  int timeout = atoi(argv[3]);
  int host_tier = getenv("TRX_HOST_TIER") != NULL;
  if (host_tier) {
    char reply[64], expected[64];
    FILE *tty = fopen("/dev/ttyS0", "r");
    printf("SWE_CMD_START %d\n", idx);
    fflush(stdout);
    snprintf(expected, sizeof(expected), "go %d start\n", idx);
    if (!tty || !fgets(reply, sizeof(reply), tty) || strcmp(reply, expected)) return 1;
    fclose(tty);
  }
  long long v0[NV], v1[NV], m0[2][NM], m1[2][NM], cpu0[NC], cpu1[NC];
  cpu_ticks(cpu0);
  vmstat(v0);
  nodemem(0, m0[0]);
  nodemem(1, m0[1]);
  long long b0 = busy_ticks();
  char outpath[64];
  snprintf(outpath, sizeof(outpath), "/job/out/%03d.out", idx);
  boundary(idx, "start", "/job/out/boundaries.tsv");
  if (!host_tier) {
    printf("SWE_CMD_START %d\n", idx);
    fflush(stdout);
  }
  long long t0 = now_ns();
  /* P-bg starts at the command boundary, rather than in the preceding LLM
     wait. The parent fences it before the next demotion/reset of the set. */
  const char *gap_text = getenv("TRX_GAP_S");
  long long previous_end = 0;
  FILE *previous = fopen("/job/out/last-end.txt", "r");
  if (previous) { if (fscanf(previous, "%lld", &previous_end) != 1) return 1; fclose(previous); }
  if (previous_end && gap_text) {
    long long planned = previous_end + (long long)(strtod(gap_text, NULL) * 1e9);
    FILE *schedule = fopen("/job/out/schedule.tsv", "a+");
    if (!schedule) return 1;
    if (fseek(schedule, 0, SEEK_END) == 0 && ftell(schedule) == 0)
      fprintf(schedule, "idx\tplanned_start_ns\tactual_start_ns\tlate_ns\n");
    fprintf(schedule, "%d\t%lld\t%lld\t%lld\n", idx, planned, t0, t0 > planned ? t0 - planned : 0);
    fclose(schedule);
  }
  pid_t bg = -1;
  int channel[2] = {-1, -1};
  char policy[16]; int from, to; long long max;
  FILE *config = fopen("/job/promote-back", "r");
  if (config) {
    int fields = fscanf(config, "%15s %d %d %lld", policy, &from, &to, &max);
    fclose(config);
    if (fields != 4) return 1;
    if (!strcmp(policy, "bg") && idx > 0) {
      if (pipe(channel)) return 1;
      bg = fork();
      if (bg < 0) return 1;
      if (!bg) {
        close(channel[0]);
        char si[32], sf[32], st[32], sm[32];
        snprintf(si, sizeof(si), "%d", idx); snprintf(sf, sizeof(sf), "%d", from);
        snprintf(st, sizeof(st), "%d", to); snprintf(sm, sizeof(sm), "%lld", max);
        char *args[] = {argv[0], "promote-back", si, sf, st, sm, "/job/out/promote-back.tsv"};
        int result = migrate_main(7, args, 1);
        long long times[2] = {op_start, op_end};
        if (write(channel[1], times, sizeof(times)) != sizeof(times)) result = 1;
        close(channel[1]);
        exit(result);
      }
      close(channel[1]);
    }
  }
  pid_t pid = fork();
  if (pid < 0) return 1;
  if (pid == 0) {
    setsid();
    int fd = open(outpath, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    int in = open("/dev/null", O_RDONLY);
    dup2(in, 0);
    dup2(fd, 1);
    dup2(fd, 2);
    execl("/job/run", "/job/run", argv[4], (char *)NULL);
    _exit(127);
  }
  signal(SIGALRM, on_alarm);
  alarm(timeout);
  int status = 0;
  struct rusage ru;
  memset(&ru, 0, sizeof(ru));
  for (;;) {
    pid_t r = wait4(pid, &status, 0, &ru);
    if (r == pid) break;
    if (r < 0 && errno == EINTR && timed_out) {
      kill(-pid, SIGKILL);
      kill(pid, SIGKILL);
    } else if (r < 0 && errno != EINTR) {
      break;
    }
  }
  long long t1 = now_ns();
  alarm(0);
  FILE *last_end = fopen("/job/out/last-end.txt", "w");
  if (!last_end) return 1;
  fprintf(last_end, "%lld\n", t1); fclose(last_end);
  int rc = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
  if (timed_out) {
    kill(-pid, SIGKILL); /* like `timeout -s KILL`, but the whole session: no leftover compile in the next step */
    rc = 137;
  }
  cpu_ticks(cpu1);
  boundary(idx, "end", "/job/out/boundaries.tsv");
  long long b1 = busy_ticks();
  vmstat(v1);
  nodemem(0, m1[0]);
  nodemem(1, m1[1]);
  printf("SWE_CMD_END %d %d\n", idx, rc);
  fflush(stdout);
  FILE *out = fopen("/job/out/cmds.tsv", "a");
  if (!out) return 1;
  if (fseek(out, 0, SEEK_END) == 0 && ftell(out) == 0) {
    fprintf(out, "idx\trc\tt0_ns\tt1_ns\twall_ns\tuser_us\tsys_us\tbusy_ticks"
                 "\tn0_file_kib_0\tn0_anon_kib_0\tn0_file_kib_1\tn0_anon_kib_1"
                 "\tn1_file_kib_0\tn1_anon_kib_0\tn1_file_kib_1\tn1_anon_kib_1\tn0_free_kib_0\tn0_free_kib_1");
    for (int i = 0; i < NV; i++) fprintf(out, "\t%s", VMSTAT[i]);
    for (int i = 0; i < NC; i++) fprintf(out, "\t%s", CPUF[i]);
    fprintf(out, "\tn0_used_kib_0\tn0_used_kib_1\tn1_used_kib_0\tn1_used_kib_1\n");
  }
  fprintf(out, "%d\t%d\t%lld\t%lld\t%lld\t%ld\t%ld\t%lld", idx, rc, t0, t1, t1 - t0,
          ru.ru_utime.tv_sec * 1000000L + ru.ru_utime.tv_usec, ru.ru_stime.tv_sec * 1000000L + ru.ru_stime.tv_usec,
          b1 - b0);
  for (int n = 0; n < 2; n++)
    fprintf(out, "\t%lld\t%lld\t%lld\t%lld", m0[n][1], m0[n][2], m1[n][1], m1[n][2]);
  fprintf(out, "\t%lld\t%lld", m0[0][0], m1[0][0]);
  for (int i = 0; i < NV; i++) fprintf(out, "\t%lld", v1[i] - v0[i]);
  for (int i = 0; i < NC; i++) fprintf(out, "\t%lld", cpu1[i] - cpu0[i]);
  fprintf(out, "\t%lld\t%lld\t%lld\t%lld", m0[0][7], m1[0][7], m0[1][7], m1[1][7]);
  fprintf(out, "\n");
  fclose(out);
  if (bg > 0) {
    int bg_status; long long times[2];
    ssize_t got;
    do { got = read(channel[0], times, sizeof(times)); } while (got < 0 && errno == EINTR);
    close(channel[0]);
    while (waitpid(bg, &bg_status, 0) < 0) if (errno != EINTR) return 1;
    if (got != sizeof(times) || !WIFEXITED(bg_status) || WEXITSTATUS(bg_status)) return 1;
    out = fopen("/job/out/bg-overlap.tsv", "a+");
    if (!out) return 1;
    if (fseek(out, 0, SEEK_END) == 0 && ftell(out) == 0) fprintf(out, "idx\tcmd_start_ns\tcmd_end_ns\tpromote_start_ns\tpromote_end_ns\toverlap_ns\ttail_ns\n");
    long long a = times[0] > t0 ? times[0] : t0, b = times[1] < t1 ? times[1] : t1;
    fprintf(out, "%d\t%lld\t%lld\t%lld\t%lld\t%lld\t%lld\n", idx, t0, t1, times[0], times[1],
            b > a ? b - a : 0, times[1] > t1 ? times[1] - t1 : 0);
    fclose(out);
  }
  return 0;
}

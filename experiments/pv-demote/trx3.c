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
#include <signal.h>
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
static const char *MEMF[] = {"MemFree:", "FilePages:", "AnonPages:", "Shmem:", "SUnreclaim:", "PageTables:", NULL};
#define NM ((int)(sizeof(MEMF) / sizeof(MEMF[0])) - 1)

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
      for (int i = 0; MEMF[i]; i++)
        if (!strcmp(key, MEMF[i])) { m[i] = val; break; }
    line = nl ? nl + 1 : NULL;
  }
}

static long long busy_ticks(void) {
  if (slurp("/proc/stat") < 0) return -1;
  long long f[10] = {0};
  sscanf(buf, "cpu %lld %lld %lld %lld %lld %lld %lld %lld", &f[0], &f[1], &f[2], &f[3], &f[4], &f[5], &f[6], &f[7]);
  return f[0] + f[1] + f[2] + f[5] + f[6] + f[7]; /* user nice system irq softirq steal */
}

static void sample_line(FILE *out) {
  long long m[2][NM], v[NV];
  long long t = now_ns();
  nodemem(0, m[0]);
  nodemem(1, m[1]);
  vmstat(v);
  fprintf(out, "%lld", t);
  for (int n = 0; n < 2; n++)
    for (int i = 0; i < NM; i++) fprintf(out, "\t%lld", m[n][i]);
  for (int i = 0; i < NV; i++) fprintf(out, "\t%lld", v[i]);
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

/* TSV: idx from to drop_clean, 11 kernel fields (39-PLAN.md), guest wall ns.
   Prints seconds so tier-init can subtract demotion from the next LLM wait. */
static int demote_all_main(int argc, char **argv) {
  if (argc != 7) {
    fprintf(stderr, "usage: trx demote-all IDX FROM TO DROP_CLEAN OUT\n");
    return 2;
  }
  int values[4];
  for (int i = 0; i < 4; i++) {
    char *end;
    errno = 0;
    long value = strtol(argv[i + 2], &end, 10);
    if (errno || !*argv[i + 2] || *end || value < -1 || value > 2147483647L) return 2;
    values[i] = value;
  }
  if (values[1] < 0 || values[2] < 0 || values[3] < 0 || values[3] > 1) return 2;
  FILE *out = fopen(argv[6], "a");
  if (!out) { perror(argv[6]); return 1; }
  char cmd[96], result[512];
  snprintf(cmd, sizeof(cmd), "%d %d %d", values[1], values[2], values[3]);
  long long start = now_ns();
  if (sysfs_op("/sys/kernel/mm/page_idle/demote_all", cmd, result, sizeof(result)) < 0) {
    perror("demote_all"); fclose(out); return 1;
  }
  long long elapsed = now_ns() - start;
  int rc = fprintf(out, "%d\t%d\t%d\t%d\t%s\t%lld\n",
                   values[0], values[1], values[2], values[3], result, elapsed) < 0;
  if (fclose(out)) rc = 1;
  printf("%.3f\n", elapsed / 1e9);
  return rc;
}

int main(int argc, char **argv) {
  if (argc >= 2 && !strcmp(argv[1], "demote-all")) return demote_all_main(argc, argv);
  if (argc >= 5 && !strcmp(argv[1], "turn")) return turn_main(atoi(argv[2]), atoi(argv[3]), argv[4]);
  if (argc >= 4 && !strcmp(argv[1], "sample")) {
    int ms = atoi(argv[2]);
    FILE *out = fopen(argv[3], "a");
    if (!out) return 1;
    fprintf(out, "t_ns");
    for (int n = 0; n < 2; n++)
      for (int i = 0; i < NM; i++) {
        char k[64];
        snprintf(k, sizeof(k), "%s", MEMF[i]);
        k[strlen(k) - 1] = 0;
        fprintf(out, "\tn%d_%s", n, k);
      }
    for (int i = 0; i < NV; i++) fprintf(out, "\t%s", VMSTAT[i]);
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
  long long v0[NV], v1[NV], m0[2][NM], m1[2][NM];
  vmstat(v0);
  nodemem(0, m0[0]);
  nodemem(1, m0[1]);
  long long b0 = busy_ticks();
  char outpath[64];
  snprintf(outpath, sizeof(outpath), "/job/out/%03d.out", idx);
  printf("SWE_CMD_START %d\n", idx);
  fflush(stdout);
  long long t0 = now_ns();
  pid_t pid = fork();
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
  int rc = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
  if (timed_out) {
    kill(-pid, SIGKILL); /* like `timeout -s KILL`, but the whole session: no leftover compile in the next step */
    rc = 137;
  }
  long long b1 = busy_ticks();
  vmstat(v1);
  nodemem(0, m1[0]);
  nodemem(1, m1[1]);
  printf("SWE_CMD_END %d %d\n", idx, rc);
  fflush(stdout);
  FILE *out = fopen("/job/out/cmds.tsv", "a");
  if (!out) return 1;
  fprintf(out, "%d\t%d\t%lld\t%lld\t%lld\t%ld\t%ld\t%lld", idx, rc, t0, t1, t1 - t0,
          ru.ru_utime.tv_sec * 1000000L + ru.ru_utime.tv_usec, ru.ru_stime.tv_sec * 1000000L + ru.ru_stime.tv_usec,
          b1 - b0);
  for (int n = 0; n < 2; n++)
    fprintf(out, "\t%lld\t%lld\t%lld\t%lld", m0[n][1], m0[n][2], m1[n][1], m1[n][2]);
  fprintf(out, "\t%lld\t%lld", m0[0][0], m1[0][0]);
  for (int i = 0; i < NV; i++) fprintf(out, "\t%lld", v1[i] - v0[i]);
  fprintf(out, "\n");
  fclose(out);
  return 0;
}

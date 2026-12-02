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
   (trx2: the run row also has node-0 MemFree before and after, KiB, after the node file/anon fields.)
   trx pty DIR               (trx3, Terminal-Bench replay) run DIR/shell (an interactive bash) on a pseudo-terminal
                             and type the recorded keystrokes DIR/NNN.keys (NNN < DIR/count) into it, like the agent's
                             tmux session. Before chunk NNN it waits DIR/NNN.gap s; after typing it waits until the
                             shell is back at its prompt (the shell's PROMPT_COMMAND writes "$?" to fd 9; settled =
                             foreground process group is the shell and its input queue is empty for 300 ms, after at
                             least one prompt when the chunk ends a line) or DIR/NNN.allow s pass, whichever is first.
                             One row per chunk in /job/out/cmds.tsv, as `run` (rc = last prompt's $?, -1 if none) with
                             three more fields at the end: prompts seen, settled (1) or cut by allow (0), and whether
                             the foreground group was the shell at the end. Screen output goes to /job/out/pty.log
                             (first 256 MiB). At the end every process of the shell's session is killed. */
#define _GNU_SOURCE
#include <errno.h>
#include <dirent.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <termios.h>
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
    "numa_hit", NULL};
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

static int turn_op(const char *cmd, char *res, size_t len) {
  int fd = open("/sys/kernel/mm/page_idle/turn", O_RDWR);
  if (fd < 0) return -1;
  if (write(fd, cmd, strlen(cmd)) < 0) { close(fd); return -1; }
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
  if (turn_op(cmd, r0, sizeof(r0)) < 0) snprintf(r0, sizeof(r0), "error\t%d", errno);
  long long t1 = now_ns();
  if (turn_op("1 -1 1", r1, sizeof(r1)) < 0) snprintf(r1, sizeof(r1), "error\t%d", errno);
  long long t2 = now_ns();
  FILE *out = fopen(path, "a");
  if (out) {
    fprintf(out, "%d\t%d\t%s\t%s\t%lld\t%lld\n", idx, k, r0, r1, t1 - t0, t2 - t0);
    fclose(out);
  }
  printf("%.3f\n", (t2 - t0) / 1e9);
  return 0;
}

/* ---- trx3: pty replay of Terminal-Bench keystrokes ---- */
static int log_fd = -1;
static long long log_bytes;
static void drain(int mfd) {
  char tmp[65536];
  for (;;) {
    ssize_t r = read(mfd, tmp, sizeof(tmp));
    if (r <= 0) return;
    if (log_fd >= 0 && log_bytes < (256LL << 20)) {
      ssize_t w = write(log_fd, tmp, r);
      if (w > 0) log_bytes += w;
    }
  }
}

static int marker_fd = -1, last_rc = -1, prompts;
static char mbuf[4096];
static int mlen;
static void read_markers(void) {
  for (;;) {
    ssize_t r = read(marker_fd, mbuf + mlen, sizeof(mbuf) - 1 - mlen);
    if (r <= 0) break;
    mlen += r;
  }
  mbuf[mlen] = 0;
  char *p = mbuf, *nl;
  while ((nl = strchr(p, '\n'))) {
    *nl = 0;
    last_rc = atoi(p);
    prompts++;
    p = nl + 1;
  }
  mlen = strlen(p);
  memmove(mbuf, p, mlen);
}

static double read_double(const char *dir, int i, const char *ext, double dflt) {
  char path[256];
  snprintf(path, sizeof(path), "%s/%03d.%s", dir, i, ext);
  if (slurp(path) < 0) return dflt;
  return atof(buf);
}

static int settled_now(int mfd, int sfd, pid_t shell) {
  int n = 0;
  if (tcgetpgrp(mfd) != shell) return 0;
  if (ioctl(sfd, FIONREAD, &n) == 0 && n > 0) return 0;
  return 1;
}

/* wait up to ms, draining the pty and reading prompt markers */
static void pump(int mfd, int ms) {
  struct pollfd p[2] = {{mfd, POLLIN, 0}, {marker_fd, POLLIN, 0}};
  poll(p, 2, ms);
  drain(mfd);
  read_markers();
}

static void kill_session(pid_t sid) {
  for (int round = 0; round < 2; round++) {
    DIR *d = opendir("/proc");
    struct dirent *e;
    while (d && (e = readdir(d))) {
      pid_t pid = atoi(e->d_name);
      if (pid <= 1) continue;
      if (getsid(pid) == sid) kill(pid, round ? SIGKILL : SIGHUP);
    }
    if (d) closedir(d);
    usleep(500000);
  }
}

static int pty_main(const char *dir) {
  char path[256];
  snprintf(path, sizeof(path), "%s/count", dir);
  if (slurp(path) < 0) return 2;
  int count = atoi(buf);
  snprintf(path, sizeof(path), "%s/step-control", dir);
  int control = access(path, F_OK) == 0;
  FILE *console = control ? fopen(getenv("TRX_CONTROL"), "r") : NULL;
  if (control && !console) return 2;
  int mfd = posix_openpt(O_RDWR | O_NOCTTY);
  if (mfd < 0 || grantpt(mfd) || unlockpt(mfd)) return 3;
  char sname[128];
  snprintf(sname, sizeof(sname), "%s", ptsname(mfd));
  struct winsize ws = {50, 200, 0, 0};
  ioctl(mfd, TIOCSWINSZ, &ws);
  int mk[2];
  if (pipe(mk)) return 4;
  const char *od = getenv("TRX_OUT") ? getenv("TRX_OUT") : "/job/out";
  char opath[256];
  snprintf(opath, sizeof(opath), "%s/pty.log", od);
  log_fd = open(opath, O_WRONLY | O_CREAT | O_TRUNC, 0644);
  pid_t shell = fork();
  if (shell == 0) {
    setsid();
    int sfd = open(sname, O_RDWR);
    ioctl(sfd, TIOCSCTTY, 0);
    dup2(sfd, 0);
    dup2(sfd, 1);
    dup2(sfd, 2);
    dup2(mk[1], 9);
    for (int fd = 3; fd < 1024; fd++) if (fd != 9) close(fd);
    snprintf(path, sizeof(path), "%s/shell", dir);
    execl(path, path, (char *)NULL);
    _exit(127);
  }
  close(mk[1]);
  marker_fd = mk[0];
  fcntl(mfd, F_SETFL, O_NONBLOCK);
  fcntl(marker_fd, F_SETFL, O_NONBLOCK);
  int sfd = open(sname, O_RDWR | O_NOCTTY);
  long long ready = now_ns();
  while (prompts == 0 && now_ns() - ready < 30000000000LL) pump(mfd, 50);
  printf("SWE_PTY_READY %d\n", prompts);
  fflush(stdout);
  snprintf(opath, sizeof(opath), "%s/cmds.tsv", od);
  FILE *out = fopen(opath, "a");
  for (int i = 0; i < count; i++) {
    double gap = read_double(dir, i, "gap", 0), allow = read_double(dir, i, "allow", 60);
    long long g0 = now_ns();
    while ((now_ns() - g0) / 1e9 < gap) pump(mfd, 50);
    snprintf(path, sizeof(path), "%s/%03d.keys", dir, i);
    int n = slurp(path);
    if (n < 0) n = 0;
    static char keys[1 << 16];
    memcpy(keys, buf, n);
    int line = 0;
    for (int k = 0; k < n; k++) if (keys[k] == '\n' || keys[k] == '\r') line = 1;
    long long v0[NV], v1[NV], m0[2][NM], m1[2][NM];
    vmstat(v0);
    nodemem(0, m0[0]);
    nodemem(1, m0[1]);
    long long b0 = busy_ticks();
    printf("SWE_CMD_START %d\n", i);
    fflush(stdout);
    if (control) {
      char reply[16];
      if (!fgets(reply, sizeof(reply), console) || strcmp(reply, "go\n")) return 5;
    }
    int p0 = prompts;
    last_rc = -1;
    long long t0 = now_ns();
    for (int off = 0; off < n;) {
      ssize_t w = write(mfd, keys + off, n - off > 1024 ? 1024 : n - off);
      if (w > 0) off += w;
      else pump(mfd, 10);
      if ((now_ns() - t0) / 1e9 > allow) break;
    }
    long long since = 0;
    int settled = 0;
    for (;;) {
      pump(mfd, 50);
      long long t = now_ns();
      if (settled_now(mfd, sfd, shell) && (prompts > p0 || !line)) {
        if (!since) since = t;
        if (t - since >= 300000000LL) { settled = 1; break; }
      } else {
        since = 0;
      }
      if ((t - t0) / 1e9 >= allow) break;
    }
    long long t1 = now_ns();
    long long b1 = busy_ticks();
    vmstat(v1);
    nodemem(0, m1[0]);
    nodemem(1, m1[1]);
    int fg_shell = tcgetpgrp(mfd) == shell;
    printf("SWE_CMD_END %d %d %d\n", i, last_rc, settled);
    fflush(stdout);
    if (out) {
      fprintf(out, "%d\t%d\t%lld\t%lld\t%lld\t0\t0\t%lld", i, prompts > p0 ? last_rc : -1, t0, t1, t1 - t0, b1 - b0);
      for (int nd = 0; nd < 2; nd++)
        fprintf(out, "\t%lld\t%lld\t%lld\t%lld", m0[nd][1], m0[nd][2], m1[nd][1], m1[nd][2]);
      fprintf(out, "\t%lld\t%lld", m0[0][0], m1[0][0]);
      for (int k = 0; k < NV; k++) fprintf(out, "\t%lld", v1[k] - v0[k]);
      fprintf(out, "\t%d\t%d\t%d\n", prompts - p0, settled, fg_shell);
      fflush(out);
    }
    if (control && read_double(dir, i, "last", 0)) {
      // tb2_recorded.py adds round(allow - wall) seconds only after the last call of a step.
      double idle = allow - (t1 - t0) / 1e9;
      long seconds = (long)idle;
      double fraction = idle - seconds;
      if (fraction > 0.5 || (fraction == 0.5 && seconds % 2)) ++seconds;
      long long until = now_ns() + seconds * 1000000000LL;
      while (now_ns() < until) pump(mfd, 50);
    }
  }
  if (out) fclose(out);
  kill_session(shell);
  drain(mfd);
  if (log_fd >= 0) close(log_fd);
  return 0;
}

int main(int argc, char **argv) {
  if (argc >= 3 && !strcmp(argv[1], "pty")) return pty_main(argv[2]);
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

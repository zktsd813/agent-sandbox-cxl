// Host-only PVCP multiplexor. The guest ABI and copy/DSA primitives are shared with pvcopyd.
#include "pvcopy-core.h"
#include <boost/json/src.hpp>
#include <algorithm>
#include <array>
#include <cerrno>
#include <csignal>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <endian.h>
#include <fcntl.h>
#include <getopt.h>
#include <immintrin.h>
#include <limits>
#include <linux/vm_sockets.h>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <stdexcept>
#include <string>
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/signalfd.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/timerfd.h>
#include <thread>
#include <time.h>
#include <unistd.h>
#include <utility>
#include <vector>

namespace json = boost::json;
using Object = json::object;
using u64 = uint64_t;
using std::string;
constexpr size_t line_limit = 65536;
constexpr int socket_flags = SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK;
static bool use_dsa, reuse_populated, priority, budget_backed;
static unsigned account_ms;
static size_t quantum = 1024 * 1024;
constexpr u64 pages_per_mib = (1ull << 20) / PVCP_PAGE;
constexpr u64 backed_refresh_ns = 100000000;
constexpr unsigned long e2pool_dram_pages = _IO('E',24); // 0x4518, also used by the harness
static u64 dram_budget, budget_low = 32*pages_per_mib, budget_chunk = 64*pages_per_mib,
           budget_headroom = 32*pages_per_mib;
// A denied DRAM grant is issued anyway when the VM's CXL node has less room than this
// (free plus balloon-held pages): with neither node able to grow, the guest stalls in
// reclaim. -1 means one budget chunk; 0 turns the exception off.
static long long budget_starve_arg = -1;
static u64 budget_starve;
static FILE *logfile = stdout;
static u64 clock_ns(clockid_t id = CLOCK_MONOTONIC) {
    timespec ts;
    if (clock_gettime(id, &ts)) throw std::runtime_error("clock_gettime");
    return ts.tv_sec * 1000000000ull + ts.tv_nsec;
}
static u64 cpu() { return clock_ns(CLOCK_THREAD_CPUTIME_ID); }
static void log_row(const Object &row) {
    std::fprintf(logfile, "%s\n", json::serialize(row).c_str());
}
struct Error : std::runtime_error {
    string code;
    Error(string c, string msg) : std::runtime_error(msg), code(std::move(c)) {}
};
static void check(bool ok, const char *msg, const char *code = "EINVAL") {
    if (!ok) throw Error(code, msg);
}
static void syscheck(bool ok, const char *msg) {
    if (!ok) throw Error(errno == EADDRINUSE ? "EEXIST" : "EIO", string(msg) + ": " + strerror(errno));
}
static u64 integer(const Object &o, const char *key) {
    const auto &v = o.at(key);
    if (v.is_uint64()) return v.as_uint64();
    check(v.is_int64() && v.as_int64() >= 0, key);
    return static_cast<u64>(v.as_int64());
}
static string field(const Object &o, const char *key) {
    const auto &s = o.at(key).as_string();
    check(!s.empty() && s.find('\0') == s.npos, key);
    return {s.data(), s.size()};
}
static bool temporary() { return errno == EAGAIN || errno == EINTR; }
static bool overlap(u64 a, u64 len, u64 b, u64 size) { return a < b + size && b < a + len; }
static u64 excess(u64 pages, u64 limit) { return pages - std::min(pages,limit); }

struct Region {
    unsigned node;
    bool dax;
    std::vector<bool> populated; // daemon writable PTEs, invalidated on every punch
};
struct Stats {
    u64 requests[4]{}, errors{}, bytes[4]{}, wall{}, cpu_ns{}, queue{}, wait{}, max_queue{};
    u64 populated{}, reused{}, punch_ns{}, populate_ns{}, populate_cpu{}, punch_cpu{}, mixed{}, urgent{}, pending{}, engine_fallback{};
    u64 copy_queue{}, copy_entries{}, copy_cpu{}, copy_wall{}, copy_wait{}, fallback{}, invalid{}, failures{};
    Object json_stats() const {
        return {{"requests",requests[0]+requests[1]+requests[2]+requests[3]}, {"copy_requests",requests[1]},
                {"discard_requests",requests[2]}, {"sync_requests",requests[3]}, {"errors",errors},
                {"copy_bytes",bytes[1]}, {"discard_bytes",bytes[2]}, {"wall_ns",wall}, {"cpu_ns",cpu_ns},
                {"queue_wait_ns",queue}, {"copy_queue_wait_ns",copy_queue}, {"max_queue_wait_ns",max_queue}, {"dsa_wait_ns",wait}, {"pending",pending},
                {"populate_bytes",populated}, {"reuse_bytes",reused}, {"populate_ns",populate_ns},
                {"punch_ns",punch_ns}, {"populate_cpu_ns",populate_cpu}, {"punch_cpu_ns",punch_cpu},
                {"mixed_rounds",mixed}, {"urgent_quanta",urgent}, {"fallback",engine_fallback}};
    }
    Object copy_total() const {
        return {{"kind","total"}, {"requests",requests[1]}, {"entries",copy_entries}, {"bytes",bytes[1]},
                {"cpu_ns",copy_cpu}, {"wall_ns",copy_wall}, {"wait_ns",copy_wait},
                {"fallback",fallback}, {"errors",failures}, {"rejected",invalid}};
    }
};
#include "e2-clone-copy.h"

struct Stream;
struct Guest {
    string id;
    string id_json;
    struct vm memory{};
    std::vector<Region> regions;
    int listener = -1, drain_client = -1, gate = -1;
    bool draining = false, snapshot_residency = false;
    u64 deadline = 0, drain_cpu = 0;
    std::deque<Stream *> queue;
    Stats stats;
    std::vector<u64> written;
    bool have_writes = false;
    bool budget_started = false;
    u64 budget_grant{}, budget_pending{}, budget_target{}, budget_deny_at{};
    u64 backed_pages{}, backed_at{};
    bool backed_dirty{};

    u64 target(unsigned node) const {
        return node == 0 && budget_started ? budget_target : node_target(&memory.nodes[node]);
    }

    void mark_write(u64 offset, size_t bytes) {
        if (written.empty()) return;
        size_t first = offset/PVCP_PAGE, end = first+bytes/PVCP_PAGE;
        while (first < end) {
            unsigned bit = first%64, count = std::min<size_t>(64-bit,end-first);
            written[first/64] |= (UINT64_MAX >> (64-count)) << bit;
            first += count;
        }
        have_writes = true;
    }
    bool accepting() {
        if (gate < 0) return true;
        uint64_t value;
        ssize_t n;
        do { n = read(gate, &value, sizeof(value)); } while (n < 0 && errno == EINTR);
        if (n != sizeof(value)) return false;
        close(gate);
        gate = -1;
        return true;
    }
    ~Guest() {
        if (gate >= 0) close(gate);
        for (unsigned i = 0; i < memory.nmap; ++i) {
            auto &m = memory.maps[i];
            munmap(m.ptr, m.len);
            close(m.fd);
        }
    }
};
using Guests = std::map<string,std::unique_ptr<Guest>>;

static u64 count_sparse_pages(const mapping &m) {
    // SCM_RIGHTS and dup share the guest's file position. Open a private one for seeks.
    char path[64];
    std::snprintf(path,sizeof(path),"/proc/self/fd/%d",m.fd);
    int fd = open(path,O_RDONLY|O_CLOEXEC);
    syscheck(fd >= 0,"open backing for sparse accounting");
    off_t end = m.offset+m.len;
    u64 bytes = 0;
    int error = 0;
    for (off_t offset = m.offset; offset < end;) {
        off_t data = lseek(fd,offset,SEEK_DATA);
        if (data < 0) {
            if (errno != ENXIO) error = errno;
            break;
        }
        if (data >= end) break;
        off_t hole = lseek(fd,data,SEEK_HOLE);
        if (hole <= data) { error = hole < 0 ? errno : EIO; break; }
        offset = std::min(hole,end);
        bytes += offset-data;
    }
    close(fd);
    if (error) { errno = error; syscheck(false,"seek backing extents"); }
    return bytes/PVCP_PAGE;
}

static u64 count_backed(const Guest &g) {
    enum { UNKNOWN, SPARSE, COUNTED };
    std::array<unsigned char,MAX_MAPS> method{};
    u64 pages = 0;
    for (unsigned i = 0; i < g.memory.nmap; ++i) {
        const auto &m = g.memory.maps[i];
        if (m.node != 0 || g.regions[i].dax) continue;
        auto &how = method[m.first_map];
        if (how == UNKNOWN) {
            int count = ioctl(m.fd,e2pool_dram_pages);
            if (count >= 0) { pages += count; how = COUNTED; }
            else {
                syscheck(errno == ENOTTY || errno == EOPNOTSUPP,"count e2pool DRAM pages");
                how = SPARSE;
            }
        }
        if (how == SPARSE) pages += count_sparse_pages(m);
    }
    return pages;
}

static void register_map(Guest &g, const Object &o, const std::vector<int> &fds, const Guests &live) {
    auto index = integer(o, "fd"), node = integer(o, "node");
    check(index < fds.size() && node < PVCP_MAX_NODES, "fd index or guest node");
    int fd = fds[index];
    mapping m{};
    m.gpa = integer(o,"gpa"); m.len = integer(o,"size"); m.offset = integer(o,"fd_offset");
    check(m.len && !((m.gpa | m.offset | m.len) % PVCP_PAGE) && m.gpa <= UINT64_MAX - m.len &&
          m.offset <= INT64_MAX && m.len <= INT64_MAX - m.offset, "unaligned or overflowing region");
    string backing = field(o, "backing");
    bool dax = backing == "devdax";
    struct stat st;
    check(fstat(fd, &st) == 0 && (fcntl(fd, F_GETFL) & O_ACCMODE) == O_RDWR, "need a read/write backend fd");
    check(dax ? S_ISCHR(st.st_mode) : backing == "memfd" && S_ISREG(st.st_mode) &&
          m.offset + m.len <= static_cast<u64>(st.st_size), "backing type or extent");
    m.dev = dax ? st.st_rdev : st.st_dev;
    m.inode = dax ? 0 : st.st_ino;
    m.first_map = g.memory.nmap;
    m.node = node;
    m.backing = mapping_backing(fd, dax);
    auto check_alias = [&](const Guest &other) {
        for (unsigned i = 0; i < other.memory.nmap; ++i) {
            const auto &b = other.memory.maps[i];
            check(&g != &other || !overlap(m.gpa,m.len,b.gpa,b.len), "overlapping GPAs");
            if (m.dev == b.dev && m.inode == b.inode) {
                check(!overlap(m.offset,m.len,b.offset,b.len), "backing bytes already registered", "EEXIST");
                if (&g == &other) m.first_map = b.first_map;
            }
        }
    };
    check_alias(g);
    for (const auto &other : live) check_alias(*other.second);
    Region region{static_cast<unsigned>(node), dax, {}};
    if (reuse_populated && !dax && node == 1) region.populated.resize(m.len / PVCP_PAGE);
    m.fd = fcntl(fd, F_DUPFD_CLOEXEC, 0);
    syscheck(m.fd >= 0, "dup backend");
    // Fixed DAX extents need daemon SVA translations; this has no shmem allocation/zero-fill.
    int flags = MAP_SHARED | (dax && use_dsa ? MAP_POPULATE : 0);
    m.ptr = mmap(nullptr, m.len, PROT_READ|PROT_WRITE, flags, m.fd, m.offset);
    if (m.ptr == MAP_FAILED) {
        int saved = errno; close(m.fd); errno = saved;
        syscheck(false, "mmap backend");
    }
    g.memory.maps[g.memory.nmap++] = m;
    g.regions.push_back(std::move(region));
    g.memory.nnodes = std::max(g.memory.nnodes, static_cast<unsigned>(node+1));
}

struct Stream {
    int fd;
    Guest &g;
    explicit Stream(int fd_, Guest &g_) : fd(fd_), g(g_) {}
    pvcp_req_hdr h{};
    std::vector<pvcp_entry> entries;
    size_t used{}, offset{}; // offset within the next COPY entry
    unsigned done{}, status{}, fallback{}, batches{}, max_inflight{};
    bool admitted{}, bad_header{}, dsa_used{}, discard_node0{};
    u64 start{}, ready_at{}, cpu_ns{}, wait{}, queue_wait{}, bytes{}, pop_bytes{}, reuse_bytes{}, pop_ns{}, punch_ns{};
    u64 src_pop_ns{}, pop_cpu{}, punch_cpu{}, pop_first{}, pop_last{};
    unsigned dst_calls{}, src_calls{}, punches{};
    unsigned punch_ranges_before{}, punch_ranges_after{};
    unsigned dsa_retries{};
    int os_error{};
    std::array<char, sizeof(pvcp_resp) + PVCP_MAX_NODES * sizeof(pvcp_sync_target)> reply{};
    size_t reply_len{}, sent{};
    void reset() {
        used = offset = done = status = fallback = batches = max_inflight = 0;
        admitted = bad_header = dsa_used = discard_node0 = false;
        cpu_ns = wait = queue_wait = bytes = pop_bytes = reuse_bytes = pop_ns = punch_ns = 0;
        src_pop_ns = pop_cpu = punch_cpu = pop_first = pop_last = 0;
        dst_calls = src_calls = punches = os_error = 0;
        punch_ranges_before = punch_ranges_after = 0;
        dsa_retries = 0;
        reply_len = sent = 0;
    }
};
struct Control {
    string input, output;
    size_t sent{};
    std::vector<int> fds;
    bool deferred{};
    ~Control() { for (int fd : fds) close(fd); }
};
struct Listener {
    string path;
    uint32_t port{};
    Guest *fc{}; // vsock listeners are shared by port
    unsigned users = 0;
};

class Server {
    int ep, signals, ctl, discard_event, timer = -1, budget_timer = -1, backed_timer = -1;
    bool stopping = false;
    Guests guests;
    u64 last_generation{};
    std::map<int,Listener> listeners;
    std::map<int,Control> controls;
    std::map<int,Stream> streams;
    std::deque<Guest *> runnable, discards;
    Stream *discard_active = nullptr;
    std::mutex discard_lock;
    std::condition_variable discard_wake;
    Stream *discard_job = nullptr;
    bool discard_stop = false;
    std::thread discard_thread;
    u64 retired_queue{}, retired_copy_queue{}, retired_wait{}, max_waiting{}, mixed_rounds{}, mixed_dsa_batches{};
    u64 granted_pages{}, pending_pages{}, budget_grants{}, budget_denies{}, budget_returns{}, budget_over_max{};
    u64 budget_starved{};
    u64 backed_pages{}, reported_free_pages{}, backed_over_max{};
    std::map<string, u64> disk_restores;
    u64 disk_restore_pages{};
    u64 charge_pages() const { return budget_backed ? backed_pages+reported_free_pages : granted_pages; }
    void watch(int fd, int op, unsigned events) {
        epoll_event ev{};
        ev.events = events; ev.data.fd = fd;
        syscheck(epoll_ctl(ep, op, fd, &ev) == 0, "epoll_ctl");
    }
    int periodic_timer(unsigned ms) {
        int fd = timerfd_create(CLOCK_MONOTONIC,TFD_CLOEXEC|TFD_NONBLOCK);
        timespec period{ms/1000, (ms%1000)*1000000L};
        itimerspec spec{period,period};
        syscheck(fd >= 0 && timerfd_settime(fd,0,&spec,nullptr)==0,"periodic timer");
        watch(fd,EPOLL_CTL_ADD,EPOLLIN);
        return fd;
    }
    int listen_at(const string &path, uint32_t port, Guest *fc) {
        bool uds = !path.empty();
        sockaddr_un un{}; sockaddr_vm vs{};
        if (uds) {
            un.sun_family = AF_UNIX;
            check(path.front() == '/' && path.size() < sizeof(un.sun_path), "invalid Unix socket path");
            strcpy(un.sun_path,path.c_str());
        } else {
            vs.svm_family = AF_VSOCK; vs.svm_cid = VMADDR_CID_ANY; vs.svm_port = port;
        }
        int fd = socket(uds ? AF_UNIX : AF_VSOCK, socket_flags, 0);
        syscheck(fd >= 0, "socket");
        bool bound = false;
        try {
            syscheck(uds ? bind(fd, reinterpret_cast<sockaddr *>(&un),sizeof(un)) == 0 :
                           bind(fd, reinterpret_cast<sockaddr *>(&vs),sizeof(vs)) == 0, "bind listener");
            bound = true;
            if (uds) syscheck(chmod(path.c_str(),0600) == 0, "chmod socket");
            syscheck(listen(fd,64) == 0, "listen");
            watch(fd, EPOLL_CTL_ADD, EPOLLIN);
            listeners.emplace(fd, Listener{path,port,fc,1});
        } catch (...) {
            close(fd);
            if (bound && uds) unlink(path.c_str());
            throw;
        }
        return fd;
    }
    void release_listener(int fd) {
        auto it = listeners.find(fd);
        if (it == listeners.end() || --it->second.users) return;
        close(fd);
        if (!it->second.path.empty()) unlink(it->second.path.c_str());
        listeners.erase(it);
    }
    void register_guest(const string &id, const Object &request, const Control &c) {
        check(!guests.count(id), "VM id already registered", "EEXIST");
        const auto &guest = request.at("guest").as_object();
        const auto &maps = request.at("regions").as_array();
        check(!maps.empty() && maps.size() <= MAX_MAPS, "need 1..128 regions");
        auto g = std::make_unique<Guest>();
        g->id = id;
        g->id_json = json::serialize(id);
        g->memory.id_json = g->id_json.c_str();
        for (const auto &m : maps) register_map(*g, m.as_object(), c.fds, guests);
        if (dram_budget && budget_backed && !discard_shares_backing(*g)) {
            g->backed_pages = count_backed(*g);
            g->backed_at = clock_ns();
        }
        if (auto sparse = request.if_contains("e2pool"); sparse && sparse->as_bool()) {
            bool parked = request.if_contains("parked") && request.at("parked").as_bool();
            check(c.fds.size() == (parked ? 2U : 1U), "sparse RAM and optional activation fd");
            if (parked) {
                check((fcntl(c.fds[1], F_GETFL) & O_NONBLOCK) != 0, "activation fd must be nonblocking");
                g->gate = fcntl(c.fds[1], F_DUPFD_CLOEXEC, 0);
                syscheck(g->gate >= 0, "dup activation fd");
            }
            struct stat st{};
            syscheck(fstat(c.fds[0], &st)==0, "stat sparse RAM");
            g->written.resize((st.st_size/PVCP_PAGE+63)/64);
        }
        auto &slow = g->memory.nodes[1];
        slow.mode = TARGET_HEADROOM;
        slow.rule_pages = 8192;
        if (auto policy = request.if_contains("policy")) {
            if (policy->as_object().contains("headroom_pages"))
                slow.rule_pages = integer(policy->as_object(),"headroom_pages");
        }
        auto port = integer(guest, "port");
        auto transport = field(guest,"transport");
        bool fc = transport == "firecracker";
        check((fc || transport == "vsock") && port && port < UINT32_MAX, "transport or port");
        auto cid = fc && !guest.contains("cid") ? 0 : integer(guest,"cid");
        check(cid < UINT32_MAX && (fc || cid >= 3), "guest CID");
        g->memory.cid = cid;
        if (fc) {
            g->listener = listen_at(field(guest,"uds_path")+"_"+std::to_string(port), port, g.get());
        } else {
            for (const auto &other : guests) {
                const auto &l = listeners.at(other.second->listener);
                check(l.fc || other.second->memory.cid != cid, "CID already registered", "EEXIST");
            }
            for (auto &[fd,l] : listeners) {
                if (l.path.empty() && l.port == port) {
                    g->listener = fd; l.users++; break;
                }
            }
            if (g->listener < 0) g->listener = listen_at("",port,nullptr);
        }
        g->memory.generation = ++last_generation;
        if (use_dsa) {
            for (unsigned i = 0; i < g->memory.nmap; ++i) {
                const auto &m = g->memory.maps[i];
                log_row({{"kind","dsa_map"},{"t_ns",clock_ns()},{"generation",last_generation},{"vm",id},{"cid",cid},{"map",i},
                         {"node",m.node},{"backing",m.backing},{"va",reinterpret_cast<uintptr_t>(m.ptr)},
                         {"gpa",m.gpa},{"len",m.len},{"offset",m.offset},{"dev",m.dev},{"inode",m.inode}});
            }
        }
        backed_pages += g->backed_pages;
        guests.emplace(id,std::move(g));
    }
    void accept_peer(int listen_fd) {
        sockaddr_storage address{};
        socklen_t size = sizeof(address);
        int fd = accept4(listen_fd,reinterpret_cast<sockaddr *>(&address),&size,SOCK_NONBLOCK|SOCK_CLOEXEC);
        if (fd < 0) return;
        if (stopping) { close(fd); return; }
        if (listen_fd == ctl) {
            controls.try_emplace(fd);
        } else {
            Guest *g = listeners.at(listen_fd).fc;
            if (address.ss_family == AF_VSOCK) {
                auto cid = reinterpret_cast<const sockaddr_vm *>(&address)->svm_cid;
                for (const auto &kv : guests)
                    if (kv.second->listener == listen_fd && kv.second->memory.cid == cid) g = kv.second.get();
            }
            if (!g || g->draining || stopping || !g->accepting()) { close(fd); return; }
            streams.try_emplace(fd,fd,*g);
        }
        watch(fd,EPOLL_CTL_ADD,EPOLLIN);
    }
    Object stats() const {
        Object by_vm;
        u64 queued = retired_queue, copy_queued = retired_copy_queue, wait = retired_wait, waiting_copy = 0;
        for (const auto &[id,g] : guests) {
            by_vm[id] = g->stats.json_stats();
            queued += g->stats.queue; copy_queued += g->stats.copy_queue; wait += g->stats.wait;
            waiting_copy += !g->queue.empty() && g->queue.front()->h.op == PVCP_COPY;
        }
        Object result{{"ok",true}, {"daemon_cpu_ns",clock_ns(CLOCK_PROCESS_CPUTIME_ID)},
                {"dsa_disables",fleet_dsa_disables()}, {"waiting_vms",runnable.size()+discards.size()},
                {"max_waiting_vms",max_waiting}, {"mixed_rounds",mixed_rounds}, {"mixed_dsa_batches",mixed_dsa_batches},
                {"copy_waiting_vms",waiting_copy},{"copy_queue_wait_ns",copy_queued},
                {"queue_wait_ns",queued}, {"dsa_wait_ns",wait}, {"vms",std::move(by_vm)}};
        if (dram_budget) {
            result["granted_pages"] = granted_pages;
            result["pending_pages"] = pending_pages;
        }
        return result;
    }
    void close_stream(int fd) { close(fd); streams.erase(fd); }
    void begin_drain(Guest &g, int control_fd) {
        g.draining = true; g.drain_client = control_fd;
        // Keep admitted requests and partially sent replies alive through the fence.
        for (auto it = streams.begin(); it != streams.end();) {
            auto &s = (it++)->second;
            if (&s.g == &g && !s.admitted && !s.reply_len) close_stream(s.fd);
        }
    }
    void reply_control(int fd, const Object &row) {
        auto &c = controls.at(fd);
        c.output = json::serialize(row) + "\n";
        watch(fd,c.deferred ? EPOLL_CTL_ADD : EPOLL_CTL_MOD,EPOLLOUT);
        c.deferred = false;
    }
    void drained() {
        for (auto it = guests.begin(); it != guests.end();) {
            auto current = it++;
            auto &g = *current->second;
            if (!g.draining || !g.queue.empty()) continue;
            if (std::any_of(streams.begin(),streams.end(),[&](const auto &p){ return &p.second.g == &g; })) continue;
            auto before = cpu();
            auto result = g.stats.json_stats();
            u64 generation = g.memory.generation;
            auto total = g.stats.copy_total();
            total["cid"] = g.memory.cid; total["vm"] = g.id; total["generation"] = generation; log_row(total);
            int fd = g.drain_client;
            retired_queue += g.stats.queue; retired_copy_queue += g.stats.copy_queue; retired_wait += g.stats.wait;
            release_listener(g.listener);
            // A partial DSA request can have modified its destinations even
            // when PVCP returns an error. Deliver the complete set before ACK.
            const char *drain_error = "host write log";
            int ledger_error = 0;
            if (g.have_writes && ioctl(g.memory.maps[0].fd, _IO('E',18), g.written.data()) < 0)
                ledger_error = errno;
            // The VMM's alias misses pages first faulted by a daemon copy.
            // Collect our PTEs after the last discard and before unmapping.
            string resident;
            if (g.snapshot_residency && !ledger_error) {
                constexpr char hex[] = "0123456789abcdef";
                size_t pages = 0;
                for (unsigned i = 0; i < g.memory.nmap; ++i) {
                    const auto &m = g.memory.maps[i];
                    pages = std::max(pages, (m.offset + m.len) / PVCP_PAGE);
                }
                std::vector<unsigned char> bits(pages);
                for (unsigned i = 0; i < g.memory.nmap; ++i) {
                    const auto &m = g.memory.maps[i];
                    if (mincore(m.ptr, m.len, bits.data() + m.offset / PVCP_PAGE)) {
                        drain_error = "snapshot residency";
                        ledger_error = errno;
                        break;
                    }
                }
                resident.resize((pages + 3) / 4);
                for (size_t i = 0; i < pages; i += 4) {
                    unsigned nibble = 0;
                    for (size_t j = 0; j < 4 && i + j < pages; ++j)
                        nibble |= (bits[i+j] & 1) << j;
                    resident[i/4] = hex[nibble];
                }
            }
            auto drain_cpu = g.drain_cpu;
            granted_pages -= g.budget_grant;
            pending_pages -= g.budget_pending;
            backed_pages -= g.backed_pages;
            if (dram_budget) reported_free_pages -= g.memory.nodes[0].free_pages;
            guests.erase(current); // unmap and close BEFORE making ack writable
            if (fd >= 0) {
                if (ledger_error) reply_control(fd, {{"ok",false},{"error",drain_error},{"errno",ledger_error}});
                else {
                    Object reply{{"ok",true},{"control_cpu_ns",drain_cpu+cpu()-before},
                                 {"generation",generation},{"stats",std::move(result)}};
                    if (!resident.empty()) reply["resident"] = std::move(resident);
                    reply_control(fd,reply);
                }
            }
        }
    }
    // FC offers at most 4 MiB per RPC so guest copies and other stopped
    // owners can use the shared WQ between slices. The two file windows
    // map packed lists of DRAM and DAX pages assembled by the mapper.
    Object copy_homes(int fd, const Object &o, const string &id) {
        auto start = cpu();
        const size_t bytes = integer(o,"bytes"), src = integer(o,"src"), dst = integer(o,"dst");
        check(bytes && bytes <= 2*CHUNK && !((bytes|src|dst)%PVCP_PAGE), "bad home copy window");
        void *from = mmap(nullptr,bytes,PROT_READ,MAP_SHARED,fd,src);
        syscheck(from != MAP_FAILED, "mmap home source");
        void *to = mmap(nullptr,bytes,PROT_READ|PROT_WRITE,MAP_SHARED,fd,dst);
        if (to == MAP_FAILED) { int e=errno; munmap(from,bytes); errno=e; syscheck(false,"mmap home destination"); }
        bool hw = false;
        auto quoted = json::serialize(id);
        vm memory{};
        memory.id_json = quoted.c_str();
        copy_owner owner{&memory,0,0,false,0};
        if (madvise(from,bytes,MADV_POPULATE_READ)<0 || madvise(to,bytes,MADV_POPULATE_WRITE)<0) {
            owner.error = errno;
        } else {
            // The DSA engine accepts up to 2 MiB per leaf.
            void *sources[2], *destinations[2];
            pvcp_entry entries[2]{};
            copy_owner *owners[2] = {&owner,&owner};
            unsigned n = 0;
            for (size_t i=0; i<bytes; i+=CHUNK, ++n) {
                sources[n] = static_cast<char *>(from)+i;
                destinations[n] = static_cast<char *>(to)+i;
                entries[n].len = std::min<size_t>(CHUNK, bytes-i);
            }
            u64 wait=0;
            batch_stats stats{};
            hw = fleet_copy(sources,destinations,entries,n,&wait,&stats,owners);
        }
        munmap(to,bytes);
        munmap(from,bytes);
        if (owner.error) { errno=owner.error; syscheck(false,"copy homes"); }
        return {{"ok",true},{"cpu_ns",cpu()-start},{"dsa",hw && !owner.fallback}};
    }
    void command(int fd, const Object &o) {
        auto &c = controls.at(fd);
        string op = field(o,"op");
        if (op == "clone_pages") {
            check(c.fds.size()==2 && !guests.count(field(o,"vm")), "clone requires a drained VM and image/RAM fds");
            reply_control(fd,clone_pages(c.fds[0],c.fds[1],o));
            return;
        }
        if (op == "copy_homes") {
            string id = field(o,"vm");
            check(!guests.count(id) && c.fds.size()==1, "home copy requires drained VM and one RAM fd");
            reply_control(fd,copy_homes(c.fds[0],o,id));
            return;
        }
        check(op == "register" || c.fds.empty(), "unexpected SCM_RIGHTS");
        if (op == "stats" && !o.contains("vm")) { reply_control(fd,stats()); return; }
        string id = field(o,"vm");
        Object reply{{"ok",true}};
        if (op == "disk_restore_dram") {
            auto before = cpu();
            u64 pages = integer(o,"pages");
            // Charge boots and restored pages before committing or replacing
            // a reservation. Sparse guests use the mapper's backed counter.
            for (auto &[name, g] : guests) g->backed_dirty = true;
            sample_budget(true);
            if (pages) {
                check(!disk_restores.count(id), "disk restore already booked");
                u64 room = excess(dram_budget, std::max(charge_pages(), backed_pages));
                pages = std::min(pages, excess(room, pending_pages + disk_restore_pages));
                if (pages) {
                    disk_restores[id] = pages;
                    disk_restore_pages += pages;
                }
            } else {
                auto it = disk_restores.find(id);
                check(it != disk_restores.end(), "disk restore missing booking");
                disk_restore_pages -= it->second;
                disk_restores.erase(it);
            }
            reply["pages"] = pages;
            reply["control_cpu_ns"] = cpu()-before;
        } else if (op == "register") {
            check(!stopping, "daemon stopping", "EBUSY");
            auto before = cpu();
            register_guest(id,o,c);
            reply["control_cpu_ns"]=cpu()-before;
            reply["generation"] = last_generation;
        } else {
            auto it = guests.find(id);
            check(it != guests.end(), "unknown VM", "ENOENT");
            Guest &g = *it->second;
            if (op == "stats") { reply["stats"] = g.stats.json_stats(); }
            else {
                check(!g.draining,"VM draining","EBUSY");
                if (op == "unregister") {
                    auto before = cpu();
                    g.snapshot_residency = o.contains("snapshot_residency");
                    watch(fd,EPOLL_CTL_DEL,0); c.deferred = true;
                    begin_drain(g,fd); g.drain_cpu = cpu()-before; return;
                } else if (op == "get") {
                    json::array nodes;
                    const char *modes[] = {"none","set","headroom"};
                    for (unsigned i = 0; i < g.memory.nnodes; ++i) {
                        const auto &n = g.memory.nodes[i];
                        nodes.emplace_back(Object{{"node",i},{"mode",modes[n.mode]},{"pages",n.rule_pages},
                            {"free",n.free_pages},{"held",n.held_pages},{"total",n.total_pages},{"target",g.target(i)}});
                    }
                    reply["nodes"] = std::move(nodes);
                } else if (op == "deadline") {
                    g.deadline = integer(o,"at_ns");
                } else if (op == "tcg-drop-ptes") {
                    // A stopped TCG VM needs a singly mapped m0 for unprivileged MOVE.
                    check(!use_dsa && !g.stats.pending, "requires an idle CPU-copy VM", "EBUSY");
                    for (unsigned i = 0; i < g.memory.nmap; ++i) {
                        if (g.regions[i].node != 0) continue;
                        check(!g.regions[i].dax, "requires a memfd");
                        const auto &m = g.memory.maps[i];
                        syscheck(madvise(m.ptr, m.len, MADV_DONTNEED) == 0, "drop CPU mapping PTEs");
                    }
                } else {
                    check(op=="set" || op=="headroom" || op=="clear","unknown op");
                    auto node = integer(o,"node");
                    check(node < PVCP_MAX_NODES,"node out of range");
                    auto &n = g.memory.nodes[node];
                    n.rule_pages = op == "clear" ? 0 : integer(o,"pages");
                    n.mode = op == "set" ? TARGET_SET : op == "clear" ? TARGET_NONE : TARGET_HEADROOM;
                }
            }
        }
        reply_control(fd,reply);
    }
    void control_event(int fd) {
        auto &c = controls.at(fd);
        if (c.deferred) return;
        if (!c.output.empty()) {
            auto n = send(fd,c.output.data()+c.sent,c.output.size()-c.sent,MSG_NOSIGNAL);
            if (n < 0 && temporary()) return;
            if (n > 0 && (c.sent += n) < c.output.size()) return;
        } else {
            char bytes[8192];
            alignas(cmsghdr) char rights[CMSG_SPACE(MAX_MAPS*sizeof(int))];
            iovec io{bytes,sizeof(bytes)};
            msghdr msg{};
            msg.msg_iov = &io; msg.msg_iovlen = 1;
            msg.msg_control = rights; msg.msg_controllen = sizeof(rights);
            ssize_t n = recvmsg(fd,&msg,MSG_CMSG_CLOEXEC);
            if (n < 0 && temporary()) return;
            if (n > 0) {
                try {
                    size_t prior_fds = c.fds.size();
                    for (auto *h=CMSG_FIRSTHDR(&msg); h; h=CMSG_NXTHDR(&msg,h)) {
                        if (h->cmsg_level != SOL_SOCKET || h->cmsg_type != SCM_RIGHTS) continue;
                        const auto *first = reinterpret_cast<const int *>(CMSG_DATA(h));
                        size_t count = (h->cmsg_len-CMSG_LEN(0))/sizeof(int);
                        c.fds.insert(c.fds.end(),first,first+count);
                    }
                    check(c.fds.size() == prior_fds || c.input.empty(), "attach fds to first sendmsg");
                    check(!(msg.msg_flags & MSG_CTRUNC) && c.fds.size()<=MAX_MAPS,"truncated or excessive fds");
                    c.input.append(bytes,n);
                    check(c.input.size() <= line_limit,"control line too long");
                    auto end = c.input.find('\n');
                    if (end == string::npos) return;
                    check(end+1 == c.input.size(),"one line per connection");
                    command(fd,json::parse(c.input).as_object());
                } catch (const Error &e) {
                    reply_control(fd,{{"ok",false},{"error",e.code},{"message",e.what()}});
                } catch (const std::exception &e) {
                    reply_control(fd,{{"ok",false},{"error","EINVAL"},{"message",e.what()}});
                }
                // mmap/dup owns all installed refs, including while a response is pending.
                for (int r : c.fds) close(r);
                c.fds.clear();
                return;
            }
        }
        // A control connection normally closes after its reply is sent. Report the
        // other endings so a client-side EPIPE or EOF can be matched to its cause.
        if (c.output.empty() || c.sent < c.output.size())
            std::fprintf(stderr,"pvcopyd-fleet: control fd %d closed %s (errno %d, %zu input bytes, %zu/%zu reply bytes)\n",
                         fd, c.output.empty() ? "before a reply" : "while replying", errno,
                         c.input.size(), c.sent, c.output.size());
        close(fd); controls.erase(fd);
    }
    void account() const {
        u64 ticks;
        if (read(timer,&ticks,sizeof(ticks)) != sizeof(ticks)) return;
        u64 t = clock_ns();
        for (const auto &[id,g] : guests) {
            std::set<std::pair<dev_t,ino_t>> seen;
            for (unsigned i=0; i<g->memory.nmap; ++i) {
                const auto &m = g->memory.maps[i];
                if (g->regions[i].dax || !seen.emplace(m.dev,m.inode).second) continue;
                struct stat st;
                if (fstat(m.fd,&st)==0)
                    log_row({{"kind","account"},{"t_ns",t},{"vm",id},{"cid",g->memory.cid},{"map",i},
                             {"backend",seen.size()-1},{"dev",m.dev},{"inode",m.inode},{"bytes",st.st_blocks*512}});
            }
        }
    }
    bool discard_shares_backing(const Guest &g) const {
        if (!discard_active) return false;
        const auto &active = discard_active->g;
        if (&g == &active) return true;
        // Disjoint memfd slices can still share the inode lock.
        for (unsigned i=0; i<g.memory.nmap; ++i) {
            const auto &m = g.memory.maps[i];
            if (m.node != 0 || g.regions[i].dax) continue;
            for (unsigned j=0; j<active.memory.nmap; ++j) {
                const auto &b = active.memory.maps[j];
                if (!active.regions[j].dax && m.dev == b.dev && m.inode == b.inode) return true;
            }
        }
        return false;
    }
    void refresh_backed(Guest &g, u64 now, bool on_sync = false) {
        u64 interval = budget_backed ? backed_refresh_ns : 1000000000ull;
        if (g.backed_at && now-g.backed_at < interval && !(on_sync && g.backed_dirty)) return;
        // Both counter paths take a per-file lock also used by fallocate.
        // Keep the last sample until the worker publishes the completion.
        if (discard_shares_backing(g)) return;
        u64 pages = count_backed(g);
        backed_pages = backed_pages-g.backed_pages+pages;
        g.backed_pages = pages;
        g.backed_at = now;
        g.backed_dirty = false;
    }
    void sample_budget(bool on_sync = false) {
        u64 now = clock_ns();
        for (const auto &[id,g] : guests) refresh_backed(*g,now,on_sync);
        budget_over_max = std::max(budget_over_max,excess(charge_pages(),dram_budget));
        backed_over_max = std::max(backed_over_max,excess(backed_pages,dram_budget));
    }
    void log_budget() {
        u64 ticks;
        if (read(budget_timer,&ticks,sizeof(ticks)) != sizeof(ticks)) return;
        sample_budget();
        Object by_vm;
        for (const auto &[id,g] : guests) by_vm[id] = g->budget_grant;
        log_row({{"kind","budget"},{"t_ns",clock_ns()},{"budget_pages",dram_budget},
                 {"granted_pages",granted_pages},{"pending_pages",pending_pages},{"backed_pages",backed_pages},
                 {"charge_pages",charge_pages()},{"overshoot_pages",excess(charge_pages(),dram_budget)},
                 {"backed_overshoot_pages",excess(backed_pages,dram_budget)},{"vms",std::move(by_vm)}});
    }
    void enqueue(Guest &g) {
        if (g.queue.empty()) return;
        const auto &head = *g.queue.front();
        auto &ready = head.h.op == PVCP_DISCARD && !head.status ? discards : runnable;
        ready.push_back(&g);
    }
    void stream_event(int fd) {
        auto &s = streams.at(fd);
        if (s.reply_len) {
            ssize_t n = send(fd,s.reply.data()+s.sent,s.reply_len-s.sent,MSG_NOSIGNAL);
            if (n < 0 && temporary()) return;
            if (n <= 0) { close_stream(fd); return; }
            if ((s.sent += n) < s.reply_len) return;
            if (s.g.draining || s.bad_header) { close_stream(fd); return; }
            s.reset();
            watch(fd,EPOLL_CTL_MOD,EPOLLIN);
            return;
        }
        if (s.admitted) return;
        bool header = s.used < sizeof(s.h);
        char *dest = header ? reinterpret_cast<char *>(&s.h) : reinterpret_cast<char *>(s.entries.data());
        size_t offset = header ? s.used : s.used - sizeof(s.h);
        size_t size = header ? sizeof(s.h) : s.entries.size()*sizeof(pvcp_entry);
        ssize_t n = recv(fd,dest+offset,size-offset,0);
        if (n < 0 && temporary()) return;
        if (n <= 0) { close_stream(fd); return; }
        s.used += n;
        if (offset+n != size) return;
        if (header) {
            auto h = s.h;
            if (le16toh(h.op) == PVCP_SYNC) h.flags &= ~htole64(PVCP_SYNC_F_RETURN);
            s.bad_header = !valid_header(&h);
            if (!s.bad_header) { s.entries.resize(s.h.n); return; }
        }
        s.start = clock_ns();
        u64 before = cpu(), bytes = 0;
        if (s.bad_header || (s.h.op == PVCP_COPY &&
            !validate_ranges(&s.g.memory,s.h.op,s.entries.data(),s.h.n,&bytes))) s.status = 1;
        s.cpu_ns = cpu()-before;
        s.ready_at = clock_ns(); s.admitted = true;
        s.g.stats.pending++;
        watch(fd,EPOLL_CTL_DEL,0);
        if (!s.bad_header && s.h.op == PVCP_SYNC) {
            // Publish reports in admission order. COPY and DISCARD share
            // the VM's memory FIFO because punches invalidate its mappings.
            service_sync(s);
            return;
        }
        s.g.queue.push_back(&s);
        if (s.g.queue.size() == 1) enqueue(s.g);
        max_waiting = std::max<u64>(max_waiting,runnable.size()+discards.size());
    }

    struct Copy { void *src, *dst; u64 len; };
    struct Slice {
        Stream &s;
        copy_owner owner;
        unsigned next;
        size_t offset;
        u64 bytes = 0, engine_bytes = 0;
        unsigned last_batch = UINT32_MAX, batches = 0;
        std::vector<Copy> copies;
        explicit Slice(Stream &stream) : s(stream), owner{&s.g.memory,s.h.seq,0,false,0}, next(s.done), offset(s.offset) {}
    };
    struct CacheRange { std::vector<bool> *bits; size_t page, count; };
    static void *address(const mapping &m, u64 gpa) {
        return static_cast<char *>(m.ptr)+(gpa-m.gpa);
    }
    static bool range_order(const interval &a, const interval &b) {
        return a.fd == b.fd ? a.start < b.start : a.fd < b.fd;
    }
    static range_result apply(range_action action, std::vector<interval> &ranges, u64 &cpu_ns) {
        u64 before = cpu();
        std::sort(ranges.begin(),ranges.end(),range_order);
        auto result = apply_sorted_ranges(action,ranges.data(),ranges.size());
        cpu_ns += cpu()-before;
        return result;
    }
    static void run_discard(Stream &s) {
        s.queue_wait = clock_ns()-s.ready_at;
        u64 before = cpu();
        discard_ranges(s);
        s.cpu_ns += cpu()-before;
    }
    static void discard_ranges(Stream &s) {
        auto &mem = s.g.memory;
        struct Range { interval file; const mapping *map; };
        std::vector<Range> requested;
        requested.reserve(s.entries.size());
        bool dax = false;
        u64 before = cpu();
        for (const auto &e : s.entries) {
            const auto *m = map_for(&mem,e.src_gpa,e.len);
            if (!m || e.dst_gpa || (e.src_gpa|e.len)%PVCP_PAGE) { s.status = 1; return; }
            u64 start = m->offset+(e.src_gpa-m->gpa);
            requested.push_back({{start,start+e.len,mem.maps[m->first_map].fd},m});
            dax |= s.g.regions[m-mem.maps].dax;
        }
        auto order = [](const Range &a, const Range &b) { return range_order(a.file,b.file); };
        if (!std::is_sorted(requested.begin(),requested.end(),order))
            std::sort(requested.begin(),requested.end(),order);
        for (size_t i=1; i<requested.size(); ++i) {
            const auto &prev = requested[i-1].file;
            const auto &next = requested[i].file;
            if (prev.fd == next.fd && prev.end > next.start) { s.status = 1; return; }
        }

        std::vector<interval> ranges;
        ranges.reserve(s.entries.size());
        for (const auto &[span,map] : requested) {
            const auto &m = *map;
            auto &r = s.g.regions[&m-mem.maps];
            if (r.dax) continue;
            s.discard_node0 |= m.node == 0;
            if (!r.populated.empty()) {
                size_t first = (span.start-m.offset)/PVCP_PAGE;
                size_t pages = (span.end-span.start)/PVCP_PAGE;
                std::fill_n(r.populated.begin()+first,pages,false);
            }
            // Merge contiguous offsets even across guest regions of one file.
            if (!ranges.empty() && ranges.back().fd == span.fd && ranges.back().end == span.start)
                ranges.back().end = span.end;
            else ranges.push_back(span);
            ++s.punch_ranges_before;
        }
        if (!ranges.empty()) {
            s.punch_ranges_after = ranges.size();
            auto res = apply_sorted_ranges(PUNCH,ranges.data(),ranges.size());
            s.punch_cpu = cpu()-before;
            s.punch_ns = res.ns;
            s.punches = res.calls;
            s.bytes = res.bytes;
            s.os_error = res.error;
            if (res.error) { s.status = 2; return; }
        }
        if (dax) {
            // Keep devdax zero-fill off the copy engine's dedicated DSA queue.
            for (const auto &[span,map] : requested) {
                if (!s.g.regions[map-mem.maps].dax) continue;
                u64 len = span.end-span.start;
                auto *dst = reinterpret_cast<__m128i *>(static_cast<char *>(map->ptr)+(span.start-map->offset));
                for (size_t i=0; i<len/sizeof(*dst); ++i) _mm_stream_si128(dst+i,_mm_setzero_si128());
                s.bytes += len;
            }
            _mm_sfence();
        }
        s.done = s.h.n;
    }
    void discard_loop() {
        // Inherit the daemon's nice value unless a relative adjustment is requested.
        if (const char *step = std::getenv("PVCP_DISCARD_NICE"))
            [[maybe_unused]] int worker_nice = nice(atoi(step));
        std::unique_lock<std::mutex> lock(discard_lock);
        for (;;) {
            discard_wake.wait(lock,[&]{ return discard_stop || discard_job; });
            if (discard_stop && !discard_job) return;
            auto &s = *discard_job;
            lock.unlock();
            run_discard(s);
            lock.lock();
            discard_job = nullptr;
            syscheck(eventfd_write(discard_event,1) == 0,"signal discard completion");
        }
    }
    void dispatch_discard() {
        if (discard_active || discards.empty()) return;
        discard_active = discards.front()->queue.front();
        discards.pop_front();
        {
            std::lock_guard<std::mutex> lock(discard_lock);
            discard_job = discard_active;
        }
        discard_wake.notify_one();
    }
    void complete_discard() {
        eventfd_t ticks;
        if (eventfd_read(discard_event,&ticks) < 0) return;
        Stream *s;
        {
            // Publish the worker's writes before reading the reply fields.
            std::lock_guard<std::mutex> lock(discard_lock);
            s = std::exchange(discard_active,nullptr);
        }
        auto &g = s->g;
        if (dram_budget) {
            g.backed_dirty |= s->discard_node0;
            refresh_backed(g,clock_ns());
        }
        finish(*s);
        g.queue.pop_front();
        enqueue(g);
    }
    void sync_budget(Stream &s, pvcp_sync_target &target) {
        auto &g = s.g;
        const auto &n = g.memory.nodes[0];
        granted_pages -= g.budget_grant;
        g.budget_grant = excess(n.total_pages,n.held_pages);
        granted_pages += g.budget_grant;
        if (budget_backed) sample_budget(true);
        u64 charge = charge_pages();
        u64 overshoot = excess(charge,dram_budget);
        budget_over_max = std::max(budget_over_max,overshoot);

        // A new target replaces this VM's reservation. Other VMs retain theirs.
        u64 other_pending = pending_pages - g.budget_pending;
        bool start = !g.budget_started;
        const char *kind = nullptr;
        u64 t = 0;
        if (start || (le64toh(s.h.flags) & PVCP_SYNC_F_RETURN)) {
            g.budget_started = true;
            g.budget_target = n.held_pages + excess(n.free_pages,budget_headroom);
            ++budget_returns;
            kind = "budget_return";
        } else if (n.free_pages < budget_low) {
            u64 room = excess(dram_budget,charge);
            // Grants issued but not yet deflated are in neither backed nor reported free pages.
            u64 reserved = other_pending + disk_restore_pages;
            const auto &slow = g.memory.nodes[1];
            bool starved = budget_starve && (g.memory.nnodes < 2 || slow.free_pages+slow.held_pages < budget_starve);
            if (charge <= dram_budget && reserved <= room && budget_chunk <= room-reserved) {
                g.budget_target = excess(n.held_pages,budget_chunk);
                ++budget_grants;
                kind = "budget_grant";
            } else if (starved) {
                // Over budget, but the CXL node cannot take the allocation either.
                g.budget_target = excess(n.held_pages,budget_chunk);
                ++budget_starved;
                kind = "budget_starved_grant";
            } else {
                ++budget_denies;
                t = clock_ns();
                if (!g.budget_deny_at || t-g.budget_deny_at >= 100000000) {
                    g.budget_deny_at = t;
                    kind = "budget_deny";
                }
            }
        }
        g.budget_pending = excess(excess(n.total_pages,g.budget_target),g.budget_grant);
        pending_pages = other_pending + g.budget_pending;

        target.target_pages = htole64(g.budget_target);
        target.flags = htole64(1);
        if (kind) {
            Object row{{"kind",kind},{"t_ns",t ? t : clock_ns()},{"vm",g.id},{"generation",g.memory.generation},
                       {"seq",s.h.seq},{"free_pages",n.free_pages},{"held_pages",n.held_pages},
                       {"grant_pages",g.budget_grant},{"target_pages",g.budget_target},{"granted_pages",granted_pages}};
            if (start) { row["start"] = true; row["overshoot_pages"] = overshoot; }
            if (budget_backed) {
                row["charge_pages"] = charge;
                row["backed_pages"] = backed_pages;
                row["overshoot_pages"] = overshoot;
            }
            if (!strcmp(kind,"budget_starved_grant"))
                row["node1_room_pages"] = g.memory.nodes[1].free_pages+g.memory.nodes[1].held_pages;
            log_row(row);
        }
    }
    void service_sync(Stream &s) {
        u64 before = cpu();
        s.queue_wait = clock_ns()-s.ready_at;
        auto &mem = s.g.memory;
        u64 old_free = mem.nodes[0].free_pages;
        pvcp_sync_target targets[PVCP_MAX_NODES];
        sync_nodes(&mem,reinterpret_cast<const pvcp_sync_node *>(s.entries.data()),targets,s.h.n);
        if (dram_budget) {
            reported_free_pages = reported_free_pages-old_free+mem.nodes[0].free_pages;
            sync_budget(s,targets[0]);
        }
        memcpy(s.reply.data()+sizeof(pvcp_resp),targets,s.h.n*sizeof(*targets));
        s.done = s.h.n;
        s.cpu_ns += cpu()-before;
        finish(s);
    }
    void prepare(Slice &part, size_t limit) {
        auto &s = part.s;
        auto &mem = s.g.memory;
        if (s.status) return;
        std::vector<interval> dst_ranges, src_ranges;
        std::vector<CacheRange> mark;
        while (part.next < s.h.n && part.bytes < limit) {
            const auto &e = s.entries[part.next];
            u64 n = std::min<u64>({limit-part.bytes,e.len-part.offset,CHUNK});
            u64 gpa = e.dst_gpa + part.offset;
            auto &m = *map_for(&mem,gpa,n);
            auto &r = s.g.regions[&m-mem.maps];
            auto dst = reinterpret_cast<uintptr_t>(address(m,gpa));
            size_t first = (gpa-m.gpa)/PVCP_PAGE, pages = n/PVCP_PAGE;
            u64 src_gpa = e.src_gpa + part.offset;
            auto &src = *map_for(&mem,src_gpa,n);
            void *source = address(src,src_gpa);
            if (use_dsa && !s.g.regions[&src-mem.maps].dax) {
                auto a = reinterpret_cast<uintptr_t>(source);
                src_ranges.push_back({a,a+n,-1});
            }
            if (!r.dax) {
                if (r.populated.empty()) dst_ranges.push_back({dst,dst+n,-1});
                else {
                    for (size_t j = 0; j < pages;) {
                        if (r.populated[first+j]) { s.reuse_bytes += PVCP_PAGE; ++j; continue; }
                        size_t begin = j++;
                        while (j < pages && !r.populated[first+j]) ++j;
                        dst_ranges.push_back({dst+begin*PVCP_PAGE,dst+j*PVCP_PAGE,-1});
                        mark.push_back({&r.populated,first+begin,j-begin});
                    }
                }
            }
            s.g.mark_write(m.offset+gpa-m.gpa, n);
            part.copies.push_back({source,reinterpret_cast<void *>(dst),n});
            part.engine_bytes += n;
            part.bytes += n; part.offset += n;
            if (part.offset == e.len) { ++part.next; part.offset = 0; }
        }
        if (!dst_ranges.empty()) {
            auto res = apply(POPULATE_WRITE,dst_ranges,s.pop_cpu);
            if (!s.pop_first) s.pop_first = res.start;
            s.pop_last = res.start+res.ns; s.dst_calls += res.calls; s.os_error = res.error;
            s.pop_ns += res.ns; s.pop_bytes += res.bytes;
            if (res.error) { s.status = 2; return; }
            for (auto &r : mark) std::fill_n(r.bits->begin()+r.page,r.count,true);
        }
        if (!src_ranges.empty()) {
            auto res = apply(POPULATE_READ,src_ranges,s.pop_cpu);
            if (!s.pop_first) s.pop_first = res.start;
            s.pop_last = res.start+res.ns; s.src_calls += res.calls; s.os_error = res.error;
            s.src_pop_ns += res.ns;
            if (res.error) s.status = 2;
        }
    }
    void execute(std::vector<Slice> &parts) {
        // Stripe leaves, not whole slices: even a small hardware batch can span VMs.
        u64 bytes = 0;
        size_t count = 0, longest = 0, owners = 0;
        for (auto &part : parts) if (!part.s.status && !part.copies.empty()) {
            bytes += part.engine_bytes; count += part.copies.size(); ++owners;
            longest = std::max(longest,part.copies.size());
        }
        if (!count) return;
        u64 before = cpu(), wait = 0;
        std::vector<void *> src, dst;
        std::vector<pvcp_entry> entries;
        std::vector<copy_owner *> leaf_owners;
        if (use_dsa) leaf_owners.reserve(count);
        src.reserve(count); dst.reserve(count); entries.reserve(count);
        unsigned hw_limit = fleet_batch_size(), mixed_batches = 0;
        Slice *previous = nullptr;
        bool mixed = false;
        for (size_t i=0; i<longest; ++i) for (auto &part : parts) {
            if (part.s.status || i >= part.copies.size()) continue;
            if (hw_limit) {
                unsigned idx = entries.size() / hw_limit;
                if (entries.size() % hw_limit == 0) mixed = false;
                else if (!mixed && previous != &part) { ++mixed_batches; mixed = true; }
                if (part.last_batch != idx) { ++part.batches; part.last_batch = idx; }
                previous = &part;
            }
            const auto &copy = part.copies[i];
            if (use_dsa) leaf_owners.push_back(&part.owner);
            src.push_back(copy.src); dst.push_back(copy.dst); entries.push_back({0,0,copy.len});
        }
        batch_stats bs{};
        bool hw = fleet_copy(src.data(),dst.data(),entries.data(),count,&wait,&bs,leaf_owners.data());
        u64 cost = cpu()-before;
        if (owners > 1) ++mixed_rounds;
        if (hw && std::none_of(parts.begin(),parts.end(),[](const Slice &p) { return p.owner.fallback || p.owner.error; }))
            mixed_dsa_batches += mixed_batches;
        for (auto &part : parts) if (!part.s.status && part.engine_bytes) {
            auto &s = part.s;
            s.cpu_ns += static_cast<__uint128_t>(cost)*part.engine_bytes/bytes;
            s.wait += static_cast<__uint128_t>(wait)*part.engine_bytes/bytes;
            s.dsa_used |= hw; s.fallback |= part.owner.fallback || (use_dsa && !hw);
            s.dsa_retries += part.owner.retries;
            if (part.owner.error) { s.status = 2; s.os_error = part.owner.error; }
            s.batches += hw ? part.batches : 0;
            s.max_inflight = std::max(s.max_inflight,bs.max_inflight_batches);
            s.g.stats.mixed += owners > 1;
        }
    }
    void finish(Stream &s) {
        u64 end = clock_ns(), wall = end-s.start;
        unsigned op = s.bad_header ? 0 : s.h.op;
        pvcp_resp r{PVCP_MAGIC,PVCP_VERSION,static_cast<uint16_t>(s.status),s.h.seq,s.done,
                    static_cast<unsigned>(s.dsa_used && !s.fallback),s.fallback,wall,s.cpu_ns,s.bytes};
        memcpy(s.reply.data(),&r,sizeof(r));
        s.reply_len = sizeof(r) + (op == PVCP_SYNC ? s.done*sizeof(pvcp_sync_target) : 0);
        auto &stats = s.g.stats;
        --stats.pending; ++stats.requests[op]; stats.errors += s.status != 0;
        stats.bytes[op] += s.bytes; stats.wall += wall; stats.cpu_ns += s.cpu_ns;
        stats.wait += s.wait; stats.queue += s.queue_wait;
        stats.max_queue = std::max(stats.max_queue,s.queue_wait);
        stats.reused += s.reuse_bytes; stats.populated += s.pop_bytes;
        stats.punch_ns += s.punch_ns; stats.populate_ns += s.pop_ns+s.src_pop_ns;
        stats.punch_cpu += s.punch_cpu; stats.populate_cpu += s.pop_cpu; stats.engine_fallback += s.fallback;
        const char *kinds[] = {"invalid","request","discard","sync"};
        Object row{{"kind",kinds[op]},{"cid",s.g.memory.cid},{"vm",s.g.id},{"seq",s.h.seq},
                   {"status",s.status},{"entries",s.h.n},{"n_done",s.done},{"bytes",s.bytes},{"generation",s.g.memory.generation},
                   {"dsa_retries",s.dsa_retries},{"dsa_disables",fleet_dsa_disables()},
                   {"cpu_ns",s.cpu_ns},{"wall_ns",wall},{"t0_ns",s.start},{"t1_ns",end},
                   {"wait_ns",s.wait},{"queue_wait_ns",s.queue_wait},{"fallback",s.fallback},
                   {"engine",r.engine ? "dsa" : "cpu"},{"batches",s.batches},{"max_inflight_batches",s.max_inflight},
                   {"populate_ns",s.pop_ns},{"src_populate_ns",s.src_pop_ns},{"populate_cpu_ns",s.pop_cpu},
                   {"discard_ns",s.punch_ns},{"punch_cpu_ns",s.punch_cpu}};
        if (op == PVCP_DISCARD) {
            row["ranges"] = s.punches;
            row["ranges_before"] = s.punch_ranges_before;
            row["ranges_after"] = s.punch_ranges_after;
            row["errno"] = s.os_error;
        }
        if (op == PVCP_SYNC) {
            json::array nodes;
            for (unsigned i=0; i<s.done; ++i) {
                const auto &n = s.g.memory.nodes[i];
                nodes.emplace_back(Object{{"free",n.free_pages},{"held",n.held_pages},{"total",n.total_pages},
                                          {"target",s.g.target(i)},
                                          {"flags",unsigned((i == 0 && s.g.budget_started) || n.mode!=TARGET_NONE)}});
            }
            row["nodes"] = std::move(nodes);
        }
        log_row(row);
        if (op == PVCP_COPY) {
            stats.copy_entries += s.done; stats.copy_cpu += s.cpu_ns; stats.copy_wall += wall;
            stats.copy_queue += s.queue_wait; stats.copy_wait += s.wait; stats.fallback += s.fallback;
            stats.invalid += s.status==1; stats.failures += s.status==2;
            if (s.pop_first || s.reuse_bytes) log_row({{"kind","populate"},{"cid",s.g.memory.cid},{"vm",s.g.id},
                {"seq",s.h.seq},{"entries",s.h.n},{"bytes",s.pop_bytes},{"reuse_bytes",s.reuse_bytes},
                {"populate_ns",s.pop_ns},{"src_populate_ns",s.src_pop_ns},{"n_done",s.done},{"ranges",s.dst_calls},
                {"src_ranges",s.src_calls},{"errno",s.os_error},{"t0_ns",s.pop_first ? s.pop_first : end},
                {"t1_ns",s.pop_last ? s.pop_last : end}});
        }
        s.admitted = false;
        watch(s.fd,EPOLL_CTL_ADD,EPOLLOUT);
    }
    void service_round() {
        size_t budget = 4*quantum;
        if (priority && runnable.size() > 1) {
            // Only the first slot can skip the FIFO. At least one oldest VM still fits.
            u64 t = clock_ns();
            auto due = std::find_if(runnable.begin(),runnable.end(),[t](Guest *g) {
                return g->deadline && g->deadline <= t;
            });
            if (due != runnable.end()) std::rotate(runnable.begin(),due,std::next(due));
        }
        std::vector<Slice> parts;
        while (budget && !runnable.empty()) {
            auto *g = runnable.front(); runnable.pop_front();
            auto &s = *g->queue.front();
            u64 start = clock_ns(), before = cpu();
            s.queue_wait += start-s.ready_at;
            bool urgent = priority && g->deadline && g->deadline <= start;
            size_t limit = std::min(budget,quantum*(urgent ? 2 : 1));
            g->stats.urgent += urgent;
            auto &part = parts.emplace_back(s);
            prepare(part,limit);
            s.cpu_ns += cpu()-before;
            budget -= std::min<u64>(budget,part.bytes);
        }
        execute(parts);
        for (auto &part : parts) {
            auto &s = part.s;
            if (!s.status) {
                s.done = part.next; s.offset = part.offset; s.bytes += part.bytes;
            }
            if (s.status || s.done == s.h.n) {
                finish(s);
                s.g.queue.pop_front();
            } else s.ready_at = clock_ns();
            enqueue(s.g);
        }
    }
public:
    explicit Server(const string &control) {
        ep = epoll_create1(EPOLL_CLOEXEC);
        syscheck(ep >= 0,"epoll_create1");
        sigset_t mask;
        sigemptyset(&mask); sigaddset(&mask,SIGTERM); sigaddset(&mask,SIGINT);
        syscheck(sigprocmask(SIG_BLOCK,&mask,nullptr) == 0,"sigprocmask");
        signals = signalfd(-1,&mask,SFD_NONBLOCK|SFD_CLOEXEC);
        syscheck(signals >= 0,"signalfd");
        watch(signals,EPOLL_CTL_ADD,EPOLLIN);
        if (account_ms) timer = periodic_timer(account_ms);
        if (dram_budget) {
            budget_timer = periodic_timer(1000);
            if (budget_backed) backed_timer = periodic_timer(backed_refresh_ns/1000000);
        }
        discard_event = eventfd(0,EFD_NONBLOCK|EFD_CLOEXEC);
        syscheck(discard_event >= 0,"discard eventfd");
        watch(discard_event,EPOLL_CTL_ADD,EPOLLIN);
        ctl = listen_at(control,0,nullptr);
        discard_thread = std::thread(&Server::discard_loop,this);
    }
    ~Server() {
        {
            std::lock_guard<std::mutex> lock(discard_lock);
            discard_stop = true;
        }
        discard_wake.notify_one();
        discard_thread.join();
        close(discard_event);
        for (const auto &[fd,l] : listeners) { close(fd); if (!l.path.empty()) unlink(l.path.c_str()); }
        for (const auto &kv : controls) close(kv.first);
        for (const auto &kv : streams) close(kv.first);
        if (timer >= 0) close(timer);
        if (budget_timer >= 0) close(budget_timer);
        if (backed_timer >= 0) close(backed_timer);
        close(signals); close(ep);
    }
    Object run() {
        std::fprintf(stderr,"pvcopyd-fleet: ready\n");
        while (!stopping || !guests.empty() ||
               std::any_of(controls.begin(),controls.end(),[](const auto &c) { return !c.second.output.empty(); })) {
            epoll_event events[128];
            int n = epoll_wait(ep,events,128,runnable.empty() ? -1 : 0);
            if (n < 0 && errno == EINTR) continue;
            syscheck(n >= 0,"epoll_wait");
            for (int i=0; i<n; ++i) {
                int fd = events[i].data.fd;
                if (fd == signals) {
                    signalfd_siginfo si;
                    if (read(fd,&si,sizeof(si)) > 0) {
                        stopping = true;
                        for (auto &kv : guests) if (!kv.second->draining) begin_drain(*kv.second,-1);
                    }
                } else if (fd == discard_event) complete_discard();
                else if (fd == timer) account();
                else if (fd == budget_timer) log_budget();
                else if (fd == backed_timer) {
                    u64 ticks;
                    if (read(fd,&ticks,sizeof(ticks)) == sizeof(ticks)) sample_budget();
                } else if (listeners.count(fd)) accept_peer(fd);
                else if (controls.count(fd)) control_event(fd);
                else if (streams.count(fd)) stream_event(fd);
            }
            if (!runnable.empty()) service_round();
            dispatch_discard();
            drained();
        }
        auto total = stats();
        total["budget_grants"] = budget_grants;
        total["budget_denies"] = budget_denies;
        total["budget_returns"] = budget_returns;
        total["budget_starved_grants"] = budget_starved;
        total["budget_over_max_pages"] = budget_over_max;
        if (budget_backed) total["budget_backed_over_max_pages"] = backed_over_max;
        return total;
    }
};

static u64 mib_pages(const char *arg) {
    check(*arg >= '0' && *arg <= '9',"expected nonnegative budget MiB");
    size_t end;
    auto mib = std::stoull(arg,&end);
    check(!arg[end] && mib <= std::numeric_limits<u64>::max()/pages_per_mib,"invalid budget MiB");
    return mib*pages_per_mib;
}

int main(int argc,char **argv) {
    string control = "/run/pvcopyd.sock", engine = "cpu", wq = "/dev/dsa/wq0.0";
    const option opts[] = {{"control",1,nullptr,'c'},{"engine",1,nullptr,'e'},{"wq",1,nullptr,'w'},
        {"quantum-kib",1,nullptr,'q'},{"log",1,nullptr,'l'},{"reuse-populated",0,nullptr,'r'},
        {"account-ms",1,nullptr,'a'},{"priority",0,nullptr,'p'},
        {"dram-budget-mib",1,nullptr,'b'},{"budget-low-mib",1,nullptr,'L'},
        {"budget-chunk-mib",1,nullptr,'C'},{"budget-headroom-mib",1,nullptr,'H'},
        {"budget-starve-mib",1,nullptr,'S'},
        {"help",0,nullptr,'h'},{nullptr,0,nullptr,0}};
    try {
        if (const char *account = std::getenv("PVCP_BUDGET_ACCOUNT")) {
            budget_backed = !strcmp(account,"backed");
            check(budget_backed || !strcmp(account,"guest"),"PVCP_BUDGET_ACCOUNT must be guest or backed");
        }
        for (int c; (c=getopt_long(argc,argv,"",opts,nullptr)) != -1;) {
            switch (c) {
            case 'c': control=optarg; break;
            case 'e': engine=optarg; break;
            case 'w': wq=optarg; break;
            case 'l': logfile=fopen(optarg,"a"); syscheck(logfile,"open log"); break;
            case 'q': {
                size_t end;
                unsigned long kib = std::stoul(optarg,&end);
                check(!optarg[end] && kib>=4 && kib<=2048 && kib%4==0,"quantum-kib must be 4..2048 in 4 KiB units");
                quantum=kib*1024; break;
            }
            case 'a': {
                size_t end;
                unsigned long ms = std::stoul(optarg,&end);
                check(!optarg[end] && ms<=3600000,"invalid account-ms");
                account_ms=ms; break;
            }
            case 'r': reuse_populated=true; break;
            case 'p': priority=true; break;
            case 'b': dram_budget=mib_pages(optarg); break;
            case 'L': budget_low=mib_pages(optarg); break;
            case 'C': budget_chunk=mib_pages(optarg); break;
            case 'H': budget_headroom=mib_pages(optarg); break;
            case 'S': budget_starve_arg=static_cast<long long>(mib_pages(optarg)); break;
            case 'h': puts("pvcopyd-fleet [--control PATH] [--engine cpu|dsa] [--wq /dev/dsa/wq0.N] "
                           "[--log FILE] [--account-ms N] [--quantum-kib 1024] [--reuse-populated] [--priority] "
                           "[--dram-budget-mib 0] [--budget-low-mib 32] [--budget-chunk-mib 64] "
                           "[--budget-headroom-mib 32] [--budget-starve-mib CHUNK]\nBudget accounting: PVCP_BUDGET_ACCOUNT=guest|backed"); return 0;
            default: return 2;
            }
        }
        check(optind == argc && (engine=="cpu" || engine=="dsa"),"invalid arguments");
        budget_starve = budget_starve_arg < 0 ? budget_chunk : static_cast<u64>(budget_starve_arg);
        // Linux nice is per thread; set it before starting the discard worker.
        const char *n = std::getenv("PVCP_NICE");
        if (setpriority(PRIO_PROCESS,0,n ? atoi(n) : -10) != 0) {
            syscheck(!n && (errno == EACCES || errno == EPERM),"setpriority PVCP_NICE");
            std::fprintf(stderr,"pvcopyd-fleet: keeping inherited nice; default -10 requires CAP_SYS_NICE or RLIMIT_NICE\n");
        }
        use_dsa = engine=="dsa";
        check(!use_dsa || (wq.size()==14 && wq.compare(0,13,"/dev/dsa/wq0.")==0 &&
              wq[13]>='0' && wq[13]<='7'), "need a dedicated /dev/dsa/wq0.0..7");
        setvbuf(logfile,nullptr,_IOLBF,0);
        fleet_engine_open(use_dsa ? wq.c_str() : nullptr, logfile);
        Object total;
        {
            Server server(control);
            total = server.run();
        }
        fleet_engine_close();
        total["kind"] = "daemon_total"; total["daemon_cpu_ns"] = clock_ns(CLOCK_PROCESS_CPUTIME_ID);
        log_row(total);
    } catch (const std::exception &e) {
        std::fprintf(stderr,"pvcopyd-fleet: %s\n",e.what());
        return 1;
    }
    return 0;
}

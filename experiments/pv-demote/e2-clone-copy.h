// SPDX-License-Identifier: GPL-2.0
// Included after fleet control helpers. Each request yields after at most 4 MiB.
struct CloneMapping {
    void *ptr;
    size_t bytes;
    CloneMapping(int fd, size_t size, int prot) : bytes(size) {
        ptr = mmap(nullptr, bytes, prot, MAP_SHARED, fd, 0);
        syscheck(ptr != MAP_FAILED, "map clone image or RAM");
    }
    ~CloneMapping() { munmap(ptr, bytes); }
};
static Object clone_pages(int image, int ram, const Object &request) {
    const auto start = cpu();
    const size_t first = integer(request,"first"), count = integer(request,"count");
    check(count && count <= 1024, "clone copy request size");
    struct stat source{}, target{};
    syscheck(!fstat(image,&source) && !fstat(ram,&target), "clone file size");
    check(first <= size_t(source.st_size)/4104 && count <= size_t(source.st_size)/4104-first,
          "clone record outside image");
    CloneMapping from(image,source.st_size,PROT_READ);
    CloneMapping to(ram,target.st_size,PROT_READ|PROT_WRITE);
    const size_t source_start = first*4104 & ~(PVCP_PAGE-1);
    syscheck(!madvise(static_cast<char *>(from.ptr)+source_start,
                     (first+count)*4104-source_start,MADV_POPULATE_READ), "populate clone image");
    size_t dsa_pages = 0;
    for (size_t base = first; base < first+count; base += 128) {
        void *sources[128], *destinations[128];
        pvcp_entry entries[128]{};
        copy_owner *owners[128];
        vm memory{};
        memory.id_json = "\"e2-clone\"";
        copy_owner owner{&memory,0,0,false,0};
        const unsigned n = std::min<size_t>(128,first+count-base);
        for (unsigned i = 0; i < n; ++i) {
            const auto record = static_cast<char *>(from.ptr)+(base+i)*4104;
            uint64_t offset;
            memcpy(&offset,record,sizeof(offset));
            check(!(offset%PVCP_PAGE) && offset <= size_t(target.st_size)-PVCP_PAGE,
                  "clone RAM offset");
            sources[i] = record+8;
            destinations[i] = static_cast<char *>(to.ptr)+offset;
            syscheck(!madvise(destinations[i],PVCP_PAGE,MADV_POPULATE_WRITE), "populate clone destination");
            entries[i].len = PVCP_PAGE;
            owners[i] = &owner;
        }
        u64 wait = 0;
        batch_stats stats{};
        bool hw = fleet_copy(sources,destinations,entries,n,&wait,&stats,owners);
        if (owner.error) { errno=owner.error; syscheck(false,"clone copy"); }
        if (hw && !owner.fallback) dsa_pages += n;
    }
    return {{"ok",true},{"cpu_ns",cpu()-start},{"dsa_pages",dsa_pages},{"pages",count}};
}

from pathlib import Path
import hashlib
import subprocess

root = Path(__file__).resolve().parent
src = root.parents[1] / 'implementation/virtual_machine/.local/30e-kvm/source'
tdp = (src / 'arch/x86/kvm/mmu/tdp_mmu.c').read_text()
spte = (src / 'arch/x86/kvm/mmu/spte.h').read_text()
def function(text, signature):
    start = text.index(signature)
    brace = text.index('{', start)
    depth = 1
    end = brace + 1
    while depth:
        depth += (text[end] == '{') - (text[end] == '}')
        end += 1
    return text[start:end] + '\n'

checker = function(tdp, 'static int ept_tier_check(')
helpers = ''.join(function(spte, signature) for signature in [
    'static inline bool is_shadow_present_pte(',
    'static inline bool is_large_pte(',
    'static inline kvm_pfn_t spte_to_pfn('])
# Only the environment is supplied here. The checker and its SPTE helpers are
# byte-for-byte extractions from the actual patched kernel source, not mirrors.
header = r'''
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include "kvm_dax.h"
typedef uint64_t u64;
typedef uint64_t kvm_pfn_t;
#define PAGE_SHIFT 12
#define PAGE_SIZE (1ULL << PAGE_SHIFT)
#define PG_LEVEL_4K 1
#define SPTE_ENT_PER_PAGE 512
#define SPTE_MMU_PRESENT_MASK (1ULL << 11)
#define PT_PAGE_SIZE_MASK (1ULL << 7)
#define SPTE_BASE_ADDR_MASK (((1ULL << 52) - 1) & ~(PAGE_SIZE - 1))
#define READ_ONCE(x) (x)
struct kvm_ept_adopt_state { u64 base, bump, data_base, data_bytes, window_bytes; };
static u64 tables[4][512] __attribute__((aligned(4096)));
static u64 table_base;
static void *__va(u64 phys) { return (char *)tables + (phys - table_base); }
_Static_assert(sizeof(struct kvm_ept_adopt) == 80, "adopt size");
_Static_assert(offsetof(struct kvm_ept_adopt, base) == 0, "base");
_Static_assert(offsetof(struct kvm_ept_adopt, bump) == 8, "bump");
_Static_assert(offsetof(struct kvm_ept_adopt, root) == 16, "root");
_Static_assert(offsetof(struct kvm_ept_adopt, data_base) == 24, "data base");
_Static_assert(offsetof(struct kvm_ept_adopt, data_bytes) == 32, "data bytes");
_Static_assert(offsetof(struct kvm_ept_adopt, pages) == 40, "pages");
_Static_assert(offsetof(struct kvm_ept_adopt, role) == 64, "role");
_Static_assert(offsetof(struct kvm_ept_adopt, flags) == 68, "flags");
_Static_assert(offsetof(struct kvm_ept_adopt, window_bytes) == 72, "window tail");
_Static_assert(sizeof(struct kvm_ept_tier) == 48, "tier unchanged");
_Static_assert(KVM_EPT_ADOPT == 0xc050aefbUL, "adopt ioctl");
_Static_assert(KVM_EPT_RELEASE == 0xc050aefaUL, "release ioctl");
_Static_assert(KVM_EPT_TIER == 0xc030aefcUL, "tier ioctl unchanged");
'''
main = r'''
int main(void) {
    struct kvm_ept_adopt_state s = {
        .data_base = 4ULL << 30, .data_bytes = 2ULL << 30,
        .window_bytes = (4ULL << 30) - (80ULL << 20), .bump = sizeof(tables),
    };
    int cases = 0;
    s.base = table_base = s.data_base + s.window_bytes;
#define CHECK(result, level) do { assert(ept_tier_check(&s, tables[0], level) == (result)); cases++; } while (0)
#define LEAF(phys) ((phys) | SPTE_MMU_PRESENT_MASK | 7)
    CHECK(0, 1);
    tables[0][0] = LEAF(s.data_base - PAGE_SIZE); CHECK(0, 1);
    tables[0][0] = LEAF(s.data_base); CHECK(0, 1);
    tables[0][0] = LEAF(s.data_base + s.data_bytes); CHECK(0, 1);
    tables[0][0] = LEAF(s.data_base + s.window_bytes - PAGE_SIZE); CHECK(0, 1);
    tables[0][0] = LEAF(s.data_base + s.window_bytes); CHECK(0, 1);
    tables[0][0] = LEAF(s.base + PAGE_SIZE); CHECK(0, 1);
    tables[0][0] = s.base; CHECK(0, 1); /* non-present is ignored */
    memset(tables, 0, sizeof(tables));
    for (int i = 0; i < 3; i++) tables[i][0] = LEAF(s.base + (i + 1) * PAGE_SIZE);
    for (int i = 0; i < 512; i++) tables[3][i] = LEAF(s.data_base + s.data_bytes + i * PAGE_SIZE);
    CHECK(0, 4); /* node 0 home outside linear data, full chunk */
    tables[3][511] = LEAF(s.data_base + s.window_bytes); CHECK(0, 4);
    tables[3][511] = LEAF(s.data_base); CHECK(0, 4);
    tables[2][0] |= PT_PAGE_SIZE_MASK; CHECK(-EXDEV, 4);
    tables[2][0] = LEAF(s.base + s.bump); CHECK(-EXDEV, 4);
    tables[2][0] = LEAF(s.base - PAGE_SIZE); CHECK(-EXDEV, 4);
    memset(tables, 0, sizeof(tables));
    s.window_bytes = s.data_bytes; /* normalized window_bytes=0 */
    tables[0][0] = LEAF(s.data_base + s.data_bytes - PAGE_SIZE); CHECK(0, 1);
    tables[0][0] = LEAF(s.data_base + s.data_bytes); CHECK(0, 1);
    void *unreadable=mmap(NULL,4096,PROT_NONE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    assert(unreadable!=MAP_FAILED);
    assert(ept_tier_check(&s,unreadable,1)==0);cases++;
    munmap(unreadable,4096);
    printf("actual ept_tier_check: %d cases passed; ABI size=80 tail=72 tier=48\n", cases);
}
'''
(root / 'release-check.c').write_text(header.replace('#include "kvm_dax.h"', '#include "' + str(src / 'include/uapi/linux/kvm_dax.h') + '"') + helpers + checker + main)
subprocess.run(['gcc', '-O2', '-Wall', '-Wextra', '-Werror',
                root / 'release-check.c',
                '-o', root / 'release-check'], check=True)
subprocess.run([root / 'release-check'], check=True)
print('checker SHA256:', hashlib.sha256(checker.encode()).hexdigest())

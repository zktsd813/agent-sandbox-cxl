#!/usr/bin/env bash
# Build the replay bundle on NUMA 0. With no arguments, build and pack the v8h arms.
set -euo pipefail
cd "$(dirname "$0")/.."
repo=$PWD
if [[ ${1:-} != --bound ]]; then
    exec numactl --cpunodebind=0 --membind=0 bash "$repo/scripts/build.sh" --bound "$@"
fi
shift
export PYTHONDONTWRITEBYTECODE=1
jobs=${JOBS:-16}
[[ $jobs =~ ^([1-9]|1[0-6])$ ]] || { echo 'JOBS must be between 1 and 16' >&2; exit 2; }
d=$(realpath -m "${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/clean-build}")
bundle=$d/bundle
mkdir -p "$d/downloads" "$bundle"

pin() {
    python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$@"
}

download() {
    local url=$1 dest=$2
    if [[ ! -f $dest ]]; then
        curl -fLsS --retry 3 "$url" -o "$dest.new"
        mv "$dest.new" "$dest"
    fi
}

prepare_source() (
    local dest=$1 archive=$2
    shift 2
    if [[ -d $dest ]]; then return; fi
    local stage
    stage=$(mktemp -d "$d/source.XXXXXXXX")
    trap 'rm -rf -- "$stage"' EXIT
    mkdir "$stage/tree"
    case $archive in
        *.zip)
            unzip -q "$archive" -d "$stage"
            rmdir "$stage/tree"
            mv "$stage"/linux-kernel-* "$stage/tree"
            ;;
        *) tar xf "$archive" --strip-components=1 -C "$stage/tree" ;;
    esac
    # The original Firecracker patch records this existing entry point as a whole-file addition.
    if [[ $dest == "$d/fc" ]]; then rm "$stage/tree/src/firecracker/src/main.rs"; fi
    for p in "$@"; do
        patch --batch --forward --fuzz=0 -s -p1 -d "$stage/tree" -i "$p"
    done
    mv "$stage/tree" "$dest"
)

fc_source() {
    local pins=$repo/patches/firecracker/source.json archive
    archive=$d/downloads/firecracker-$(pin "$pins" firecracker_base_commit).tar.gz
    download "$(pin "$pins" archive_url)" "$archive"
    prepare_source "$d/fc" "$archive" "$repo/patches/firecracker/$(pin "$pins" firecracker_patch)"
}

fc_cargo() (
    export CARGO_BUILD_JOBS=$jobs
    export RUST_TEST_THREADS=$jobs
    local rust=${E2_RUST:-/Serverless/agent-sandbox-cxl/wt47/47d/rust}
    local cache=${E2_CARGO_CACHE:-/Serverless/agent-sandbox-cxl/wt48/step/tiers-build/cargo}
    local musl=${E2_MUSL:-/Serverless/agent-sandbox-cxl/wt48/step/tiers-build/musl}
    export CARGO_HOME="$d/cargo"
    if [[ ! -d $CARGO_HOME ]]; then cp -a "$cache" "$CARGO_HOME"; fi
    local linker=$d/musl-linker
    mkdir -p "$linker/uapi"
    sed "s|/usr/|$musl/usr/|g; s|/lib/ld-musl|$musl/lib/ld-musl|g" \
        "$musl/usr/lib/x86_64-linux-musl/musl-gcc.specs" > "$linker/musl-gcc.specs"
    printf '#!/bin/sh\nexec x86_64-linux-gnu-gcc "$@" -specs "%s/musl-gcc.specs"\n' "$linker" > "$linker/musl-gcc"
    chmod +x "$linker/musl-gcc"
    ln -sfn /usr/include/linux "$linker/uapi/linux"
    ln -sfn /usr/include/asm-generic "$linker/uapi/asm-generic"
    ln -sfn /usr/include/x86_64-linux-gnu/asm "$linker/uapi/asm"
    export CC_x86_64_unknown_linux_musl="$linker/musl-gcc"
    export CARGO_TARGET_X86_64_UNKNOWN_LINUX_MUSL_LINKER="$linker/musl-gcc"
    export CFLAGS_x86_64_unknown_linux_musl="-isystem $linker/uapi"
    export BINDGEN_EXTRA_CLANG_ARGS_x86_64_unknown_linux_musl="-isystem $musl/usr/include/x86_64-linux-musl -isystem $linker/uapi"
    export PATH="$rust/bin:$PATH"
    cd "$d/fc"
    local command=$1
    shift
    cargo "$command" --offline --locked --release --target x86_64-unknown-linux-musl "$@"
)

firecracker() {
    fc_source
    fc_cargo build --bin firecracker
    install "$d/fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker" "$bundle/"
}

native() {
    make -C host/daemon OUT="$d/native" -j"$jobs" fleet
    install "$d/native/pvcopyd-fleet" "$bundle/"
    gcc -O2 -Wall -Wextra -Werror -static host/metal_probe.c -o "$bundle/metal-probe"
}

guest() {
    local variant=$1 dest=$2 p
    local pins=$repo/patches/linux-guest/source.json src=$d/guest-$1-src out=$d/guest-$1-build
    local end config=$repo/patches/linux-guest/guest.config
    if [[ $variant == 56 ]]; then
        end=$(pin "$pins" reference_patch_end)
        config=$repo/patches/linux-guest/guest-56.config
    else
        end=$(pin "$pins" live_patch_end)
    fi
    local archive=$d/downloads/linux-$(pin "$pins" base_version).tar.xz
    local -a series=()
    for p in "$repo"/patches/linux-guest/[0-9]*.patch; do
        local name=${p##*/}
        if [[ ${name%%-*} > $end ]]; then break; fi
        series+=("$p")
    done
    series+=("$repo/patches/linux-guest/bundle-pool-fixtures.patch")
    download "$(pin "$pins" archive_url)" "$archive"
    prepare_source "$src" "$archive" "${series[@]}"
    mkdir -p "$out" "$dest"
    if ! cmp -s "$config" "$out/.config"; then cp "$config" "$out/.config"; fi
    make -C "$src" O="$out" olddefconfig
    cmp "$config" "$out/.config"
    make -C "$src" O="$out" -j"$jobs" vmlinux bzImage
    install "$out/vmlinux" "$dest/"
    install -m644 "$out/.config" "$dest/guest.config"
}

modules() (
    local release=6.6.0-rc6-roam-20261128
    local pins=$repo/patches/linux-host/kernel-source.json
    local archive=${E2_DCD_ARCHIVE:-$(pin "$pins" archive)}
    if [[ ! -f $archive && -z ${E2_DCD_ARCHIVE:-} ]]; then archive=$(pin "$pins" tar_archive); fi
    if [[ ! -f $archive && -z ${E2_DCD_ARCHIVE:-} ]]; then
        archive=$d/downloads/dcd-$(pin "$pins" tar_commit).tar.gz
        download "$(pin "$pins" archive_url)" "$archive"
    fi
    local roam=${E2_ROAM_BUILD:-/Serverless/agent-sandbox-cxl/wt47/47r/kmod-$release.aYxdrPfK/build}
    local toolchain=${E2_ROAM_TOOLCHAIN:-/Serverless/agent-sandbox-cxl/wt47/47r/bud04-toolchain}
    local work=$d/kmod-$release src=$d/host-src mod=$bundle/modules/$release
    prepare_source "$src" "$archive" "$repo"/patches/linux-host/{cxl-static-capacity,kvm-dax-state}.patch
    mkdir -p "$work/e2pool" "$mod"
    if [[ ! -d $work/build ]]; then
        mkdir "$work/build"
        cp -aL --reflink=auto "$roam/"{.config,Module.symvers,arch,include,scripts,tools} "$work/build/"
        ln -s "$src" "$work/build/source"
        printf 'include %s/Makefile\n' "$src" > "$work/build/Makefile"
    fi
    export LD_LIBRARY_PATH="$toolchain/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    local -a build=(make -s -C "$work/build" -j"$jobs" "CC=$toolchain/bin/gcc-roam" "LD=$toolchain/bin/x86_64-linux-gnu-ld.bfd")
    cp host/e2pool/{Makefile,e2pool.c} "$work/e2pool/"
    "${build[@]}" M="$src/arch/x86/kvm" CONFIG_KVM_AMD= modules
    "${build[@]}" M="$work/e2pool" modules
    install -m644 "$src/arch/x86/kvm/"{kvm.ko,kvm-intel.ko} "$work/e2pool/e2pool.ko" "$mod/"
)

pack() (
    local manifests=${E2_MANIFESTS:-/Serverless/agent-sandbox-cxl/wt48/step/v8h} image
    if (($# == 0)); then
        set -- "$manifests"/realmix-{dram,cxl576,cxl736,wss100,u2048,70,84,70f,84f}.json
    fi
    install -m644 runner/{e2_host,e2_memlog,e2_start,e2_cpus,e2_lanes,metal,handoff_bench,ept_adopt,experiment_sources}.py host/e2pool/configure.py "$bundle/"
    image=$(mktemp -d "$d/initrd.XXXXXXXX")
    trap 'rm -rf -- "$image"' EXIT
    mkdir -p "$image/"{bin,dev,sys,proc,tmp,e2-replay}
    install -m755 "${E2_BUSYBOX:-/bin/busybox}" "$image/bin/busybox"
    install -m755 guest/guest-e2-init.sh "$image/init"
    install -m755 guest/swe-handoff-guest-run.sh "$image/swe-handoff-guest-run.sh"
    install -m755 guest/bundle-tb.sh "$image/e2-replay/tb"
    gcc -std=gnu11 -Wall -Wextra -Werror -O2 -static guest/guest-memlog.c -o "$image/bin/e2-memlog"
    gcc -std=gnu11 -Wall -Wextra -Werror -O2 -static -pthread guest/bundle-load.c -lm -o "$image/e2-replay/load"
    gcc -O2 -static guest/trx3.c -o "$image/e2-replay/trx"
    python3 -B harness/bundle2fc.py stage "$bundle" "${E2_PAYLOAD:-/Serverless/agent-sandbox-cxl/wt48/63/payload}" "$image/e2-replay" "$@"
    (cd "$image" && find . -print0 | sort -z | cpio --quiet --null -o -H newc --owner=0:0) > "$bundle/initramfs.cpio.new"
    mv "$bundle/initramfs.cpio.new" "$bundle/initramfs.cpio"
    if [[ ! -s $bundle/template-release ]]; then
        date -u +%Y%m%dT%H%M%SZ > "$bundle/template-release"
    fi
)

metal_pack() {
    if (($# != 2)); then
        echo 'Usage: build.sh metal-pack BASE_ASSETS HEAVY_PLAN' >&2
        return 2
    fi
    local header=$d/host-src/include/uapi/linux/kvm_dax.h
    gcc -O2 -Wall -Wextra -Werror -static -pthread "-DCXL_KVM_DAX_HEADER=\"$header\"" guest/metal-guest.c -o "$d/native/metal-guest"
    python3 -B scripts/pack-metal.py "$bundle" "$d/metal-bundle" "$1" "$2" "$d/native/metal-guest" "${E2_BUSYBOX:-/bin/busybox}"
}

run_test() {
    "$@" || test_status=1
}

test_e2() {
    run_test fc_cargo test -p firecracker resident_control_reassembles_fragments_and_rejects_oversized_frames
    run_test fc_cargo test -p firecracker test_e2_clone_start_action
    run_test fc_cargo test -p vmm test_prepare_save_
    run_test fc_cargo test -p vmm io_uring::tests::test_drain_
    run_test fc_cargo test -p vmm test_e2_clone_start_loads_state_before_vm_construction
    run_test fc_cargo test -p vmm e2_clone::tests
    run_test fc_cargo test -p vmm e2::tests
    run_test fc_cargo test -p vmm e2_swe_memslots
    run_test fc_cargo test -p vmm ept_adopt::sparse::tests
    run_test fc_cargo test -p vmm e2_initrd_ends_on_the_boot_node
    run_test fc_cargo test -p acpi_tables numa::tests
    run_test fc_cargo test -p vmm test_guest_numa_
}

test_all() {
    run_test make -C host/daemon OUT="$d/native" -j"$jobs" check
    export PVCOPYD_FLEET="$d/native/pvcopyd-fleet"
    export E2_FLEET_BIN="$PVCOPYD_FLEET" E2_CLONE_DAEMON="$PVCOPYD_FLEET"
    export E2_SNAPSHOT_TEST_DIR="$d"
    export PYTHONPATH="$repo/runner:$repo/harness:$repo/analysis"
    run_test python3 -B -m unittest discover -s runner
    run_test python3 -B -m unittest discover -s harness
    run_test python3 -B -m unittest discover -s analysis
    run_test fc_cargo test -p vmm test_prepared_worker_
    run_test fc_cargo test -p vmm snapshot::tests
    run_test fc_cargo test -p firecracker test_parse_put_actions
    run_test fc_cargo test -p vmm test_repeated_restore_retains_registered_buffer_event
    run_test fc_cargo test -p vmm devices::legacy::serial::tests -- --test-threads=1
    run_test fc_cargo test -p vmm cpu_time::tests
    run_test fc_cargo test -p vmm dsa::saving_tests
    run_test fc_cargo test -p vmm cxl_ram::saving_tests
    run_test fc_cargo test -p vmm dsa::tests
    run_test fc_cargo test -p vmm cxl_ram::tests
    run_test fc_cargo test -p vmm noncoherent::tests
    run_test fc_cargo test -p vmm noncoherent::fast_tests
    run_test fc_cargo test -p vmm ept_tier::tests
    run_test fc_cargo test -p vmm ept_adopt::tests
    test_e2
}

target=${1:-all}
if (($#)); then shift; fi
case $target in
    all) firecracker; native; guest live "$bundle"; modules; pack "$@" ;;
    firecracker|native|modules|pack) "$target" "$@" ;;
    guest) guest 56 "$d/guest-56" ;;
    guest-live) guest live "$bundle" ;;
    metal-pack) metal_pack "$@" ;;
    test|test-e2)
        fc_source
        test_status=0
        if [[ $target == test ]]; then test_all; else test_e2; fi
        exit "$test_status"
        ;;
    *) echo 'Usage: build.sh {all|firecracker|native|guest|guest-live|modules|pack|metal-pack|test|test-e2} [MANIFEST...]' >&2; exit 2 ;;
esac

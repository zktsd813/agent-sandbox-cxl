#!/usr/bin/env bash
set -euo pipefail
d=/Serverless/agent-sandbox-cxl/wt48/56
export PATH="$d/rust/bin:$PATH"
export CARGO_HOME=$d/cargo CARGO_BUILD_JOBS=4 CARGO_PROFILE_DEV_DEBUG=0
export CC_x86_64_unknown_linux_musl=$d/musl/musl-gcc
export CARGO_TARGET_X86_64_UNKNOWN_LINUX_MUSL_LINKER=$CC_x86_64_unknown_linux_musl
export CFLAGS_x86_64_unknown_linux_musl="-isystem $d/musl/uapi"
export BINDGEN_EXTRA_CLANG_ARGS_x86_64_unknown_linux_musl="-isystem $d/musl/usr/include/x86_64-linux-musl -isystem $d/musl/uapi"
cd "$d/fc-integ58"
env -u FC_E2_CLONE_STATE cargo test --offline --locked --target x86_64-unknown-linux-musl -p vmm --lib test_e2_clone_start_loads_state_before_vm_construction
cargo test --offline --locked --target x86_64-unknown-linux-musl -p firecracker --bin firecracker test_e2_clone_start_action
cargo test --offline --locked --target x86_64-unknown-linux-musl -p vmm --lib e2_clone::tests

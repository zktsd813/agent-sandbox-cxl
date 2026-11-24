#!/usr/bin/env bash
set -euo pipefail
V="$PWD/implementation/virtual_machine"
export CXL_LAB_FC_SOURCE="$V/.local/metal/20261124-merged2/fc" JOBS=8 CARGO_BUILD_JOBS=8
# Use build.sh's offline cargo/toolchain setup without executing its dispatcher.
source <(sed '/^case "${1:---help}"/,$d' "$V/build.sh" | sed 's|lab_dir="$(cd -- "$(dirname -- "${BASH_SOURCE\[0\]}")" && pwd)"|lab_dir="'"$V"'"|')
fc_cargo test -p acpi_tables
fc_cargo test -p vmm acpi::tests::test_guest_numa

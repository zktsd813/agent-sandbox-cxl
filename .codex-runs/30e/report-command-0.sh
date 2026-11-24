V=$PWD/implementation/virtual_machine
N=(nice -n 19 numactl --physcpubind=24-31 --membind=0)
"${N[@]}" python3 "$V/metal_build.py" --source "$V/.local/build07-linux" --output "$V/.local/30e-kvm-rebuild"
"${N[@]}" env JOBS=8 CARGO_BUILD_JOBS=8 CXL_LAB_FC_SOURCE="$V/.local/metal/20261124-merged2/fc" \
  bash "$V/build.sh" firecracker
"${N[@]}" env JOBS=8 CARGO_BUILD_JOBS=8 CXL_LAB_FC_SOURCE="$V/.local/metal/20261124-merged2/fc" \
  CXL_LAB_KERNEL_SOURCE="$V/.local/30e-kvm/source" bash "$V/build.sh" test
"${N[@]}" python3 "$V/metal_build.py" --package --output "$V/.local/metal/20261124-numa/bundle-rebuild" \
  --guest-build "$V/.local/metal/20261124-numa/guest-build" --fc-source "$V/.local/metal/20261124-merged2/fc" \
  --modules "$V/.local/30e-kvm/modules" --kvm-header "$V/.local/30e-kvm/source/include/uapi/linux/kvm_dax.h" \
  --base-assets "$V/.local/metal/20261124-merged2/bundle"

# 28 progress

- 27c merged over 83607b3; actual CPU sibling count and Inactive(file) node0 budget retained.
- Resolving 27d selection with lane scheduler; private build/bundle preparation underway.
- a352cfb: 27d merged; --only + --lanes connected; 76 default cases (time-flush8 4 arms removed), v2 51 retained.
- Python 73 passed; two concurrent localhost lane combo hops passed; full original baseline table equals archived fixture.
- Full merged Firecracker patch applied/reverse-checked with fuzz=0; release rebuilt (4f34cf02...). Guest/shared-probe/initramfs 17 files reused from 27d, KVM modules also byte-equal to 26.
- Full build.sh test passed: Python73, Rust unique19 / executions20, C static compile; no failed/ignored.
- bud04 merged-20261124 copied: code51 + bundle19 =70 SHA256 OK; Firecracker --version passed.
- Nonroot preflight lanes0/1/2 all ready=true, failures=[]; A node0 free2.13GiB + inactive file =>109.05GiB available. fuser empty for all lanes within nonroot visibility.
- Report contains conflict resolutions, evidence, remaining physical-test risks and ready-to-run Claude commands. No VM/DAX/sudo/module/sysfs operations or push. vm-cleanup still83607b3.

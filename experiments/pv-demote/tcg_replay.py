"""Guest replay fixture for the TCG tests."""
from pathlib import Path
import shutil
import subprocess


def make_replay_initrd(directory, binaries, enabled, policy):
    """Boot the actual 40 init/trx pair, with a tiny persistent job disk."""
    root, job = directory / "initrd", directory / "job-source"
    for name in ("bin", "dev", "proc", "sys", "tmp", "etc", "microvm", "job"):
        (root / name).mkdir(parents=True)
    shutil.copy2("/bin/busybox", root / "bin/busybox")
    (root / "bin/sh").symlink_to("busybox")
    (root / "microvm/busybox").symlink_to("/bin/busybox")
    for name in ("cmd", "out", "data"):
        (job / name).mkdir(parents=True)
    shutil.copy2(Path(__file__).with_name("tier-init3.sh"), job / "init")
    shutil.copy2(binaries / "trx3", job / "trx")
    files = {"numa": "2 1\n", "meta": "2 0\n", "cwd": "/job/data\n",
             "demote-all": "0 1 0\n", "pv-copy": f"{enabled} 0x500\n",
             "promote-back": f"{policy} 1 0 0\n", "run": '#!/bin/sh\nexec /bin/sh "$1"\n',
             "cmd/000.sh": "/bin/busybox dd if=/dev/zero of=/job/data/pattern bs=1M count=8\n/bin/busybox sync\n",
             "cmd/001.sh": "/bin/busybox dd if=/job/data/pattern of=/dev/null bs=1M\n/bin/busybox sleep 1\n",
             "cmd/000.gap": "0\n", "cmd/001.gap": "0.001\n", "cmd/000.timeout": "30\n", "cmd/001.timeout": "30\n"}
    for name, value in files.items():
        (job / name).write_text(value)
    for name in ("init", "run"):
        (job / name).chmod(0o755)
    (root / "init").write_text("#!/bin/sh\n/bin/busybox mount -t devtmpfs devtmpfs /dev\n"
                               "/bin/busybox mount -t ext4 /dev/vda /job || exit 1\n"
                               "exec /bin/sh /job/init\n")
    (root / "init").chmod(0o755)
    with (directory / "initrd.cpio").open("wb") as output:
        subprocess.run(["bash", "-c", "find . -print0 | cpio --null -o --format=newc"],
                       cwd=root, stdout=output, check=True, stderr=subprocess.PIPE)


def qemu_command(args, directory, disk, initrd=None, qmp_name="qmp.sock"):
    qmp_path = directory / qmp_name
    command = ["qemu-system-x86_64", "-name", "pv-check,debug-threads=on", "-accel", args.accel, "-machine", "q35,hmat=on",
               "-cpu", "max" if args.accel == "tcg" else "host", "-smp", "2", "-m",
               f"{args.node0_mib + args.node1_mib}M", "-nodefaults", "-display", "none",
               "-no-reboot", "-serial", "stdio", "-monitor", "none", "-S",
               "-qmp", f"unix:{qmp_path},server=on,wait=off",
               "-kernel", str(args.kernel.resolve()), "-initrd", str(initrd or directory / "initrd.cpio"),
               "-append", f"console=ttyS0 panic=-1 pv_copy.port={getattr(args, 'port', 9407)}",
               "-device", f"vhost-vsock-pci,guest-cid={args.cid}",
               "-drive", f"file={disk},if=none,id=d0,format=raw,cache=writeback",
               "-device", "virtio-blk-pci,drive=d0"]
    balloon = getattr(args, "mode", None) == "balloon"
    if balloon:
        command += ["-chardev", f"socket,id=phase,path={directory / 'phase.sock'},server=on,wait=off",
                    "-device", "virtio-serial-pci", "-device", "virtserialport,chardev=phase,nr=1,name=pv-phase"]
    prealloc = "off" if balloon else "on,prealloc-threads=4"
    for node, mib in enumerate((args.node0_mib, args.node1_mib)):
        host_node = args.host_node1 if node else 0
        command += ["-object", f"memory-backend-memfd,id=m{node},size={mib}M,share=on,host-nodes={host_node},policy=bind,prealloc={prealloc}",
                    "-numa", f"node,nodeid={node},memdev=m{node},initiator=0" + (",cpus=0-1" if not node else ""),
                    "-numa", f"hmat-lb,initiator=0,target={node},hierarchy=memory,data-type=access-latency,latency={119 if not node else 661}",
                    "-numa", f"hmat-lb,initiator=0,target={node},hierarchy=memory,data-type=access-bandwidth,bandwidth={('116G' if not node else '10G')}"]
    command += ["-numa", "dist,src=0,dst=1,val=14"]
    if getattr(args, "tcg_notify", False):
        command += ["-gdb", f"unix:{directory / 'gdb.sock'},server=on,wait=off"]
    return command

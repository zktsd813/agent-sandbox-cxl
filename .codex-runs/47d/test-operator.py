"""Exercise the operator's actual restoration function against two file-backed module identities."""
from pathlib import Path
import subprocess
import tempfile

script=Path(__file__).with_name('root-lab.sh').read_text()
restore=script[script.index('restore() {'):script.index('maintain() {')]
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    tools=root/'bin'
    tools.mkdir()
    # No kernel/DSA tools are in this PATH. The only module commands are the
    # shell functions below, and every sysfs reference is under the fixture.
    for name in ('cat','ls','rm','mkdir'):
        (tools/name).symlink_to(Path('/usr/bin')/name)
    state=root/'state'
    state.mkdir()
    sys=root/'sys'
    for m in ('kvm','kvm_intel','e2pool'):
        node=sys/'module'/m
        (node/'holders').mkdir(parents=True)
        (node/'parameters').mkdir()
        (node/'srcversion').write_text('patch')
        (node/'refcnt').write_text('1' if m=='kvm' else '0')
        (node/'parameters'/'test').write_text('changed')
        (state/(m+'.stock')).write_text('stock-'+m)
        (state/(m+'.parameters')).write_text('test=saved\n')
    (state/'kvm-touched').touch()
    (state/'pool-touched').touch()
    (state/'dsa.json').touch()
    (sys/'bus/dsa/devices/dsa0').mkdir(parents=True)
    (sys/'bus/dsa/devices/dsa0/state').write_text('enabled')
    stubs=r'''
python3() {
    [[ $2 = reset && $3 = --state-file && $4 = "$state/dsa.json" ]] || return 1
    echo disabled > "$sys/bus/dsa/devices/dsa0/state"
    rm "$state/dsa.json"
}
rmmod() {
    [[ $(cat "$sys/module/$1/refcnt") = 0 ]] || return 1
    rm -r "$sys/module/$1"
    if [[ $1 = kvm_intel ]]; then echo 0 > "$sys/module/kvm/refcnt"; fi
}
modprobe() {
    mkdir -p "$sys/module/$1/parameters" "$sys/module/$1/holders"
    cat "$state/$1.stock" > "$sys/module/$1/srcversion"
    echo saved > "$sys/module/$1/parameters/test"
    echo 0 > "$sys/module/$1/refcnt"
    if [[ $1 = kvm_intel ]]; then
        echo 1 > "$sys/module/kvm/refcnt"
        : > "$sys/module/kvm/holders/kvm_intel"
    fi
}
'''
    sandbox=restore.replace('/sys/',str(sys)+'/')
    env=dict(PATH=str(tools),sys=str(sys),state=str(state))
    proc=subprocess.run(['/bin/bash','-eu'],input=stubs+sandbox+'\nrestore "$state" "." pool A\n',
                        env=env,text=True,check=True,capture_output=True)
    assert 'RESTORED role=A kvm=stock-kvm refcnt=1,0 dsa=disabled' in proc.stdout
    assert not (state/'kvm-touched').exists() and not (state/'dsa.json').exists()
    assert not (sys/'module/e2pool').exists()
    print(proc.stdout.strip())

# Run the real precheck on two ordinary-file HPA mappings, including a gap.
geometry=script[script.index('lane_geometry() {'):script.index('precheck() {')]
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp); device=root/'dax1.0'
    device.mkdir()
    (device/'driver').symlink_to(root/'device_dax')
    for name,value in [('align',4096),('size',8192),('resource',0x100000000)]:
        (device/name).write_text(str(value))
    for i in range(2):
        m=device/f'mapping{i}';m.mkdir()
        for name,value in [('page_offset',i),('start',0x100000000+i*4096),('end',0x100000000+(i+1)*4096-1)]:
            (m/name).write_text(hex(value))
    code=geometry.replace('/sys/bus/dax/devices',str(root))+'\nlane_geometry dax1.0\n'
    subprocess.run(['bash','-e'],input=code,text=True,check=True,capture_output=True)
    (device/'mapping1/start').write_text(hex(0x100002000))
    assert subprocess.run(['bash','-e'],input=code,text=True,capture_output=True).returncode!=0
print('Contiguous device mappings accepted and disjoint HPA rejected')

lookup=script[script.index('module_dir() {'):script.index('precheck() {')]
with tempfile.TemporaryDirectory() as tmp:
    bundle=Path(tmp)
    niagara='6.6.0-rc6-niagara-lreclaim-20260923'
    roam='6.6.0-rc6-roam-20261127'
    for release in (niagara,roam):
        mods=bundle/'modules'/release
        mods.mkdir(parents=True)
        (mods/'SHA256SUMS').write_text('fixture')
    for hosts in ((niagara,roam),(roam,roam)):
        for release in hosts:
            want=bundle/'modules'/release
            result=subprocess.check_output(['bash','-ec',lookup+'\nuname() { echo "$release"; }\nmodule_dir "$1"','bash',bundle],
                                           env=dict(release=release),text=True)
            assert Path(result.strip())==want
print('Mixed Niagara/Roam and Roam/Roam each select the local release')

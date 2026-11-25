"""Exercise production guest disk snapshots and host failure decisions, no VM."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
import metal
import metal_report


class DiskProofTests(unittest.TestCase):
    def test_actual_guest_snapshot_detects_content_metadata_and_read_errors(self):
        source=(metal.HERE/'swe-handoff-guest-run.sh').read_text()
        functions=source[source.index('disk_snapshot() {'):source.index('ext4_count()')]
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp);tree=d/'tree';tree.mkdir();p=tree/'go.mod';p.write_text('module gin\n')
            (d/'files').write_text(str(p)+'\n');(d/'roots').write_text(str(tree)+'\n')
            def snap(name):
                return subprocess.run(['sh','-c',functions+'\nD=$1; disk_snapshot "$1/$2"','test',tmp,name],capture_output=True,text=True)
            self.assertEqual(snap('a').returncode,0)
            a=(d/'a.sha256').read_bytes();meta=(d/'a.metadata').read_bytes()
            p.write_text('module corrupted\n');self.assertEqual(snap('b').returncode,0)
            self.assertNotEqual(a,(d/'b.sha256').read_bytes());self.assertNotEqual(meta,(d/'b.metadata').read_bytes())
            p.unlink();self.assertNotEqual(snap('missing').returncode,0)

    def test_actual_guest_drop_cache_retry_classifies_recovery_and_persistent_damage(self):
        source=(metal.HERE/'swe-handoff-guest-run.sh').read_text()
        start=source.index('disk_check() {');end=source.index('\n}\n',start)+3
        # Only absolute pseudo-filesystem paths are replaced with fixture paths.
        function=source[start:end].replace('/ram/disk-proof','$FIXTURE').replace('/proc/sys/vm/drop_caches','$FIXTURE/drop_caches')
        expected=hashlib.sha256(b'good\n').hexdigest()+':'+hashlib.sha256(b'metadata\n').hexdigest()
        for recover in [True,False]:
            with tempfile.TemporaryDirectory() as tmp:
                d=Path(tmp);(d/'files').write_text('one-file\n')
                stub='''FIXTURE=$1; R=$1; TOKEN=fixture; EXTRA=$2; recover=$3; attempt=0
ext4_count() { echo 0; }
disk_snapshot() {
 attempt=$((attempt+1))
 value=bad
 if [ "$attempt" -gt 1 ] && [ "$recover" = yes ]; then value=good; fi
 printf '%s\\n' "$value" > "$1.sha256"
 printf 'metadata\\n' > "$1.metadata"
}
'''
                r=subprocess.run(['sh','-c',stub+function+'\ndisk_check','test',tmp,expected,'yes' if recover else 'no'],capture_output=True,text=True)
                self.assertEqual(r.returncode,0,r.stderr)
                receipt=json.loads(r.stdout)
                self.assertFalse(receipt['equal']);self.assertEqual(receipt['retry_equal'],recover)
                self.assertEqual((d/'drop_caches').read_text(),'3\n')

    def test_host_persists_retry_before_rejecting_guest_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            c=SimpleNamespace(out=Path(tmp),trace_command=Mock())
            s=SimpleNamespace(epoch=1,role='B');report={}
            good=dict(content_sha256='a',metadata_sha256='b',equal=True,first_ok=True,files=1,ext4_errors=0,retry_equal=None)
            c.trace_command.return_value=dict(receipt=dict(good));metal.check_guest_disk(c,s,report,'hop0')
            for changes in [dict(equal=False,retry_equal=True),dict(ext4_errors=1),dict(first_ok=False)]:
                c.trace_command.return_value=dict(receipt=dict(good,**changes))
                with self.assertRaises(RuntimeError):metal.check_guest_disk(c,s,report,'hop1')
                self.assertEqual(json.loads((Path(tmp)/'report.json').read_text())['disk_checks'][-1]['receipt'],dict(good,**changes))

    def test_standard_report_rejects_ext4_even_with_successful_command_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp);(d/'0001-final-guest-log.bin').write_text('EXT4-fs error (device vda): checksum invalid\n')
            report=dict(result='passed',disk_checks=[dict(receipt=dict(equal=True,first_ok=True,ext4_errors=0))])
            result=metal_report.correctness('swe',dict(result='passed'),report,d,[],[])
            self.assertEqual(result['result'],'failed');self.assertEqual(result['ext4_errors'],1)

    def test_stopped_swe_case_is_hashed_dsa(self):
        name,changes=metal.select_suite_cases('^numa-bg-swe-n1024-dsa-stopped$')[0]
        self.assertEqual(changes['copy_engine'],'dsa');self.assertTrue(changes['hashes'])
        self.assertTrue(changes['promote_node0']);self.assertFalse(changes['bg_promote'])

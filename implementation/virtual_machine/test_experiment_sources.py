"""Source paths and their checkout are recorded for experiment results."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from experiment_sources import record_sources


class SourceReferenceTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.git('init', '-q')
        self.source = self.root / 'runner.py'
        self.source.write_text('print("first revision")\n')
        self.commit()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), '-c', 'user.name=Test',
            '-c', 'user.email=test@example.invalid', *args], stderr=subprocess.STDOUT)

    def commit(self):
        self.git('add', 'runner.py')
        self.git('commit', '-qm', 'Measured source')

    def test_record_checkout_and_relative_paths(self):
        reference = record_sources(self.root, ['runner.py'])
        self.assertEqual(reference['commit'], self.git('rev-parse', 'HEAD').decode().strip())
        self.assertEqual(reference['paths'], {'runner.py': 'runner.py'})

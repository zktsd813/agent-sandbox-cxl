import unittest
from experiment import CommandHistory


class CommandHistoryTest(unittest.TestCase):
    def test_same_then_family_then_rule(self):
        h = CommandHistory(rule_cpu_s=5.0)
        spec = dict(kind='coding', name='apache__druid-13704')
        self.assertEqual(h.predict(spec, 'ls -la'), (0.0, 'none'))
        self.assertEqual(h.predict(spec, 'mvn test -pl core'), (5.0, 'rule'))
        h.observe(spec, 'mvn test -pl core', 40.0)
        self.assertEqual(h.predict(spec, 'mvn test -pl core'), (40.0, 'same'))
        self.assertEqual(h.predict(spec, 'mvn test -pl other'), (40.0, 'family'))
        # Another repository has no history and falls back to the rule.
        self.assertEqual(h.predict(dict(kind='coding', name='google__gson-2024'), 'mvn test -pl core'), (5.0, 'rule'))

    def test_light_history_overrides_rule(self):
        h = CommandHistory(rule_cpu_s=5.0)
        spec = dict(kind='rl', name='laravel__framework-48573')
        h.observe(spec, 'vendor/bin/phpunit --version', 0.02)
        self.assertEqual(h.predict(spec, 'vendor/bin/phpunit --version')[1], 'same')
        self.assertLess(h.predict(spec, 'vendor/bin/phpunit --version')[0], 1)

    def test_replay_blocks_share_one_series_key(self):
        h = CommandHistory(rule_cpu_s=5.0)
        spec = dict(kind='android', name='x')
        h.observe(spec, '/e2-replay/load /e2-replay/sample-a.tsv 0 30', 50.0)
        self.assertEqual(h.predict(spec, '/e2-replay/load /e2-replay/sample-a.tsv 30 60'), (50.0, 'same'))


if __name__ == '__main__':
    unittest.main()

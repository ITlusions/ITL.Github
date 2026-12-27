import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helm_pipeline.security.base_ref import BaseRef
from helm_pipeline.security.pipeline import SecurityPipeline
from helm_pipeline.security.profiles import SecurityProfiles
from case import test_case


class BaseRefTest(unittest.TestCase):
    """Admin settings and level exclusions come from the base revision of a change."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        patcher = mock.patch.dict(os.environ, {'SECURITY_PROFILES_REF': 'main', 'GITHUB_BASE_REF': ''})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.git('init', '-q', '-b', 'main')
        self.write('charts/demo/Chart.yaml', 'name: demo\n')

    def git(self, *arguments):
        subprocess.run(['git', '-C', str(self.root), '-c', 'user.name=t', '-c', 'user.email=t@example.org',
                        '-c', 'commit.gpgsign=false', *arguments], check=True, capture_output=True)

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'base')

    def level(self):
        return SecurityProfiles(self.root).effective(self.root / 'charts' / 'demo')

    @test_case('TC-REF-001', 'A branch cannot lower or delete the admin minimum of its base, only raise it')
    def test_minimum_from_base(self):
        """Test that the stricter of the base and checked-out admin file wins."""
        self.write('security/security-profiles.yaml', 'default: standard\n')
        self.commit()
        self.write('security/security-profiles.yaml', 'default: basic\n')
        self.assertEqual(self.level(), 'standard')
        (self.root / 'security' / 'security-profiles.yaml').unlink()
        self.assertEqual(self.level(), 'standard')
        self.write('security/security-profiles.yaml', 'default: high\n')
        self.assertEqual(self.level(), 'high')

    @test_case('TC-REF-002', 'A base without an admin file leaves charts at basic')
    def test_base_without_file(self):
        """Test that an absent file in the base revision is not an error."""
        self.commit()
        self.assertEqual(self.level(), 'basic')

    @test_case('TC-REF-003', 'A base revision that cannot be read fails the check')
    def test_unreadable_base(self):
        """Test that a missing revision raises instead of falling back to the checkout."""
        self.commit()
        with self.assertRaises(RuntimeError):
            BaseRef(self.root, {'SECURITY_PROFILES_REF': 'origin/nowhere'}).read('security/security-profiles.yaml')

    @test_case('TC-REF-004', 'A levelled chart ignores exclusions that its base does not have')
    def test_exclusions_from_base(self):
        """Test that new exclusions apply at basic but not above it."""
        self.commit()
        self.write('charts/demo/exceptions.yaml',
                   'kubescape:\n  - name: x\n    owner: me\n    expires: 2999-01-01\n    request: T-1\n'
                   '    posturePolicies:\n      - controlID: C-0013\n')
        exceptions = SecurityPipeline(self.root).charts.exceptions
        self.assertEqual(len(exceptions.applied_kubescape('demo')), 1)
        self.write('security/security-profiles.yaml', 'default: standard\n')
        self.assertEqual(exceptions.applied_kubescape('demo'), [])
        self.commit()
        self.assertEqual(len(exceptions.applied_kubescape('demo')), 1)

    def problem(self, name='demo'):
        return SecurityProfiles(self.root).lowering(self.root / 'charts' / name)

    @test_case('TC-REF-005', 'Removing or lowering the annotation keeps the level and fails the change')
    def test_annotation_from_base(self):
        """Test that the base annotation counts and that an admin entry authorises the lowering."""
        self.write('charts/demo/Chart.yaml', 'name: demo\nannotations:\n  security-profile: high\n')
        self.commit()
        self.assertIsNone(self.problem())
        for text in ('name: demo\n', 'name: demo\nannotations:\n  security-profile: "2"\n'):
            self.write('charts/demo/Chart.yaml', text)
            self.assertEqual(self.level(), 'high')
            self.assertIn('from 3 (high)', self.problem())
        self.write('security/security-profiles.yaml', 'minimum:\n  demo: 2\n')
        self.assertIsNone(self.problem())
        self.assertEqual(self.level(), 'high')

    def assert_rename_keeps(self, old, new, level):
        (self.root / 'charts' / old).rename(self.root / 'charts' / new)
        self.write(f'charts/{new}/Chart.yaml', f'name: {new}\n')
        self.assertEqual(SecurityProfiles(self.root).effective(self.root / 'charts' / new), level)
        self.assertIn('lowers', self.problem(new))
        self.assertIsNone(self.problem('plain'))

    @test_case('TC-REF-006', 'A renamed chart keeps the level of its admin minimum')
    def test_renamed_chart_with_minimum(self):
        """Test that a new directory takes over the admin minimum of a chart that is gone."""
        self.write('security/security-profiles.yaml', 'minimum:\n  demo: high\n')
        self.write('charts/plain/Chart.yaml', 'name: plain\n')
        self.commit()
        self.assert_rename_keeps('demo', 'fresh', 'high')

    @test_case('TC-REF-007', 'A renamed chart keeps the level of its annotation')
    def test_renamed_chart_with_annotation(self):
        """Test that a new directory takes over the annotation of a chart that is gone."""
        self.write('charts/noted/Chart.yaml', 'name: noted\nannotations:\n  security-profile: standard\n')
        self.write('charts/plain/Chart.yaml', 'name: plain\n')
        self.commit()
        self.assert_rename_keeps('noted', 'other', 'standard')

    @test_case('TC-REF-008', 'A chart moved into the directory of another chart keeps its level')
    def test_chart_moved_over_another(self):
        """Test that a directory whose chart name changes takes over the level of the vanished chart."""
        self.write('charts/noted/Chart.yaml', 'name: noted\nannotations:\n  security-profile: high\n')
        self.commit()
        (self.root / 'charts' / 'noted' / 'Chart.yaml').unlink()
        self.write('charts/demo/Chart.yaml', 'name: noted\n')
        self.assertEqual(self.level(), 'high')
        self.assertIn('lowers', self.problem())

    @test_case('TC-REF-009', 'A lowering change fails the chart scan')
    def test_scan_fails_on_lowering(self):
        """Test that the scan reports the lowering, also for a chart that is not rendered."""
        self.write('charts/demo/Chart.yaml', 'name: demo\ntype: library\nannotations:\n  security-profile: high\n')
        self.commit()
        self.write('charts/demo/Chart.yaml', 'name: demo\ntype: library\n')
        with self.assertRaisesRegex(RuntimeError, 'violation'):
            SecurityPipeline(self.root).scan_chart('demo')

    @test_case('TC-REF-010', 'An exclusion on the integration branch counts for the release only once main has it')
    def test_release_pull_request_exclusions(self):
        """Test the documented order: an exclusion lands on main before the release pull request."""
        self.write('security/security-profiles.yaml', 'default: standard\n')
        self.commit()
        self.git('checkout', '-q', '-b', 'develop')
        exclusion = ('kubescape:\n  - name: x\n    owner: me\n    expires: 2999-01-01\n    request: T-1\n'
                     '    posturePolicies:\n      - controlID: C-0013\n')
        self.write('charts/demo/exceptions.yaml', exclusion)
        self.commit()
        exceptions = SecurityPipeline(self.root).charts.exceptions
        self.assertEqual(exceptions.applied_kubescape('demo'), [])
        self.git('checkout', '-q', 'main')
        self.write('charts/demo/exceptions.yaml', exclusion)
        self.commit()
        self.git('checkout', '-q', 'develop')
        self.assertEqual(len(exceptions.applied_kubescape('demo')), 1)


if __name__ == '__main__':
    unittest.main()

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


if __name__ == '__main__':
    unittest.main()

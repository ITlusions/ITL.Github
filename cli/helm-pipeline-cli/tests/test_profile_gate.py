import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from helm_pipeline.core.github import GitHubFiles
from helm_pipeline.security.pipeline import SecurityPipeline
from helm_pipeline.security.profiles import controls_for
from case import test_case


BARE = {'apiVersion': 'apps/v1', 'kind': 'Deployment', 'metadata': {'name': 'demo'},
        'spec': {'template': {'spec': {'containers': [{'name': 'demo', 'image': 'demo:1'}]}}}}


class FakeTools:
    """Stand in for helm, trivy and kubescape; kubescape reports the given control statuses."""

    def __init__(self, statuses, manifest=BARE):
        self.statuses = statuses
        self.manifest = manifest
        self.calls = []

    def __call__(self, command, **kwargs):
        command = [str(part) for part in command]
        self.calls.append(command)
        stdout = yaml.safe_dump(self.manifest) if command[:2] == ['helm', 'template'] else ''
        if command[0] == 'kubescape':
            controls = {key: {'status': {'status': value}} for key, value in self.statuses.items()}
            Path(command[command.index('--output') + 1]).write_text(
                json.dumps({'summaryDetails': {'controls': controls}}), encoding='utf-8')
        return subprocess.CompletedProcess(command, 0, stdout, '')


class ProfileGateTest(unittest.TestCase):
    """The chart scan fails when a chart does not meet its security level."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.chart = self.root / 'charts' / 'demo'
        self.chart.mkdir(parents=True)

    def scan(self, level, tools):
        (self.chart / 'Chart.yaml').write_text(
            f'apiVersion: v2\nname: demo\nversion: 1.0.0\nannotations:\n  security-profile: {level}\n',
            encoding='utf-8')
        SecurityPipeline(self.root, runner=tools).scan_chart('demo')

    @test_case('TC-PGT-001', 'A chart at basic is scanned without level violations')
    def test_basic_passes(self):
        """Test that an unhardened chart passes at basic."""
        self.scan('basic', FakeTools({}))

    @test_case('TC-PGT-002', 'A chart scan fails on manifest violations of its level')
    def test_standard_manifest_violations_fail(self):
        """Test that an unhardened chart fails at standard."""
        passed = {control: 'passed' for control in controls_for('standard')['kubescape']}
        with self.assertRaisesRegex(RuntimeError, 'violation.*standard'):
            self.scan('standard', FakeTools(passed))

    @test_case('TC-PGT-003', 'A failing or unevaluated Kubescape control fails the chart scan')
    def test_scanner_violations_fail(self):
        """Test that a failed control and a missing control both count as violations."""
        empty = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': 'demo'}}
        with self.assertRaisesRegex(RuntimeError, '4 violation'):
            self.scan('standard', FakeTools({'C-0013': 'failed'}, empty))

    @test_case('TC-PGT-004', 'An active exclusion covers its Kubescape control')
    def test_exclusion_covers_control(self):
        """Test that a chart-wide exclusion removes a failing control from the violations."""
        (self.chart / 'exceptions.yaml').write_text(
            'kubescape:\n  - name: x\n    owner: me\n    expires: 2999-01-01\n    request: TEST-1\n'
            '    posturePolicies:\n      - controlID: C-0013\n', encoding='utf-8')
        statuses = {control: 'passed' for control in controls_for('standard')['kubescape']}
        statuses['C-0013'] = 'failed'
        empty = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': 'demo'}}
        self.scan('standard', FakeTools(statuses, empty))

    @test_case('TC-PGT-006', 'A levelled chart that renders nothing fails')
    def test_empty_render_fails(self):
        """Test that an empty default render is a violation above basic."""
        with self.assertRaisesRegex(RuntimeError, 'violation'):
            self.scan('standard', FakeTools({}, {}))
        self.scan('basic', FakeTools({}, {}))

    @test_case('TC-PGT-007', 'A levelled chart with a scanner switched off, or a library one, is refused')
    def test_opt_out_is_refused(self):
        """Test that the scan refuses an opt-out, also for a library chart."""
        (self.chart / '.ciconfig').write_text('trivy: false\nkubescape: false\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'not allowed'):
            self.scan('standard', FakeTools({}))
        (self.chart / 'Chart.yaml').write_text(
            'name: demo\ntype: library\nannotations:\n  security-profile: high\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'not allowed'):
            SecurityPipeline(self.root, runner=FakeTools({})).scan_chart('demo')

    @test_case('TC-PGT-005', 'The values-files of .ciconfig are rendered and checked too')
    def test_values_files_are_checked(self):
        """Test that a workload that only a values file enables is checked."""
        (self.chart / '.ciconfig').write_text('values-files:\n  - charts/demo/full.yaml\n', encoding='utf-8')
        passed = {control: 'passed' for control in controls_for('standard')['kubescape']}
        tools = FakeTools(passed)
        with self.assertRaises(RuntimeError):
            self.scan('standard', tools)
        self.assertTrue(any('--values' in call for call in tools.calls))

    @test_case('TC-PGT-008', 'Logs, errors and the job summary show a level as number and name')
    def test_level_is_shown_with_number_and_name(self):
        """Test the level display for a chart that declares a number."""
        summary = self.root / 'summary.md'
        with mock.patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': str(summary)}), \
                self.assertLogs('helm_pipeline', 'INFO') as logs, \
                self.assertRaisesRegex(RuntimeError, re.escape('3 (high)')):
            self.scan('"3"', FakeTools({}))
        self.assertIn('demo: security level 3 (high)', '\n'.join(logs.output))
        self.assertIn('3 (high)', summary.read_text(encoding='utf-8'))

    @test_case('TC-PGT-009', 'Levelled charts render their crds and are also checked as an upgrade')
    def test_crds_and_upgrade_renders(self):
        """Test the helm options per level."""
        passed = {control: 'passed' for control in controls_for('standard')['kubescape']}
        tools = FakeTools(passed)
        with self.assertRaises(RuntimeError):
            self.scan('standard', tools)
        renders = [call for call in tools.calls if call[:2] == ['helm', 'template']]
        self.assertTrue(all('--include-crds' in call for call in renders))
        self.assertTrue(any('--is-upgrade' in call for call in renders))
        basic = FakeTools({})
        self.scan('basic', basic)
        self.assertFalse(any('--include-crds' in call for call in basic.calls))


if __name__ == '__main__':
    unittest.main()

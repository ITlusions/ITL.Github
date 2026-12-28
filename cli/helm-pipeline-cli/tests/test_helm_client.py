import subprocess
import tempfile
import unittest
from pathlib import Path

from helm_pipeline.charts.catalog import ChartCatalog
from helm_pipeline.charts.helm import HelmClient
from helm_pipeline.core.commands import CommandRunner
from case import test_case




class RecordingRunner:
    """Record executed commands and return the configured return codes in order."""

    def __init__(self, return_codes):
        """Store the return codes to hand out, one per command.

        Args:
            return_codes: Iterable of exit codes returned for successive commands.
        """
        self.return_codes = list(return_codes)
        self.calls = []

    def __call__(self, command, **_kwargs):
        """Record the command and return a completed process with the next exit code."""
        self.calls.append(command[:3])
        code = self.return_codes.pop(0) if self.return_codes else 0
        return subprocess.CompletedProcess(command, code, stdout='')


class HelmClientDependenciesTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.chart = self.root / 'charts' / 'example'
        self.chart.mkdir(parents=True)
        (self.chart / 'Chart.yaml').write_text('apiVersion: v2\nname: example\nversion: 0.1.0\n', encoding='utf-8')

    def client(self, return_codes):
        """Return a HelmClient whose commands are recorded instead of executed."""
        runner = RecordingRunner(return_codes)
        return HelmClient(CommandRunner(self.root, runner=runner), ChartCatalog(self.root)), runner

    @test_case('TC-HLM-001', 'A Chart.lock in sync with Chart.yaml is used directly with helm dependency build')
    def test_dependency_build_uses_lock_file_when_it_is_in_sync(self):
        """Test that a Chart.lock in sync with Chart.yaml is used directly with helm dependency build."""
        (self.chart / 'Chart.lock').write_text('dependencies: []\n', encoding='utf-8')
        client, runner = self.client([0])
        client.dependencies('charts/example')
        self.assertEqual(runner.calls, [['helm', 'dependency', 'build']])

    @test_case('TC-HLM-002', 'A Chart.lock out of sync with Chart.yaml is regenerated with helm dependency update instead of failing')
    def test_out_of_sync_lock_file_is_regenerated_with_dependency_update(self):
        """Test that a Chart.lock out of sync with Chart.yaml is regenerated with helm dependency update instead of failing."""
        (self.chart / 'Chart.lock').write_text('dependencies: []\n', encoding='utf-8')
        client, runner = self.client([1, 0])
        client.dependencies('charts/example')
        self.assertEqual(runner.calls, [['helm', 'dependency', 'build'], ['helm', 'dependency', 'update']])

    @test_case('TC-HLM-003', 'A chart without Chart.lock resolves its dependencies with helm dependency update')
    def test_missing_lock_file_falls_back_to_dependency_update(self):
        """Test that a chart without Chart.lock resolves its dependencies with helm dependency update."""
        client, runner = self.client([0])
        client.dependencies('charts/example')
        self.assertEqual(runner.calls, [['helm', 'dependency', 'update']])

    def write_dependencies(self, *urls):
        """Write a Chart.yaml with one dependency per repository URL."""
        entries = ''.join(f'- name: dep{i}\n  version: 1.0.0\n  repository: {url}\n' for i, url in enumerate(urls))
        (self.chart / 'Chart.yaml').write_text(
            'apiVersion: v2\nname: example\nversion: 0.1.0\ndependencies:\n' + entries, encoding='utf-8')

    @test_case('TC-HLM-004', 'A Helm repository that cannot be added is skipped and the other repositories are still added')
    def test_unreachable_repository_is_skipped(self):
        """Test that a failing helm repo add does not stop the remaining repositories."""
        self.write_dependencies('https://a.example.com', 'https://b.example.com')
        client, runner = self.client([1, 0])
        with self.assertLogs('helm_pipeline.charts.helm', 'WARNING'):
            client.add_repositories('charts/example')
        self.assertEqual(runner.calls, [['helm', 'repo', 'add']] * 2)

    @test_case('TC-HLM-005', 'Only http and https repositories are added, and each URL only once per client')
    def test_non_http_and_repeated_repositories_are_skipped(self):
        """Test that file, oci, and repeated repository URLs are not added."""
        self.write_dependencies('https://a.example.com', 'https://a.example.com', 'file://../base',
                                'oci://registry.example.com/charts', 'http://b.example.com')
        client, runner = self.client([])
        client.add_repositories('charts/example')
        client.add_repositories()
        self.assertEqual(runner.calls, [['helm', 'repo', 'add']] * 2)

    @test_case('TC-HLM-006', 'Building dependencies first registers the repositories from Chart.yaml in the given directory')
    def test_dependencies_registers_chart_repositories(self):
        """Test that dependencies adds the chart's repositories before resolving them."""
        self.write_dependencies('https://a.example.com')
        client, runner = self.client([])
        client.dependencies('charts/example', cwd=self.root)
        self.assertEqual(runner.calls, [['helm', 'repo', 'add'], ['helm', 'dependency', 'update']])


if __name__ == '__main__':
    unittest.main()

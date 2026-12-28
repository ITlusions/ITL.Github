"""Wrap the Helm CLI for chart commands: repositories, dependencies, linting, rendering, and packaging."""

import hashlib
import logging
from pathlib import Path

LOGGER = logging.getLogger(__name__)


class HelmClient:
    """Run Helm commands for charts and manage the Helm repositories they depend on."""

    def __init__(self, commands, catalog):
        """Store the command runner and the chart catalog.

        Args:
            commands: A CommandRunner instance.
            catalog: A ChartCatalog instance.
        """
        self.commands = commands
        self.catalog = catalog
        self.added_urls = set()

    def add_repositories(self, chart=None, cwd=None):
        """Register the http(s) repositories from Chart.yaml of one chart, or of all charts when none is given.

        A repository that cannot be added is skipped with a warning; the dependency build of its chart fails later.
        """
        if chart is None:
            for path in self.catalog.chart_paths():
                self.add_repositories(path, cwd=cwd)
            return
        metadata = self.catalog.metadata(Path(cwd or self.commands.root) / chart)
        for dependency in metadata.get('dependencies') or []:
            url = str(dependency.get('repository') or '')
            if not url.startswith(('http://', 'https://')) or url in self.added_urls:
                continue
            self.added_urls.add(url)
            name = f'repo-{hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]}'
            result = self.commands.run(['helm', 'repo', 'add', name, url, '--force-update'], check=False)
            if result.returncode != 0:
                LOGGER.warning('Helm repository %s could not be added and is skipped', url)

    def dependencies(self, chart, cwd=None):
        """Build chart dependencies from Chart.lock, re-resolving them when the lock file is missing or out of sync."""
        path = Path(chart)
        if not path.is_absolute():
            path = Path(cwd or self.commands.root) / path
        self.add_repositories(path)
        if not (path / 'Chart.lock').is_file():
            if self.catalog.metadata(path).get('dependencies'):
                LOGGER.warning('%s: Chart.lock is missing; dependencies are re-resolved', path.name)
            self.commands.run(['helm', 'dependency', 'update', chart], cwd=cwd)
            return
        
        result = self.commands.run(['helm', 'dependency', 'build', chart], cwd=cwd, check=False)
        if result.returncode != 0:
            LOGGER.warning('%s: Chart.lock is out of sync with Chart.yaml; regenerating it', path.name)
            self.commands.run(['helm', 'dependency', 'update', chart], cwd=cwd)

    def lint(self, chart, values=None):
        """Lint a chart, optionally with a values file."""
        command = ['helm', 'lint', chart]
        if values:
            command += ['--values', values]
        self.commands.run(command)

    def render(self, chart, values, cwd=None):
        """Return the manifests that Helm renders for a chart with the given values file."""
        return self.commands.run([
            'helm', 'template', 'test', chart, '--namespace', 'operators', '--values', values,
        ], cwd=cwd, capture=True).stdout

    def package(self, chart, destination):
        """Package a chart into the destination directory."""
        self.commands.run(['helm', 'package', chart, '--destination', destination])

    def push(self, package, registry):
        """Push a packaged chart to an OCI registry."""
        self.commands.run(['helm', 'push', package, f'oci://{registry}/charts'])

    def registry_login(self, registry, username, password):
        """Log in to an OCI registry, passing the password on standard input."""
        self.commands.run(
            ['helm', 'registry', 'login', registry, '-u', username, '--password-stdin'],
            input_text=password + '\n',
        )

    def show_chart(self, registry, name, version):
        """Return the result of looking up a chart version in a registry without raising on failure."""
        return self.commands.run([
            'helm', 'show', 'chart', f'oci://{registry}/charts/{name}', '--version', version,
        ], capture=True, check=False)

    def plugins_directory(self):
        """Return the Helm plugin directory reported by helm env."""
        plugins = self.commands.run(['helm', 'env', 'HELM_PLUGINS'], capture=True).stdout.strip()
        if not plugins:
            raise ValueError('Helm plugin directory is missing')
        return Path(plugins)

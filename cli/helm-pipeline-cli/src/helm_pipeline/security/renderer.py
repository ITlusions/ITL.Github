"""Render a chart with its default values into a manifest for the security scans."""

from pathlib import Path




class ChartRenderer:
    """Render charts with their default values into manifests under dist/render."""

    def __init__(self, commands, helm):
        """Store the command runner and the Helm client.

        Args:
            commands: A CommandRunner instance rooted at the repository.
            helm: A HelmClient instance.
        """
        self.commands = commands
        self.helm = helm

    def render(self, chart, include_crds=False):
        """Update dependencies, render the chart, and write the manifest.

        Args:
            chart: Chart path relative to the repository root, such as charts/name.
            include_crds: Also emit the files of the crds directories, which helm installs as they are.

        Returns:
            Path to the rendered manifest.
        """
        self.helm.add_repositories()
        self.helm.dependencies(chart)
        return self.template(chart, Path(chart).name, ['--include-crds'] if include_crds else [])

    def render_variant(self, chart, variant, values=(), upgrade=False):
        """Render an already prepared chart, with its crds, in another way and write the manifest.

        Args:
            chart: Chart path relative to the repository root.
            variant: Name that distinguishes the manifest file.
            values: Values file paths relative to the repository root.
            upgrade: Render as a helm upgrade instead of an install.
        """
        options = ['--include-crds']
        if upgrade:
            options.append('--is-upgrade')
        for path in values:
            options += ['--values', path]
        return self.template(chart, f'{Path(chart).name}-{variant}', options)

    def template(self, chart, file_name, options):
        """Run helm template with the given options and write the output under dist/render."""
        rendered = self.commands.run(['helm', 'template', Path(chart).name, chart, *options], capture=True).stdout
        manifest = self.commands.root / 'dist' / 'render' / f'{file_name}.yaml'
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(rendered, encoding='utf-8')
        return manifest

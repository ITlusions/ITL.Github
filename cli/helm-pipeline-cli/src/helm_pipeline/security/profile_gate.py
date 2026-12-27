"""Fail a chart scan that does not meet the security level of the chart."""

import logging
from pathlib import Path

import yaml

from helm_pipeline.security.profile_checks import ProfileChecker
from helm_pipeline.security.profiles import SecurityProfiles, at_least, controls_for, display
from helm_pipeline.security.scanner_checks import ExemptControls, scanner_problems

LOGGER = logging.getLogger(__name__)


class ProfileGate:
    """Apply the effective security level of a chart to its rendered manifests and scan reports."""

    def __init__(self, root, config, renderer, exceptions, github):
        """Store the collaborators of the level checks.

        Args:
            root: Repository root that contains the charts directory.
            config: A ChartConfig instance, used to read the chart's values-files.
            renderer: A ChartRenderer instance.
            exceptions: A ChartExceptions instance.
            github: A GitHubFiles instance.
        """
        self.root = Path(root)
        self.config = config
        self.renderer = renderer
        self.exceptions = exceptions
        self.github = github

    def level(self, chart):
        """Return the effective security level of a chart path such as charts/name."""
        return SecurityProfiles(self.root).effective(self.root / chart)

    def announce(self, chart, level):
        """Log the level of a chart and add it to the job summary."""
        name = Path(chart).name
        LOGGER.info('%s: security level %s', name, display(level))
        self.github.append_table(f'Security level: {name}', ['Chart', 'Level'], [(name, display(level))])

    def lowering_problems(self, chart):
        """Return the problem of a change that lowers the level of a chart, as a list."""
        problem = SecurityProfiles(self.root).lowering(self.root / chart)
        return [problem] if problem else []

    def renders(self, chart, manifest):
        """Yield the manifests to check: the default render, then as an upgrade and with the values-files."""
        yield manifest
        yield self.renderer.render_variant(chart, 'upgrade', upgrade=True)
        values = self.config.load(chart).get('values-files') or []
        if values:
            yield self.renderer.render_variant(chart, 'values', values=values)
            yield self.renderer.render_variant(chart, 'values-upgrade', values=values, upgrade=True)

    def manifest_problems(self, level, chart, manifest):
        """Return the problems of every render of a chart.

        Args:
            level: Effective security level.
            chart: Chart path relative to the repository root.
            manifest: Path to the manifest rendered with the default values.
        """
        if not at_least(level, 'standard'):
            return []
        checker = ProfileChecker(SecurityProfiles(self.root).spiffe_prefix)
        problems = []
        for index, path in enumerate(self.renders(chart, manifest)):
            documents = [doc for doc in yaml.safe_load_all(Path(path).read_text(encoding='utf-8')) if doc]
            if index == 0 and not documents:
                problems.append('the chart renders no resources with its default values, so it cannot be verified')
            problems += [item for item in checker.problems(level, documents) if item not in problems]
        return problems

    def scanner_problems(self, level, chart, output):
        """Return the problems of the chart's scan reports against the controls of the level."""
        if not at_least(level, 'standard'):
            return []
        exempt = ExemptControls(self.exceptions, Path(chart).name)
        required = set(controls_for(level)['kubescape'])
        for control in sorted(required & (exempt.controls | set(exempt.resources))):
            LOGGER.warning('%s: required control %s is (partly) covered by an exclusion', Path(chart).name, control)
        return scanner_problems(level, output, exempt)

    def report(self, chart, level, problems):
        """Log each problem as an error and add the problems to the job summary."""
        if not problems:
            return
        name = Path(chart).name
        for problem in problems:
            LOGGER.error('%s: security level %s: %s', name, display(level), problem)
        self.github.append_table(f'Security level {display(level)} violations: {name}', ['Violation'], [(item,) for item in problems])

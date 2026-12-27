"""Security levels per chart: the admin minimum, the level a chart declares, and the controls each level requires."""

from importlib import resources
from pathlib import Path

import yaml

from helm_pipeline.security.base_ref import BaseRef

PROFILE_FILE = 'security/security-profiles.yaml'
ANNOTATION = 'security-profile'
# Ascending: every level includes the controls of the levels before it.
LEVELS = ('basic', 'standard', 'high', 'ai-act')
PROFILE_KEYS = frozenset({'default', 'minimum', 'annotation', 'spiffe-prefix'})


def at(mapping, *path):
    """Return the value at a nested key path, or None when a key is missing."""
    for key in path:
        if not isinstance(mapping, dict):
            return None
        mapping = mapping.get(key)
    return mapping


def level_of(value, source):
    """Return the value when it names a known security level, else raise a ValueError that names its source."""
    if value not in LEVELS:
        raise ValueError(f'{source}: unknown security level {value!r}, use one of {", ".join(LEVELS)}')
    return value


def at_least(level, floor):
    """Return whether a level is the floor level or higher."""
    return LEVELS.index(level) >= LEVELS.index(floor)


def controls_for(level):
    """Return the scanner controls a level requires, including those of the levels below it."""
    text = resources.files('helm_pipeline').joinpath('config.yaml').read_text(encoding='utf-8')
    levels = yaml.safe_load(text)['profile_controls']['levels']
    required = {'kubescape': (), 'trivy': ()}
    for name in LEVELS[:LEVELS.index(level) + 1]:
        for scanner, controls in levels[name].items():
            required[scanner] += tuple(controls)
    return required


class AdminFile:
    """One version of the admin profile file, validated as a whole."""

    def __init__(self, text, source):
        """Parse and validate the YAML text of the admin file; None stands for an absent file.

        Raises:
            ValueError: When the text has unknown keys, unknown levels or values of the wrong type.
        """
        config = (yaml.safe_load(text) if text else None) or {}
        if not isinstance(config, dict) or set(config) - PROFILE_KEYS:
            raise ValueError(f'{source}: supported keys are {", ".join(sorted(PROFILE_KEYS))}')
        minimum = config.get('minimum') or {}
        if not isinstance(minimum, dict):
            raise ValueError(f'{source}: minimum must map chart names to levels')
        self.default = level_of(config.get('default', 'basic'), source)
        self.minimum = {chart: level_of(value, source) for chart, value in minimum.items()}
        for key in ('annotation', 'spiffe-prefix'):
            if key in config and not (isinstance(config[key], str) and config[key]):
                raise ValueError(f'{source}: {key} must be a non-empty string')
        self.annotation = config.get('annotation')
        self.spiffe_prefix = config.get('spiffe-prefix')

    def level_for(self, chart):
        """Return the minimum of a chart, or the default when the file names none."""
        return self.minimum.get(chart, self.default)


class SecurityProfiles:
    """Resolve the effective security level of a chart from the admin file and the chart's own annotation.

    The admin file is read from the checkout and, when there is one, from the base revision. The stricter
    minimum wins, so a branch can raise a level but not lower it.
    """

    def __init__(self, repository, base=None):
        """Read the versions of the admin file; without any every chart gets the basic level.

        Args:
            repository: Repository root.
            base: A BaseRef instance; resolved from the environment when omitted.

        Raises:
            ValueError: When a version of the file is invalid.
            RuntimeError: When the file exists in the base revision but cannot be read.
        """
        base = BaseRef(repository) if base is None else base
        path = Path(repository) / PROFILE_FILE
        head = AdminFile(path.read_text(encoding='utf-8') if path.is_file() else None, PROFILE_FILE)
        approved = AdminFile(base.read(PROFILE_FILE), f'{base.name}:{PROFILE_FILE}')
        # The base revision comes first: its settings take precedence.
        self.files = (approved, head)
        self.spiffe_prefix = approved.spiffe_prefix or head.spiffe_prefix
        self.annotations = {ANNOTATION} | {item.annotation for item in self.files if item.annotation}

    def minimum(self, chart):
        """Return the admin minimum of a chart."""
        return max((item.level_for(chart) for item in self.files), key=LEVELS.index)

    def declared(self, chart_dir):
        """Return the highest level in the chart's annotations, or None when the chart declares none."""
        path = Path(chart_dir) / 'Chart.yaml'
        if not path.is_file():
            return None
        annotations = at(yaml.safe_load(path.read_text(encoding='utf-8')), 'annotations') or {}
        levels = [level_of(annotations[key], f'{chart_dir}/Chart.yaml')
                  for key in sorted(self.annotations) if key in annotations]
        return max(levels, key=LEVELS.index) if levels else None

    def effective(self, chart_dir):
        """Return the higher of the admin minimum and the declared level; a lower declared level has no effect."""
        chart_dir = Path(chart_dir)
        minimum = self.minimum(chart_dir.name)
        declared = self.declared(chart_dir)
        return minimum if declared is None else max(minimum, declared, key=LEVELS.index)

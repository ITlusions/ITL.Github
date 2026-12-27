"""Security levels per chart: the admin minimum, the level a chart declares, and the controls each level requires."""

import re
from importlib import resources
from pathlib import Path

import yaml

from helm_pipeline.security.base_ref import BaseRef

PROFILE_FILE = 'security/security-profiles.yaml'
ANNOTATION = 'security-profile'
# The one mapping of level numbers to names. Ascending: a level includes the controls of the levels before it.
LEVEL_NUMBERS = {1: 'basic', 2: 'standard', 3: 'high', 4: 'high+ai'}
# Names are the canonical form; numbers are only accepted on input and shown next to the name.
LEVELS = tuple(LEVEL_NUMBERS.values())
PROFILE_KEYS = frozenset({'default', 'minimum', 'annotation', 'spiffe-prefix'})


def at(mapping, *path):
    """Return the value at a nested key path, or None when a key is missing."""
    for key in path:
        if not isinstance(mapping, dict):
            return None
        mapping = mapping.get(key)
    return mapping


class LevelLoader(yaml.SafeLoader):
    """Safe YAML loader that leaves integers in any other spelling than plain decimal, such as 03, as text."""


def construct_plain_int(loader, node):
    """Return an int for plain decimal notation, else the scalar as written so that it is rejected as a level."""
    return int(node.value) if re.fullmatch(r'0|-?[1-9][0-9]*', node.value) else node.value


LevelLoader.add_constructor('tag:yaml.org,2002:int', construct_plain_int)


def load_yaml(text):
    """Parse YAML that holds security levels."""
    return yaml.load(text, Loader=LevelLoader)


def level_of(value, source):
    """Return the level name for a level name or number.

    Args:
        value: A name, or a number as an int or as its exact decimal string.
        source: Where the value was read, for the error message.

    Raises:
        ValueError: For every other value, including booleans, floats and padded numbers.
    """
    for number, name in LEVEL_NUMBERS.items():
        # type() rather than isinstance(): True is an int and 3.0 equals 3.
        if value == name or value == str(number) or (type(value) is int and value == number):
            return name
    choices = ', '.join(f'{number}={name}' for number, name in LEVEL_NUMBERS.items())
    raise ValueError(f'{source}: unknown security level {value!r}, use a number or name: {choices}')


def display(level):
    """Return a level name with its number, such as 3 (high), for logs and summaries."""
    return f'{LEVELS.index(level) + 1} ({level})'


def at_least(level, floor):
    """Return whether a level is the floor level or higher."""
    return LEVELS.index(level) >= LEVELS.index(floor)


def highest(*levels):
    """Return the highest of the given levels."""
    return max(levels, key=LEVELS.index)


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
        config = load_yaml(text) if text else None
        config = {} if config is None else config
        if not isinstance(config, dict) or set(config) - PROFILE_KEYS:
            raise ValueError(f'{source}: supported keys are {", ".join(sorted(PROFILE_KEYS))}')
        minimum = config.get('minimum')
        minimum = {} if minimum is None else minimum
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
    """Resolve the security level of a chart from the admin file and the chart's Chart.yaml.

    Both are read from the checkout and, when there is one, from the base revision. The stricter level wins,
    so a change cannot lower the level that judges it, and lowering() reports a change that would lower it
    once merged.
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
        self.repository = Path(repository)
        self.base = BaseRef(repository) if base is None else base
        path = self.repository / PROFILE_FILE
        self.head = AdminFile(path.read_text(encoding='utf-8') if path.is_file() else None, PROFILE_FILE)
        self.approved = AdminFile(self.base.read(PROFILE_FILE), f'{self.base.name}:{PROFILE_FILE}')
        self.spiffe_prefix = self.approved.spiffe_prefix or self.head.spiffe_prefix
        self.annotations = {ANNOTATION} | {item.annotation for item in (self.approved, self.head) if item.annotation}

    def minimum(self, chart):
        """Return the admin minimum of a chart."""
        return highest(self.approved.level_for(chart), self.head.level_for(chart))

    def annotated(self, metadata, source):
        """Return the highest level in the annotations of parsed Chart.yaml content, or basic without one."""
        annotations = at(metadata, 'annotations') or {}
        return highest('basic', *(level_of(annotations[key], source)
                                  for key in sorted(self.annotations) if key in annotations))

    def head_metadata(self, name):
        """Return the parsed Chart.yaml of a chart in the checkout, or None when it has none."""
        path = self.repository / 'charts' / name / 'Chart.yaml'
        return load_yaml(path.read_text(encoding='utf-8')) if path.is_file() else None

    def base_metadata(self, name):
        """Return the parsed Chart.yaml of a chart in the base revision, or None when it has none."""
        text = self.base.read(f'charts/{name}/Chart.yaml')
        return None if text is None else load_yaml(text)

    def declared(self, name):
        """Return the level of the chart's own annotation in the checkout."""
        return self.annotated(self.head_metadata(name), f'charts/{name}/Chart.yaml')

    def earlier(self, name):
        """Return the level that the chart's content had in the base revision.

        That is the annotation of the same directory. A new directory, or one that now holds a chart with
        another name, can be a renamed chart, so it also takes over the level of every chart that is gone
        from its directory since the base revision.
        """
        before = self.base_metadata(name)
        level = 'basic' if before is None else self.annotated(before, f'{self.base.name}:charts/{name}/Chart.yaml')
        current = self.head_metadata(name)
        if current is None or (before is not None and at(before, 'name') == at(current, 'name')):
            return level
        for other in self.base.chart_names():
            gone = None if other == name else self.base_metadata(other)
            if gone is None or at(self.head_metadata(other), 'name') == at(gone, 'name'):
                continue
            annotated = self.annotated(gone, f'{self.base.name}:charts/{other}/Chart.yaml')
            level = highest(level, self.minimum(other), annotated)
        return level

    def effective(self, chart_dir):
        """Return the level a chart is held to: the highest of minimum, annotation and earlier level."""
        name = Path(chart_dir).name
        return highest(self.minimum(name), self.declared(name), self.earlier(name))

    def lowering(self, chart_dir):
        """Return the problem of a change that would leave a chart below its earlier level, or None.

        An administrator authorises a lower level by naming the chart under minimum in the admin file.
        """
        name = Path(chart_dir).name
        if name in self.head.minimum:
            return None
        before = self.earlier(name)
        after = highest(self.head.level_for(name), self.declared(name))
        if at_least(after, before):
            return None
        return (f'this change lowers the security level from {display(before)} to {display(after)}; '
                f'restore it, or have an administrator set minimum.{name} in {PROFILE_FILE}')

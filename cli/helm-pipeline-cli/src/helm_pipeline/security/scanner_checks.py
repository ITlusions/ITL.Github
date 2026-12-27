"""Check the Kubescape and Trivy reports of a chart against the controls its security level requires."""

import json
import re
from pathlib import Path

from helm_pipeline.security.kubescape_report import KubescapeReport
from helm_pipeline.security.profiles import controls_for

KUBESCAPE_REPORT = 'kubescape.json'
TRIVY_REPORT = 'config.json'
RESOURCE_ID = re.compile(r'api=[^/]*/[^/]+/(?P<namespace>[^/]*)/(?P<kind>[^/]+)/(?P<name>[^/]+)$')


def resource_key(resource_id):
    """Return (kind, name, namespace) of a Kubescape resource ID, or None when it names no resource."""
    match = RESOURCE_ID.search(resource_id)
    return (match.group('kind'), match.group('name'), match.group('namespace')) if match else None


def describe(resource_id):
    """Return a short form of a Kubescape resource ID for the problem messages."""
    key = resource_key(resource_id)
    if key is None:
        return resource_id
    kind, name, namespace = key
    return f'{kind}/{name} in {namespace}' if namespace else f'{kind}/{name}'


class ExemptControls:
    """The required controls that the active exclusions of a chart cover."""

    def __init__(self, exceptions, chart):
        """Read the active exclusions of a chart.

        Args:
            exceptions: A ChartExceptions instance, which verifies signatures when configured to.
            chart: Chart name.
        """
        self.controls = set()
        self.resources = {}
        for entry in exceptions.applied_kubescape(chart):
            designators = [item.get('attributes') or {} for item in entry.get('resources') or []]
            keys = {(item.get('kind'), item.get('name'), item.get('namespace') or '') for item in designators}
            for policy in entry.get('posturePolicies') or []:
                if keys:
                    self.resources.setdefault(policy.get('controlID'), set()).update(keys)
                else:
                    self.controls.add(policy.get('controlID'))
        for entries in exceptions.applied_trivy(chart).values():
            self.controls |= {entry.get('id') for entry in entries}


def failing_resource_ids(path, control):
    """Return the resource IDs that fail one Kubescape control in the report."""
    report = json.loads(Path(path).read_text(encoding='utf-8'))
    ids = []
    for result in report.get('results') or []:
        for finding in result.get('controls') or []:
            status = finding.get('status') or {}
            status = status.get('status') if isinstance(status, dict) else status
            if finding.get('controlID') == control and status == 'failed':
                ids.append(result.get('resourceID', ''))
    return ids


def trivy_failing_ids(path):
    """Return the misconfiguration IDs in a Trivy config report."""
    report = json.loads(Path(path).read_text(encoding='utf-8'))
    return {finding.get('ID') for result in report.get('Results') or []
            for finding in result.get('Misconfigurations') or []}


def kubescape_problems(required, output, exempt):
    """Return one problem per required Kubescape control that fails outside its exclusions or was not evaluated."""
    report = KubescapeReport(output / KUBESCAPE_REPORT)
    if not report.path.is_file():
        return [f'no Kubescape report in {output}']
    failing = {control['id'] for control in report.failing_controls()}
    evaluated = report.control_ids()
    problems = []
    for control in required:
        if control in exempt.controls:
            continue
        if control in failing:
            ids = failing_resource_ids(report.path, control)
            allowed = exempt.resources.get(control, set())
            uncovered = sorted(describe(item) for item in ids if resource_key(item) not in allowed)
            if not ids:
                problems.append(f'Kubescape {control} fails')
            elif uncovered:
                problems.append(f'Kubescape {control} fails on {", ".join(uncovered)}')
        elif control not in evaluated:
            problems.append(f'Kubescape {control} was not evaluated')
    return problems


def scanner_problems(level, output, exempt):
    """Return the problems of the scanner reports against the controls of a level.

    Args:
        level: Effective security level.
        output: Report directory of the chart.
        exempt: An ExemptControls instance.
    """
    output = Path(output)
    required = controls_for(level)
    problems = []
    if required['kubescape']:
        problems += kubescape_problems(required['kubescape'], output, exempt)
    if required['trivy']:
        if not (output / TRIVY_REPORT).is_file():
            problems.append(f'no Trivy report in {output}')
        else:
            found = trivy_failing_ids(output / TRIVY_REPORT)
            problems += [f'Trivy {rule} fails' for rule in required['trivy']
                         if rule in found and rule not in exempt.controls]
    return problems

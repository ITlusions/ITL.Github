import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helm_pipeline.charts.pipeline import ChartPipeline
from helm_pipeline.security.profile_checks import ProfileChecker
from helm_pipeline.security.profiles import SecurityProfiles, controls_for, display, level_of
from case import test_case


DEFAULT_DENY = {'kind': 'NetworkPolicy', 'metadata': {'name': 'deny'},
                'spec': {'podSelector': {}, 'policyTypes': ['Ingress', 'Egress']}}


def compliant_deployment():
    return {
        'kind': 'Deployment',
        'metadata': {'name': 'app'},
        'spec': {'template': {'spec': {
            'automountServiceAccountToken': False,
            'securityContext': {'runAsNonRoot': True, 'seccompProfile': {'type': 'RuntimeDefault'}},
            'containers': [{
                'name': 'app',
                'securityContext': {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True,
                                    'capabilities': {'drop': ['ALL']}},
                'resources': {'limits': {'cpu': '100m', 'memory': '64Mi'}},
                'readinessProbe': {'httpGet': {'path': '/', 'port': 8080}},
            }],
        }}},
    }


def ai_act_deployment(risk_class='limited', kill_switch=True, spiffe='spiffe://example.org/ai/test'):
    workload = compliant_deployment()
    workload['metadata']['labels'] = {'ai-act.risk-class': risk_class, 'ai-act.system-id': 'AIS-TEST'}
    annotations = {'ai-act.approved-by': 'reviewer@example.org', 'ai-act.approval-ticket': 'TEST-1',
                   'ai-act.disclosure-url': 'https://example.org/ai'}
    if kill_switch:
        annotations['ai-act.kill-switch-endpoint'] = 'https://example.org/halt'
    workload['metadata']['annotations'] = annotations
    workload['spec']['template']['metadata'] = {'annotations': {'spiffe.io/spiffe-id': spiffe}}
    return workload


def write_chart(repository, name, level=None, ciconfig=None):
    chart = repository / 'charts' / name
    chart.mkdir(parents=True)
    annotations = f'annotations:\n  security-profile: {level}\n' if level else ''
    (chart / 'Chart.yaml').write_text(f'apiVersion: v2\nname: {name}\nversion: 1.0.0\n{annotations}', encoding='utf-8')
    if ciconfig:
        (chart / '.ciconfig').write_text(ciconfig, encoding='utf-8')
    return chart


def write_profiles(repository, text):
    (repository / 'security').mkdir(exist_ok=True)
    (repository / 'security' / 'security-profiles.yaml').write_text(text, encoding='utf-8')


class ProfileTest(unittest.TestCase):
    """Behavioral tests for the security levels of charts."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    @test_case('TC-PRF-001', 'A compliant workload meets the standard level and an unhardened one does not')
    def test_standard_flags_an_unhardened_container(self):
        """Test that a hardened workload meets the standard level and an unhardened one is reported."""
        self.assertEqual(ProfileChecker().problems('standard', [compliant_deployment()]), [])
        bare = {'kind': 'Deployment', 'metadata': {'name': 'bare'},
                'spec': {'template': {'spec': {'containers': [{'name': 'bare'}]}}}}
        self.assertEqual(len(ProfileChecker().problems('standard', [bare])), 6)
        self.assertEqual(ProfileChecker().problems('basic', [bare]), [])

    @test_case('TC-PRF-002', 'The high level requires a default-deny NetworkPolicy')
    def test_high_requires_a_default_deny_policy(self):
        """Test that the high level reports a missing default-deny NetworkPolicy and accepts one."""
        without = ProfileChecker().problems('high', [compliant_deployment()])
        self.assertTrue(any('default-deny' in problem for problem in without))
        self.assertEqual(ProfileChecker().problems('high', [compliant_deployment(), DEFAULT_DENY]), [])

    @test_case('TC-PRF-003', 'A chart can raise its level above the admin minimum but never lower it')
    def test_effective_level_is_the_higher_of_admin_minimum_and_declared(self):
        """Test that the effective level is the higher of the admin minimum and the declared level."""
        write_profiles(self.root, 'default: basic\nminimum:\n  locked: high\n')
        profiles = SecurityProfiles(self.root)
        self.assertEqual(profiles.effective(write_chart(self.root, 'locked', 'basic')), 'high')
        self.assertEqual(profiles.effective(write_chart(self.root, 'raised', 'high+ai')), 'high+ai')
        self.assertEqual(profiles.effective(write_chart(self.root, 'plain')), 'basic')

    @test_case('TC-PRF-004', 'An unknown level or a misspelled admin key is rejected')
    def test_unknown_level_and_key_are_rejected(self):
        """Test that an unknown level and a misspelled admin key raise a ValueError."""
        with self.assertRaises(ValueError):
            SecurityProfiles(self.root).effective(write_chart(self.root, 'typo', 'extreme'))
        write_profiles(self.root, 'minimums: {}\n')
        with self.assertRaises(ValueError):
            SecurityProfiles(self.root)

    @test_case('TC-PRF-005', 'The high+ai level adds the EU AI Act controls to those of high')
    def test_ai_act_flags_a_workload_missing_the_ai_act_controls(self):
        """Test that high+ai reports the high problems plus every missing AI Act control."""
        problems = '\n'.join(ProfileChecker().problems('high+ai', [compliant_deployment()]))
        for expected in ('default-deny', 'ai-act.risk-class', 'ai-act.system-id', 'ai-act.approved-by',
                         'ai-act.approval-ticket', 'ai-act.disclosure-url', 'spiffe.io/spiffe-id'):
            self.assertIn(expected, problems)
        self.assertNotIn('kill-switch', problems)
        self.assertEqual(ProfileChecker().problems('high+ai', [ai_act_deployment(), DEFAULT_DENY]), [])

    @test_case('TC-PRF-006', 'The kill switch is required only for risk class high and unknown classes are rejected')
    def test_ai_act_kill_switch_and_risk_class(self):
        """Test the kill-switch condition and the accepted risk classes."""
        checker = ProfileChecker()
        self.assertEqual(checker.problems('high+ai', [ai_act_deployment(kill_switch=False), DEFAULT_DENY]), [])
        high_risk = checker.problems('high+ai', [ai_act_deployment('high', kill_switch=False), DEFAULT_DENY])
        self.assertTrue(any('kill-switch-endpoint' in problem for problem in high_risk))
        unknown = checker.problems('high+ai', [ai_act_deployment('severe'), DEFAULT_DENY])
        self.assertTrue(any('ai-act.risk-class' in problem for problem in unknown))

    @test_case('TC-PRF-007', 'Any SPIFFE trust domain is accepted unless the admin pins a prefix')
    def test_spiffe_prefix(self):
        """Test the SPIFFE ID rule with and without a pinned prefix."""
        workload = [ai_act_deployment(), DEFAULT_DENY]
        self.assertEqual(ProfileChecker().problems('high+ai', workload), [])
        self.assertTrue(ProfileChecker('spiffe://other.org/ai/').problems('high+ai', workload))
        wrong_path = [ai_act_deployment(spiffe='spiffe://example.org/web/x'), DEFAULT_DENY]
        self.assertTrue(ProfileChecker().problems('high+ai', wrong_path))

    @test_case('TC-PRF-008', 'Each level requires the scanner controls of the levels below it')
    def test_controls_accumulate(self):
        """Test that the scanner controls accumulate over the levels."""
        self.assertEqual(controls_for('basic'), {'kubescape': (), 'trivy': ()})
        self.assertEqual(controls_for('standard')['kubescape'], ('C-0013', 'C-0211', 'C-0270', 'C-0050'))
        self.assertEqual(len(controls_for('high+ai')['kubescape']), 8)

    @test_case('TC-PRF-009', 'A scanner switched off in .ciconfig is refused at standard or higher')
    def test_ciconfig_cannot_disable_scanners(self):
        """Test that scanner switches in .ciconfig are ignored at standard and higher."""
        off = 'trivy: false\nkubescape: false\n'
        write_profiles(self.root, 'minimum:\n  locked: standard\n')
        write_chart(self.root, 'locked', ciconfig=off)
        write_chart(self.root, 'raised', 'high', ciconfig=off)
        write_chart(self.root, 'free', ciconfig=off)
        config = ChartPipeline(self.root).config
        for scanner in ('trivy', 'kubescape'):
            for name in ('locked', 'raised'):
                with self.assertRaisesRegex(ValueError, 'not allowed'):
                    config.scanner_enabled(f'charts/{name}', scanner)
            self.assertFalse(config.scanner_enabled('charts/free', scanner))
        self.assertTrue(config.security_enabled('charts/locked'))
        self.assertFalse(config.security_enabled('charts/free'))

    @test_case('TC-PRF-010', 'Changing the admin file selects every chart with a raised minimum')
    def test_profile_file_change_selects_enforced_charts(self):
        """Test that a change to the admin file selects the charts it enforces."""
        write_profiles(self.root, 'minimum:\n  locked: high\n')
        write_chart(self.root, 'locked')
        write_chart(self.root, 'free')
        output = self.root / 'output.txt'
        detector = ChartPipeline(self.root).changes
        with mock.patch.dict(os.environ, {'GITHUB_OUTPUT': str(output)}), \
                mock.patch.object(detector, 'diff_paths',
                                  side_effect=lambda base, develop=None, pathspec=None:
                                  set() if pathspec else {'security/security-profiles.yaml'}):
            detector.write_changed('base')
        self.assertIn('affected=["charts/locked"]\n', output.read_text(encoding='utf-8'))

    @test_case('TC-PRF-011', 'Init containers, Jobs, CronJobs, Pods and List items are checked, batch without probes')
    def test_every_pod_kind_is_checked(self):
        """Test that every kind with a pod template is held to the level."""
        pod = {'containers': [{'name': 'x'}]}
        job = {'kind': 'Job', 'metadata': {'name': 'j'}, 'spec': {'template': {'spec': pod}}}
        cron = {'kind': 'CronJob', 'metadata': {'name': 'c'},
                'spec': {'jobTemplate': {'spec': {'template': {'spec': pod}}}}}
        bare = {'kind': 'Pod', 'metadata': {'name': 'p'}, 'spec': pod}
        for document, count in ((job, 5), (cron, 5), (bare, 6), ({'kind': 'List', 'items': [job]}, 5)):
            self.assertEqual(len(ProfileChecker().problems('standard', [document])), count)
        workload = compliant_deployment()
        workload['spec']['template']['spec']['initContainers'] = [{'name': 'init'}]
        self.assertEqual(len(ProfileChecker().problems('standard', [workload])), 4)

    @test_case('TC-PRF-012', 'The admin can name an extra annotation key and every version of the file is validated')
    def test_configurable_annotation(self):
        """Test the configurable annotation key and the validation of unused entries."""
        write_profiles(self.root, 'annotation: example.org/level\n')
        chart = write_chart(self.root, 'demo')
        (chart / 'Chart.yaml').write_text('name: demo\nannotations:\n  example.org/level: high\n', encoding='utf-8')
        self.assertEqual(SecurityProfiles(self.root).effective(chart), 'high')
        write_profiles(self.root, 'minimum:\n  other: extreme\n')
        with self.assertRaises(ValueError):
            SecurityProfiles(self.root)

    @test_case('TC-PRF-013', 'A level number means the same as its name in the admin file and in the annotation')
    def test_level_numbers_are_accepted(self):
        """Test that numbers, as int or string, resolve to the level names and are shown with both."""
        for number, name in enumerate(('basic', 'standard', 'high', 'high+ai'), start=1):
            for value in (number, str(number), name):
                self.assertEqual(level_of(value, 'test'), name)
            self.assertEqual(display(name), f'{number} ({name})')
        write_profiles(self.root, 'default: 2\nminimum:\n  number: 3\n  text: "4"\n')
        profiles = SecurityProfiles(self.root)
        self.assertEqual(profiles.effective(write_chart(self.root, 'number')), 'high')
        self.assertEqual(profiles.effective(write_chart(self.root, 'text', '"1"')), 'high+ai')
        self.assertEqual(profiles.effective(write_chart(self.root, 'raised', '"3"')), 'high')
        self.assertEqual(profiles.effective(write_chart(self.root, 'unquoted', 4)), 'high+ai')
        self.assertEqual(profiles.effective(write_chart(self.root, 'plain')), 'standard')

    @test_case('TC-PRF-014', 'Any other level value is rejected, including booleans, floats and padded numbers')
    def test_other_level_values_are_rejected(self):
        """Test that out-of-range, mistyped and non-canonical values fail closed."""
        for value in (0, 5, True, False, 3.0, None, [3], '0', '5', '03', ' 3', '3.0', 'High', 'three', 'ai-act'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                level_of(value, 'test')
        for index, written in enumerate(('0', '5', 'true', '3.0', '03', "'03'", '0x3', '+3', 'three', 'null', 'ai-act', '')):
            with self.subTest(written=written):
                for text in (f'default: {written}\n', f'minimum:\n  demo: {written}\n'):
                    write_profiles(self.root, text)
                    with self.assertRaises(ValueError):
                        SecurityProfiles(self.root)
                write_profiles(self.root, '')
                chart = write_chart(self.root, f'bad{index}')
                (chart / 'Chart.yaml').write_text(f'annotations:\n  security-profile: {written}\n', encoding='utf-8')
                with self.assertRaises(ValueError):
                    SecurityProfiles(self.root).effective(chart)

    @test_case('TC-PRF-015', 'A container cannot override the pod seccomp profile or non-root setting')
    def test_container_overrides(self):
        """Test that container level settings are checked, also on init containers."""
        for key in ('containers', 'initContainers'):
            workload = compliant_deployment()
            spec = workload['spec']['template']['spec']
            container = dict(spec['containers'][0], name='loose')
            container['securityContext'] = dict(container['securityContext'],
                                                seccompProfile={'type': 'Unconfined'}, runAsNonRoot=False)
            spec[key] = spec.get(key, []) + [container]
            problems = ProfileChecker().problems('high', [workload, DEFAULT_DENY])
            self.assertEqual(len(problems), 2, problems)

    @test_case('TC-PRF-016', 'A NetworkPolicy that allows everything fails next to a default-deny policy')
    def test_allow_all_policy(self):
        """Test allow-all rules and that limited rules stay accepted."""
        def check(spec):
            policy = {'kind': 'NetworkPolicy', 'metadata': {'name': 'extra'}, 'spec': spec}
            return ProfileChecker().problems('high', [compliant_deployment(), DEFAULT_DENY, policy])
        for spec in ({'ingress': [{}]}, {'egress': [{'to': []}]}, {'ingress': [{'from': [{'namespaceSelector': {}}]}]},
                     {'egress': [{'to': [{'ipBlock': {'cidr': '0.0.0.0/0'}}]}]}):
            self.assertTrue(check(spec), spec)
        for spec in ({'egress': [{'ports': [{'port': 53}]}]}, {'ingress': [{'from': [{'podSelector': {}}]}]}):
            self.assertEqual(check(spec), [], spec)


if __name__ == '__main__':
    unittest.main()

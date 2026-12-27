"""Check rendered manifests against the controls of a security level."""

import re

from helm_pipeline.security.profiles import at, at_least

# Path to the pod template of each kind; a Pod is its own template.
POD_TEMPLATES = {
    'Deployment': ('spec', 'template'),
    'StatefulSet': ('spec', 'template'),
    'DaemonSet': ('spec', 'template'),
    'ReplicaSet': ('spec', 'template'),
    'ReplicationController': ('spec', 'template'),
    'Job': ('spec', 'template'),
    'CronJob': ('spec', 'jobTemplate', 'spec', 'template'),
    'Pod': (),
}
# Kinds that run to completion, for which a readiness probe has no meaning.
BATCH_KINDS = ('Job', 'CronJob')
RISK_CLASSES = ('unacceptable', 'high', 'limited', 'minimal')
SPIFFE_ANNOTATION = 'spiffe.io/spiffe-id'
# Any trust domain; the workload path starts with /ai/.
SPIFFE_PATTERN = re.compile(r'spiffe://[^/]+/ai/.+')


def label(document):
    """Return the kind and name of a rendered document, for the problem messages."""
    return f"{document['kind']}/{at(document, 'metadata', 'name')}"


def pod_template(workload):
    """Return the pod template of a workload."""
    return at(workload, *POD_TEMPLATES[workload['kind']]) or {}


def pod_spec(workload):
    """Return the pod spec of a workload."""
    return pod_template(workload).get('spec') or {}


def flatten(documents):
    """Return the documents with the items of every List in place of the List."""
    for document in documents:
        if str(document.get('kind', '')).endswith('List') and isinstance(document.get('items'), list):
            yield from flatten(document['items'])
        else:
            yield document


def is_long_running(workload):
    """Return whether the containers of a workload are expected to serve and so need a readiness probe."""
    if workload['kind'] in BATCH_KINDS:
        return False
    return pod_spec(workload).get('restartPolicy', 'Always') == 'Always'


def is_every_peer(peer):
    """Return whether a NetworkPolicy peer matches every namespace or every address."""
    if peer.get('namespaceSelector') == {} and not peer.get('podSelector'):
        return True
    block = peer.get('ipBlock') or {}
    return block.get('cidr') in ('0.0.0.0/0', '::/0') and not block.get('except')


class ProfileChecker:
    """Check rendered manifests against the controls of a security level."""

    def __init__(self, spiffe_prefix=None):
        """Store the SPIFFE ID prefix an admin pins for AI workloads; without one any trust domain is accepted."""
        self.spiffe_prefix = spiffe_prefix

    def problems(self, level, documents):
        """Return one message per control of the level that the rendered documents do not meet."""
        documents = list(flatten(documents))
        workloads = [document for document in documents if document.get('kind') in POD_TEMPLATES]
        found = []
        if at_least(level, 'standard'):
            found += self.standard(workloads)
        if at_least(level, 'high'):
            found += self.high(workloads, documents)
        if at_least(level, 'high+ai'):
            found += self.ai_act(workloads)
        return found

    def standard(self, workloads):
        """Return the problems of the hardened container controls."""
        found = []
        for workload in workloads:
            pod = pod_spec(workload)
            init = pod.get('initContainers') or []
            for container in init + (pod.get('containers') or []):
                name = f"{label(workload)} container {container.get('name')}"
                context = container.get('securityContext') or {}
                if context.get('allowPrivilegeEscalation') is not False:
                    found.append(f'{name}: allowPrivilegeEscalation must be false')
                if context.get('readOnlyRootFilesystem') is not True:
                    found.append(f'{name}: readOnlyRootFilesystem must be true')
                if 'ALL' not in (at(context, 'capabilities', 'drop') or []):
                    found.append(f'{name}: capabilities must drop ALL')
                # A container setting overrides the pod setting.
                if context.get('runAsNonRoot', at(pod, 'securityContext', 'runAsNonRoot')) is not True:
                    found.append(f'{name}: runAsNonRoot must be true')
                if any(at(container, 'resources', 'limits', key) is None for key in ('cpu', 'memory')):
                    found.append(f'{name}: cpu and memory limits are required')
                if container not in init and is_long_running(workload) and container.get('readinessProbe') is None:
                    found.append(f'{name}: a readinessProbe is required')
        return found

    def high(self, workloads, documents):
        """Return the problems of the pod controls and the default-deny network policy."""
        found = []
        for workload in workloads:
            pod = pod_spec(workload)
            if pod.get('automountServiceAccountToken') is not False:
                found.append(f'{label(workload)}: automountServiceAccountToken must be false')
            if at(pod, 'securityContext', 'seccompProfile', 'type') != 'RuntimeDefault':
                found.append(f'{label(workload)}: seccompProfile must be RuntimeDefault')
            for container in (pod.get('initContainers') or []) + (pod.get('containers') or []):
                override = at(container, 'securityContext', 'seccompProfile')
                if override is not None and at(override, 'type') != 'RuntimeDefault':
                    found.append(f"{label(workload)} container {container.get('name')}: "
                                 'seccompProfile override must be RuntimeDefault')
        policies = [doc for doc in documents if doc.get('kind') == 'NetworkPolicy']
        found += [f'{label(policy)}: allows all traffic and so cancels the default-deny policy'
                  for policy in policies if self.allows_all(policy)]
        if not any(self.is_default_deny(policy) for policy in policies):
            found.append('no default-deny NetworkPolicy: podSelector {} with Ingress and Egress and no rules')
        return found

    @staticmethod
    def is_default_deny(policy):
        """Return whether a NetworkPolicy selects every pod and allows no ingress or egress."""
        spec = policy.get('spec') or {}
        types = spec.get('policyTypes') or []
        return (spec.get('podSelector') == {} and 'Ingress' in types and 'Egress' in types
                and not spec.get('ingress') and not spec.get('egress'))

    @staticmethod
    def allows_all(policy):
        """Return whether a NetworkPolicy has a rule without ports that is open to every peer."""
        for direction, peers_key in (('ingress', 'from'), ('egress', 'to')):
            for rule in at(policy, 'spec', direction) or []:
                rule = rule or {}
                peers = rule.get(peers_key) or []
                if not rule.get('ports') and (not peers or any(is_every_peer(peer) for peer in peers)):
                    return True
        return False

    def ai_act(self, workloads):
        """Return the problems of the EU AI Act controls (Regulation 2024/1689, Art. 9, 11, 13, 14, 15 and 50)."""
        found = []
        for workload in workloads:
            name = label(workload)
            risk_class = at(workload, 'metadata', 'labels', 'ai-act.risk-class')
            annotations = at(workload, 'metadata', 'annotations') or {}
            if risk_class not in RISK_CLASSES:
                found.append(f'{name}: ai-act.risk-class label must be one of {", ".join(RISK_CLASSES)}')
            if not at(workload, 'metadata', 'labels', 'ai-act.system-id'):
                found.append(f'{name}: ai-act.system-id label is required')
            required = ['ai-act.approved-by', 'ai-act.approval-ticket', 'ai-act.disclosure-url']
            if risk_class == 'high':
                required.append('ai-act.kill-switch-endpoint')
            found += [f'{name}: {key} annotation is required' for key in required if not annotations.get(key)]
            found += self.spiffe_identity(workload)
        return found

    def spiffe_identity(self, workload):
        """Return the problem of a workload without a matching SPIFFE ID annotation on its pod template."""
        value = str((at(pod_template(workload), 'metadata', 'annotations') or {}).get(SPIFFE_ANNOTATION, ''))
        if self.spiffe_prefix:
            if value.startswith(self.spiffe_prefix):
                return []
            expected = f'start with {self.spiffe_prefix}'
        elif SPIFFE_PATTERN.fullmatch(value):
            return []
        else:
            expected = 'have the form spiffe://<trust-domain>/ai/<workload>'
        return [f'{label(workload)}: pod annotation {SPIFFE_ANNOTATION} must {expected}']

# Helm chart security levels

`security-scan chart` (the `Security <chart>` job of `_managed-helm-pipeline.yml`) holds every chart to a
security level and fails on violations. Levels ascend: `basic`, `standard`, `high`, `high+ai`. A level includes
everything below it. `basic`, the default, adds no checks.

| Number | Name |
| --- | --- |
| 1 | `basic` |
| 2 | `standard` |
| 3 | `high` |
| 4 | `high+ai` |

Wherever you set a level you can write the name or the number (`3` or `"3"`). Anything else is an error, such
as `0`, `5`, `true`, `3.0` or `03`. Logs and the job summary show both, as `3 (high)`; `security-scan level`
prints the name on stdout.

## Setting a level

The effective level is the higher of two sources; a chart can raise it, never lower it.

1. The admin file `security/security-profiles.yaml` in the chart repository:

   ```yaml
   default: basic
   minimum:
     my-chart: 3             # same as high; key: chart directory name under charts/
   # Optional:
   annotation: example.org/security-profile    # extra annotation key to honour
   spiffe-prefix: spiffe://example.org/ai/     # pin the SPIFFE IDs of high+ai workloads
   ```

2. The `security-profile` annotation in `Chart.yaml` (or the extra key named by the admin file). Helm requires
   annotation values to be strings, so quote a number: `security-profile: "3"`.

Unknown keys and unknown levels are errors.

## Controls

Checked on the default render, and on a second render with the `values-files` of `.ciconfig`.

| Level | Manifest controls | Kubescape controls |
| --- | --- | --- |
| `standard` | no privilege escalation, read-only root filesystem, drop `ALL` capabilities, non-root, CPU and memory limits, readiness probe (long-running kinds) | C-0013, C-0211, C-0270, C-0050 |
| `high` | `automountServiceAccountToken: false`, `RuntimeDefault` seccomp on pod level, a default-deny NetworkPolicy (`podSelector: {}`, `Ingress` and `Egress`, no rules) | C-0030, C-0260, C-0190, C-0034 |
| `high+ai` | see below | none |

Checked kinds: Deployment, StatefulSet, DaemonSet, ReplicaSet, ReplicationController, Job, CronJob and Pod
(including `helm test` pods), with their init containers. C-0211 also expects `securityContext.seLinuxOptions` on containers and `fsGroupChangePolicy` on the pod.

No Trivy rules are tied to a level; the normal Trivy
scan applies.

`high+ai` (Regulation (EU) 2024/1689) requires on every workload:

| Metadata | Requirement |
| --- | --- |
| label `ai-act.risk-class` | `unacceptable`, `high`, `limited` or `minimal` |
| label `ai-act.system-id` | reference in the AI system register |
| annotations `ai-act.approved-by`, `ai-act.approval-ticket` | human review |
| annotation `ai-act.disclosure-url` | transparency page |
| annotation `ai-act.kill-switch-endpoint` | only for risk class `high` |
| pod annotation `spiffe.io/spiffe-id` | `spiffe://<trust-domain>/ai/...`, or the pinned prefix |

Only the presence and form of these values are checked. Their truth is the responsibility of the reviewers;
do not fill them in without a real assessment and approval.

## Rules above `basic`

- `trivy: false` and `kubescape: false` in `.ciconfig` are refused, also by the publish workflow. A fallback
  build (no CI run) is refused too.
- A chart that renders no resources with its default values fails.
- Exclusions (`exceptions.yaml`, `security/exceptions/<chart>.yaml`) are read from the base revision: a new
  exclusion applies only after it has been merged, in a pull request of its own.

## Base revision

| Event | Admin file and exclusions are compared with |
| --- | --- |
| `pull_request` | the base branch |
| `push`, `workflow_dispatch`, `schedule` | the default branch of the repository |

The admin minimum is the stricter of the base and the checked-out file. A lowering therefore takes effect only
when it is on the base branch and, for pushes, on the default branch. An admin file that exists in the base
revision but cannot be read fails the run. Locally, set `SECURITY_PROFILES_REF` (for example
`origin/develop`); without it only the checked-out files apply.

```bash
security-scan level <chart>    # effective level
security-scan chart <chart>    # scan and level checks
```

A change of the admin file also scans every chart whose level is above `basic`.

## Known gaps

- The controls only bind if the scan job is a required status check and branch protection requires code owner
  review for the admin file, `.ciconfig`, `.ciignore`, exclusions and workflows. A pull request can edit the
  caller workflow.
- A chart with a `.ciignore` marker is not scanned at any level.
- The chart's own annotation is read from the checkout, so removing it drops the chart back to the admin
  minimum. Renaming a chart directory drops its `minimum` entry unless that is updated too.
- Library charts have no manifest; they are checked through the charts that use them.
- Custom resources that create pods (for example operator or workflow resources) are not inspected, and
  pods created at run time are out of reach.
- Only the default values and the `.ciconfig` values files are rendered; other value combinations are not.
- Exclusions still remove level controls once merged; signatures are only verified when
  `security-verify-exceptions` is on.

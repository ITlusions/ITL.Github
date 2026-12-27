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

The effective level is the higher of two sources; a chart can raise it, not lower it (see below).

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

Checked on the default render (install and upgrade) and, when `.ciconfig` has `values-files`, on the same two
renders with those files. Files in `crds/` are included, also in the render that Trivy and Kubescape scan.

| Level | Manifest controls | Kubescape controls |
| --- | --- | --- |
| `standard` | no privilege escalation, read-only root filesystem, drop `ALL` capabilities, non-root, CPU and memory limits, readiness probe (long-running kinds) | C-0013, C-0211, C-0270, C-0050 |
| `high` | `automountServiceAccountToken: false`, `RuntimeDefault` seccomp on pod level, a default-deny NetworkPolicy (`podSelector: {}`, `Ingress` and `Egress`, no rules), no allow-all NetworkPolicy, no container `seccompProfile` other than `RuntimeDefault` | C-0030, C-0260, C-0190, C-0034 |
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

The admin minimum and the annotation are the stricter of the base and the checked-out files. An admin file or
Chart.yaml that exists in the base revision but cannot be read fails the run. Locally, set
`SECURITY_PROFILES_REF` (for example `origin/develop`); without it only the checked-out files apply.

```bash
security-scan level <chart>    # effective level
security-scan chart <chart>    # scan and level checks
```

A change of the admin file also scans every chart whose level is above `basic`.

## A chart cannot lower its level

With a base revision, the annotation in the base `Chart.yaml` counts too, and a change that removes or lowers
it fails. A new chart directory, or one that now holds a chart with another name, can be a rename, so it takes
over the level (annotation and admin minimum) of every chart that is gone since the base. To lower a level on
purpose, an administrator names the chart under `minimum` with the new level. That pull request is still checked
at the old level; the new one applies once it is merged. If you remove a levelled chart and add an unrelated one
in the same pull request (a release pull request can collect both), split it or name the new chart under
`minimum`.

## Release pull requests and exclusions

Exclusions come from the base branch. A pull request from `develop` to `main` therefore ignores an exclusion
that only `develop` has, and so does a push to `develop` (compared with the default branch). Add the exclusion
to `main` first, in its own pull request, then merge the change that needs it. If `main` itself already needs
the exclusion (for example right after raising a minimum), that pull request cannot pass and an administrator
has to merge it.

## Known gaps

- The controls only bind if the scan job is a required status check and branch protection requires code owner
  review for the admin file, `.ciconfig`, `.ciignore`, exclusions and workflows. A pull request can edit the
  caller workflow.
- A chart with a `.ciignore` marker is not scanned at any level.
- A rename is only recognised within one change: removing a levelled chart in one pull request and adding it
  under another name in a later one loses the level, as does moving its templates into an existing chart.
- Only default values and the `.ciconfig` values files are rendered. Templates enabled by other values, by
  cluster capabilities or by `lookup` are not checked. Trivy and Kubescape see the default install render only.
- A NetworkPolicy rule that is limited to ports but open to every peer is accepted.
- Added capabilities (`capabilities.add`) are not checked.
- Library charts have no manifest; they are checked through the charts that use them.
- Custom resources that create pods (for example operator or workflow resources) are not inspected, and
  pods created at run time are out of reach.
- Exclusions still remove level controls once merged; signatures are only verified when
  `security-verify-exceptions` is on.

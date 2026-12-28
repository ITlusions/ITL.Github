# ITL.Github

Central repository for reusable GitHub Actions workflows and composite actions
shared across all ITLusions repositories.

**Full documentation:** [docs/README.md](docs/README.md)

## Reusable Workflows

Reference via `uses: ITlusions/ITL.Github/.github/workflows/<name>.yml@main`

| Workflow | Description | Docs |
|---|---|---|
| `_managed-detect-version.yml` | Determine semver version from branch/tags | [source](.github/workflows/_managed-detect-version.yml) |
| `_managed-ci-python.yml` | Lint (ruff) + tests + wheel build. Optional `private-index: true` + `forgejo-oidc-audience` resolves dependencies only published to this org's own Forgejo registry, secretlessly via GitHub Actions' own OIDC token | [source](.github/workflows/_managed-ci-python.yml) |
| `_managed-ci-docker.yml` | Lint + test + Docker build/push. Works for an installable package or a plain `requirements.txt` app. Optional `forgejo-oidc-audience` pushes to a Forgejo registry secretlessly via GitHub OIDC | [source](.github/workflows/_managed-ci-docker.yml) |
| `_managed-auto-tag.yml` | Semver patch auto-tag on main | [source](.github/workflows/_managed-auto-tag.yml) |
| `_managed-docker-retag.yml` | Promote image by retagging (no rebuild). Optional `forgejo-oidc-audience` logs in to a Forgejo registry via GitHub OIDC | [source](.github/workflows/_managed-docker-retag.yml) |
| `_managed-publish-pypi.yml` | Publish wheel to PyPI via OIDC | [source](.github/workflows/_managed-publish-pypi.yml) |
| `_managed-release-gh.yml` | Create GitHub Release with assets | [source](.github/workflows/_managed-release-gh.yml) |
| `_managed-claude-plugins-ci.yml` | Validate a Claude Code plugin/marketplace manifest | [source](.github/workflows/_managed-claude-plugins-ci.yml) |
| `_managed-claude-plugin-version-tag.yml` | Subdirectory-scoped semver + tag for one plugin in a multi-plugin repo | [source](.github/workflows/_managed-claude-plugin-version-tag.yml) |
| `_managed-claude-plugin-release.yml` | Publish a GitHub Release for one Claude Code plugin | [source](.github/workflows/_managed-claude-plugin-release.yml) |
| `_managed-claude-plugins-publish.yml` | Version + tag + release one plugin as a single `publish` job | [source](.github/workflows/_managed-claude-plugins-publish.yml) |

## Composite Actions

Reference via `uses: ITlusions/ITL.Github/actions/<name>@main`

| Action | Description | Docs |
|---|---|---|
| `setup-python-env` | Python setup + pip install from requirements.txt | [source](actions/setup-python-env/action.yml) |
| `detect-release-type` | Detect stable vs pre-release (rc/beta/alpha) | [source](actions/detect-release-type/action.yml) |
| `forgejo-oidc-login` | Log in to a Forgejo registry with GitHub Actions' own OIDC token, no stored secret and no `docker login` credential warning | [source](actions/forgejo-oidc-login/action.yml) |
| `publish-helm-chart` | Upload a packaged Helm chart to a Forgejo Helm registry with GitHub's OIDC token; never replaces a published version | [source](actions/publish-helm-chart/action.yml) |

## Quick Start

```yaml
# Reusable workflow
jobs:
  ci:
    uses: ITlusions/ITL.Github/.github/workflows/_managed-ci-python.yml@main
    with:
      python-version: "3.12"
      artifact-name: "myproject-wheel"

# Composite action
steps:
  - uses: ITlusions/ITL.Github/actions/setup-python-env@main
    with:
      python-version: "3.12"
```

See [Getting Started](docs/getting-started.md) for a full walkthrough.

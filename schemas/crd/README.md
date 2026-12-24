# CRD schemas for kubeconform

Local JSON schemas for CRDs that the datreeio CRDs-catalog does not cover. The pipeline
(`charts/validation.py`) reads them from this path after the catalog lookup.

| File | CRD |
| --- | --- |
| `cluster_v1.json` | `clusters.postgresql.cnpg.io` (CloudNativePG) |
| `database_v1.json` | `databases.postgresql.cnpg.io` (CloudNativePG) |
| `keycloakoidcclient_v2alpha1.json` | `keycloakoidcclients.k8s.keycloak.org` (Keycloak operator) |

Each file is the `openAPIV3Schema` of the CRD version, with `x-kubernetes-*` keys removed.
When an operator upgrade changes a CRD, export the CRD with `kubectl get crd <name> -o yaml`,
regenerate the file, and commit it in its own commit.

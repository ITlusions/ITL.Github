"""Publish a packaged Helm chart (.tgz) to the Helm package registry of a Forgejo organization.

Authenticates with GitHub Actions' OIDC token (audience in FORGEJO_OIDC_AUDIENCE). A published version is never
replaced: HTTP 409 succeeds only when the registry already holds the identical file. Standard library only.

  python publish_helm_chart.py --chart-package dist/mychart-1.2.3.tgz --host git.itlusions.com --namespace my-org
"""
import argparse
import hashlib
import os
import re
import sys
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent / "forgejo-oidc-login"))
from login import fetch_token  # noqa: E402

USER_AGENT = "publish-helm-chart"
HELM_NAME = re.compile(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?")


class PublishError(Exception):
    """A failure that ends the run with a message for the reader."""


# --- reading the package --------------------------------------------------------------------------------------------

def read_chart_identity(package):
    """(name, version) from the Chart.yaml at the top of the chart folder inside a .tgz."""
    try:
        with tarfile.open(package, "r:gz") as archive:
            members = [m for m in archive.getmembers() if m.isfile() and m.name.count("/") == 1 and m.name.endswith("/Chart.yaml")]
            if len(members) != 1:
                raise PublishError(f"{package} has no single <chart>/Chart.yaml at its top, so it is not a packaged Helm chart")
            text = archive.extractfile(members[0]).read().decode("utf-8")
    except (tarfile.TarError, OSError, EOFError) as error:
        raise PublishError(f"{package} cannot be read as a .tgz ({error})") from error
    fields = {}
    for key in ("name", "version"):
        match = re.search(rf"^{key}:\s*['\"]?([^'\"\s#]+)['\"]?\s*(?:#.*)?$", text, re.MULTILINE)
        if not match:
            raise PublishError(f"Chart.yaml in {package} has no {key}")
        fields[key] = match.group(1)
    if not HELM_NAME.fullmatch(fields["name"]):
        raise PublishError(f"The chart name {fields['name']!r} is not a valid Helm chart name")
    return fields["name"], fields["version"]


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# --- talking to the registry ----------------------------------------------------------------------------------------

def repository_url(host, namespace):
    return f"https://{host}/api/packages/{namespace}/helm"


def snippet(raw, limit=200):
    text = " ".join((raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)).split())
    return text if len(text) <= limit else text[:limit] + "..."


def upload(package, host, namespace, token, opener=None):
    """POST the package. True when uploaded, False on 409, PublishError otherwise."""
    opener = opener or urllib.request.urlopen
    url = f"{repository_url(host, namespace)}/api/charts"
    request = urllib.request.Request(url, data=Path(package).read_bytes(), method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream",
                                              "User-Agent": USER_AGENT})
    try:
        with opener(request, timeout=120) as response:
            if response.status not in (200, 201):
                raise PublishError(f"The registry answered HTTP {response.status} to the upload")
    except urllib.error.HTTPError as error:
        if error.code == 409:
            return False
        try:
            said = snippet(error.read())
        except Exception:  # noqa: BLE001 - the body of an error is a bonus
            said = ""
        raise PublishError(explain(error.code, said, host, namespace)) from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise PublishError(f"The registry at {host} could not be reached ({error})") from error
    return True


def explain(code, said, host, namespace):
    suffix = f" The registry said: {said}" if said else ""
    if code in (401, 403):
        return (f"The registry refused the token (HTTP {code}). Check that the Authorized Integration of {host} trusts this repository, "
                f"that the audience is the one of that integration, and that it may write Helm packages of {namespace}." + suffix)
    if code == 404:
        return f"The registry has no Helm package endpoint for {namespace} on {host} (HTTP 404). Check the host and the organization." + suffix
    return f"The upload failed with HTTP {code}." + suffix


def download(host, namespace, filename, token, opener=None):
    """The bytes of a published chart package, or None when it cannot be downloaded."""
    opener = opener or urllib.request.urlopen
    request = urllib.request.Request(f"{repository_url(host, namespace)}/{filename}",
                                     headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT})
    try:
        with opener(request, timeout=120) as response:
            return response.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


def verify(package, host, namespace, token, opener=None):
    """(ok, message): whether the registry serves the same bytes as the file that was uploaded."""
    served = download(host, namespace, Path(package).name, token, opener)
    if served is None:
        return True, "The published chart could not be downloaded again, so its digest was not compared."
    if hashlib.sha256(served).hexdigest() != sha256_of(package):
        return False, "The registry serves a file with another sha256 than the one that was uploaded."
    return True, ""


def get_token(audience):
    """The OIDC token, masked in the log before anything uses it."""
    if not audience:
        raise PublishError("No audience was given (audience input)")
    try:
        token = fetch_token(audience)
    except KeyError as error:
        raise PublishError("No OIDC token is available: give the job 'permissions: id-token: write'") from error
    except (OSError, ValueError) as error:
        raise PublishError(f"The OIDC token could not be fetched ({error})") from error
    print(f"::add-mask::{token}", flush=True)
    return token


# --- putting it together --------------------------------------------------------------------------------------------

def write_outputs(values, output_file):
    lines = "".join(f"{name}={value}\n" for name, value in values.items())
    if output_file:
        with open(output_file, "a", encoding="utf-8") as handle:
            handle.write(lines)
    else:
        sys.stdout.write(lines)


def summary_text(name, version, digest, host, namespace):
    url = repository_url(host, namespace)
    return "\n".join([
        f"## Published chart {name} {version}", "",
        f"- Registry: `{url}`", f"- sha256: `{digest}`", "",
        "```bash", f"helm repo add {namespace.lower()} {url}", f"helm install {name} {namespace.lower()}/{name} --version {version}", "```", ""])


def publish(args, opener=None):
    package = Path(args.chart_package)
    if not package.is_file() or package.suffix != ".tgz":
        raise PublishError(f"{args.chart_package} is not a packaged chart (.tgz)")
    if not args.namespace:
        raise PublishError("No namespace was given")
    name, version = read_chart_identity(package)
    digest = sha256_of(package)
    token = get_token(args.audience)
    uploaded = upload(package, args.host, args.namespace, token, opener)
    if uploaded:
        ok, message = verify(package, args.host, args.namespace, token, opener)
        if not ok:
            raise PublishError(message)
    else:
        served = download(args.host, args.namespace, package.name, token, opener)
        if served is None or hashlib.sha256(served).hexdigest() != digest:
            raise PublishError("This chart version is already in the registry and is not proven identical to this package. "
                               "A published version is never replaced: raise the version in Chart.yaml.")
        message = "This exact package is already published, so nothing was uploaded."
    if message:
        print(f"::notice title=Publish Helm chart::{message}")
    return {"published": "true" if uploaded else "false", "name": name, "version": version, "package": f"{name}-{version}", "sha256": digest,
            "repository-url": repository_url(args.host, args.namespace)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--chart-package", required=True, help="the packaged chart, name-version.tgz")
    parser.add_argument("--host", required=True, help="the Forgejo host, for example git.itlusions.com")
    parser.add_argument("--namespace", required=True, help="the organization that owns the package registry")
    args = parser.parse_args(argv)
    args.audience = os.environ.get("FORGEJO_OIDC_AUDIENCE", "")
    try:
        outputs = publish(args)
    except PublishError as error:
        print(f"::error title=Publish Helm chart::{error}")
        write_outputs({"published": "false"}, os.environ.get("GITHUB_OUTPUT"))
        return 1
    write_outputs(outputs, os.environ.get("GITHUB_OUTPUT"))
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(summary_text(outputs["name"], outputs["version"], outputs["sha256"], args.host, args.namespace))
    print(f"{outputs['package']} is available at {outputs['repository-url']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

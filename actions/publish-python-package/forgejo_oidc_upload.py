"""Upload a built sdist/wheel to Forgejo's PyPI package registry using a Keycloak-issued
short-lived Bearer token, via Forgejo's Authorized Integration (17.0.0+) - not a static PAT.

twine cannot be reused for this: it only ever sends HTTP Basic auth, while Forgejo's Authorized
Integration checks for an `Authorization: Bearer <token>` header specifically (the same header
OAuth2/AccessToken auth uses - see forgejo.org/routers/api/packages/api.go's reqPackageAccess
auth method list). So this replicates the minimal subset of fields Forgejo's own upload handler
actually reads (routers/api/packages/pypi/pypi.go UploadPackageFile) - content, sha256_digest,
name, version - rather than the full legacy PyPI upload API twine implements.

Package name/version are parsed from the filename (wheel: {name}-{version}-...whl, sdist:
{name}-{version}.tar.gz) since these are this org's own packages with predictable, trusted
names - not arbitrary third-party uploads that would need real metadata parsing.
"""

import hashlib
import mimetypes
import os
import re
import sys
import urllib.error
import urllib.request
import uuid

KEYCLOAK_URL = os.environ["KEYCLOAK_URL"].rstrip("/")
KEYCLOAK_REALM = os.environ["KEYCLOAK_REALM"]
KEYCLOAK_CLIENT_ID = os.environ["KEYCLOAK_CLIENT_ID"]
KEYCLOAK_CLIENT_SECRET = os.environ["KEYCLOAK_CLIENT_SECRET"]
FORGEJO_URL = os.environ["FORGEJO_URL"].rstrip("/")
FORGEJO_ORG = os.environ["FORGEJO_ORG"]
DIST_PATH = os.environ.get("DIST_PATH", "dist")

WHEEL_RE = re.compile(r"^(?P<name>[A-Za-z0-9_.]+)-(?P<version>[^-]+)-.+\.whl$")
SDIST_RE = re.compile(r"^(?P<name>[A-Za-z0-9_.]+)-(?P<version>[^-]+)\.tar\.gz$")


def get_token():
    url = f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/token"
    body = {
        "grant_type": "client_credentials",
        "client_id": KEYCLOAK_CLIENT_ID,
        "client_secret": KEYCLOAK_CLIENT_SECRET,
    }
    data = "&".join(f"{k}={urllib.request.quote(str(v))}" for k, v in body.items()).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
    with urllib.request.urlopen(req) as resp:
        import json
        return json.loads(resp.read())["access_token"]


def parse_name_version(filename):
    m = WHEEL_RE.match(filename) or SDIST_RE.match(filename)
    if not m:
        raise ValueError(f"Cannot parse package name/version from filename: {filename}")
    return m.group("name"), m.group("version")


def build_multipart(fields, file_field_name, file_path):
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        )
    filename = os.path.basename(file_path)
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    with open(file_path, "rb") as f:
        file_bytes = f.read()
    parts.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field_name}"; '
            f'filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n'
        ).encode()
        + file_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def upload_file(token, file_path):
    filename = os.path.basename(file_path)
    name, version = parse_name_version(filename)
    sha256_digest = hashlib.sha256(open(file_path, "rb").read()).hexdigest()

    fields = {"name": name, "version": version, "sha256_digest": sha256_digest}
    body, content_type = build_multipart(fields, "content", file_path)

    url = f"{FORGEJO_URL}/api/packages/{FORGEJO_ORG}/pypi"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": content_type},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            print(f"Uploaded {filename} -> HTTP {resp.status}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Upload of {filename} failed: HTTP {e.code}: {e.read().decode(errors='replace')}") from None


def main():
    token = get_token()
    files = [os.path.join(DIST_PATH, f) for f in os.listdir(DIST_PATH) if f.endswith((".whl", ".tar.gz"))]
    if not files:
        print(f"FAILED: no .whl or .tar.gz files found in {DIST_PATH}", file=sys.stderr)
        sys.exit(1)
    for file_path in files:
        upload_file(token, file_path)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 - top-level entrypoint, surface any failure clearly
        print(f"FAILED: {e}", file=sys.stderr)
        sys.exit(1)

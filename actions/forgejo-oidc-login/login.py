"""Log in to a Forgejo container registry with GitHub Actions' ambient OIDC token.

The repo's github-oidc Authorized Integration on Forgejo trusts GitHub's OIDC issuer for the given
audience, so no registry secret is stored anywhere. The registry accepts the token as the password
with any username.

The Docker config entry is written here instead of running `docker login`: `docker login` prints
"WARNING! Your credentials are stored unencrypted" on every run, and on an ephemeral runner there is
no credential helper to use. The result is the same file (`auths.<registry>.auth`), written with
owner-only permissions, and any other registry already logged in is kept. The token is still checked
against the registry's token endpoint, as `docker login` does, so a rejected token fails this step
instead of a later push.

Environment: FORGEJO_OIDC_AUDIENCE, REGISTRY, plus the ACTIONS_ID_TOKEN_REQUEST_* variables that
GitHub sets for jobs with `permissions: id-token: write`. DOCKER_CONFIG is honoured (default ~/.docker).
"""

import base64
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USERNAME = "x"
REQUEST_TIMEOUT_SECONDS = 30


def fetch_token(audience: str) -> str:
    request_url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    request_token = os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
    url = f"{request_url}&audience={urllib.parse.quote(audience, safe='')}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {request_token}"})
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
        return json.loads(resp.read())["value"]


def docker_config_dir() -> Path:
    configured = os.environ.get("DOCKER_CONFIG")
    return Path(configured) if configured else Path.home() / ".docker"


def write_auth(registry: str, token: str, config_dir: Path) -> Path:
    """Add the registry's auth entry to config.json, keeping everything else that is already in it."""
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / "config.json"
    config = {}
    if path.exists():
        try:
            config = json.loads(path.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError:
            config = {}  # a corrupt file is replaced, as `docker login` would
    config.setdefault("auths", {})[registry] = {"auth": base64.b64encode(f"{USERNAME}:{token}".encode()).decode()}
    # Write to a temp file in the same directory, then rename: never leave a half-written config behind.
    fd, tmp = tempfile.mkstemp(dir=config_dir, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(config, handle, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path


def _basic(token: str) -> str:
    return "Basic " + base64.b64encode(f"{USERNAME}:{token}".encode()).decode()


def token_endpoint(registry: str, base: str | None = None) -> str | None:
    """Where the registry hands out bearer tokens, read from its /v2/ challenge (None when it asks for none)."""
    base = base or f"https://{registry}"
    try:
        urllib.request.urlopen(urllib.request.Request(f"{base}/v2/"), timeout=REQUEST_TIMEOUT_SECONDS)
        return None
    except urllib.error.HTTPError as error:
        challenge = error.headers.get("WWW-Authenticate", "")
    realm = re.search(r'realm="([^"]+)"', challenge)
    service = re.search(r'service="([^"]+)"', challenge)
    if not realm:
        return None
    return realm.group(1) + ("?service=" + urllib.parse.quote(service.group(1)) if service else "")


def verify(registry: str, token: str, base: str | None = None) -> None:
    """Raise PermissionError when the registry rejects the token. Anything else (network trouble, an unexpected
    answer) only warns: the push that follows reports the real problem, and a blip here must not fail a build."""
    try:
        endpoint = token_endpoint(registry, base)
        if endpoint is None:
            return
        req = urllib.request.Request(endpoint, headers={"Authorization": _basic(token)})
        urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS).read()
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise PermissionError(f"{registry} rejected the OIDC token (HTTP {error.code}). Check that the repository "
                                  "variable FORGEJO_OIDC_AUDIENCE is the audience of this repo's CIIntegration.") from error
        print(f"::warning::could not verify the login against {registry} (HTTP {error.code}); continuing")
    except Exception as error:  # noqa: BLE001 - verification is advisory, see docstring
        print(f"::warning::could not verify the login against {registry}: {error}; continuing")


def main() -> int:
    audience = os.environ.get("FORGEJO_OIDC_AUDIENCE", "")
    if not audience:
        print("::error::FORGEJO_OIDC_AUDIENCE is empty: set the repository variable of that name "
              "(see docs/ci-portal-publishing.md)")
        return 1
    registry = os.environ["REGISTRY"]
    token = fetch_token(audience)
    print(f"::add-mask::{token}")
    try:
        verify(registry, token)
    except PermissionError as error:
        print(f"::error::{error}")
        return 1
    path = write_auth(registry, token, docker_config_dir())
    print(f"Logged in to {registry} (credentials written to {path}, owner-only; the runner is discarded after the job)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

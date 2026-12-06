"""Log in to a Forgejo container registry with GitHub Actions' ambient OIDC token.

The repo's github-oidc Authorized Integration on Forgejo trusts GitHub's OIDC issuer for the given
audience, so no registry secret is stored anywhere. `docker login` accepts the token as the
password with any username.

Environment: FORGEJO_OIDC_AUDIENCE, REGISTRY, plus the ACTIONS_ID_TOKEN_REQUEST_* variables that
GitHub sets for jobs with `permissions: id-token: write`.
"""

import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request


def fetch_token(audience: str) -> str:
    request_url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    request_token = os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
    url = f"{request_url}&audience={urllib.parse.quote(audience, safe='')}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {request_token}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())["value"]


def main() -> int:
    audience = os.environ.get("FORGEJO_OIDC_AUDIENCE", "")
    if not audience:
        print("::error::FORGEJO_OIDC_AUDIENCE is empty: set the repository variable of that name "
              "(see docs/ci-portal-publishing.md)")
        return 1
    token = fetch_token(audience)
    print(f"::add-mask::{token}")
    login = subprocess.run(
        ["docker", "login", os.environ["REGISTRY"], "-u", "x", "--password-stdin"],
        input=token, text=True, check=False,
    )
    return login.returncode


if __name__ == "__main__":
    sys.exit(main())

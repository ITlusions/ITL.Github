"""Tests for login.py, with a fake registry on localhost. Run: python -m unittest discover -s actions/forgejo-oidc-login"""

import base64
import json
import os
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import login

GOOD_TOKEN = "good-token"


class FakeRegistry(BaseHTTPRequestHandler):
    mode = "token"  # token: Docker token flow; open: no auth; broken: 500 from the token endpoint

    def log_message(self, *_args):
        pass

    def do_GET(self):  # noqa: N802
        port = self.server.server_address[1]
        if self.path == "/v2/":
            if self.mode == "open":
                self.send_response(200)
                self.end_headers()
                return
            self.send_response(401)
            self.send_header("WWW-Authenticate", f'Bearer realm="http://127.0.0.1:{port}/v2/token",service="container_registry"')
            self.end_headers()
            return
        if self.path.startswith("/v2/token"):
            if self.mode == "broken":
                self.send_response(500)
                self.end_headers()
                return
            expected = "Basic " + base64.b64encode(f"x:{GOOD_TOKEN}".encode()).decode()
            ok = self.headers.get("Authorization") == expected and "service=container_registry" in self.path
            self.send_response(200 if ok else 401)
            self.end_headers()
            if ok:
                self.wfile.write(b'{"token":"t"}')
            return
        self.send_response(404)
        self.end_headers()


class LoginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeRegistry)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeRegistry.mode = "token"
        self.dir = Path(tempfile.mkdtemp())

    def test_writes_auth_entry_with_owner_only_permissions(self):
        path = login.write_auth("git.example.test", "abc", self.dir)
        config = json.loads(path.read_text())
        assert base64.b64decode(config["auths"]["git.example.test"]["auth"]) == b"x:abc"
        if os.name != "nt":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert [p.name for p in self.dir.iterdir()] == ["config.json"]  # no temp file left behind

    def test_keeps_other_registries_and_settings(self):
        (self.dir / "config.json").write_text(json.dumps({"auths": {"ghcr.io": {"auth": "keep"}}, "credsStore": "x", "currentContext": "c"}))
        login.write_auth("git.example.test", "abc", self.dir)
        config = json.loads((self.dir / "config.json").read_text())
        assert config["auths"]["ghcr.io"] == {"auth": "keep"}
        assert config["credsStore"] == "x" and config["currentContext"] == "c"
        assert "git.example.test" in config["auths"]

    def test_replaces_a_corrupt_config_and_an_old_entry(self):
        (self.dir / "config.json").write_text("{not json")
        login.write_auth("r", "one", self.dir)
        login.write_auth("r", "two", self.dir)
        config = json.loads((self.dir / "config.json").read_text())
        assert base64.b64decode(config["auths"]["r"]["auth"]) == b"x:two"

    def test_docker_config_env_is_honoured(self):
        os.environ["DOCKER_CONFIG"] = str(self.dir)
        try:
            assert login.docker_config_dir() == self.dir
        finally:
            del os.environ["DOCKER_CONFIG"]

    def test_valid_token_passes(self):
        login.verify("reg", GOOD_TOKEN, self.base)

    def test_rejected_token_raises_with_a_helpful_message(self):
        with self.assertRaises(PermissionError) as ctx:
            login.verify("reg", "wrong", self.base)
        assert "FORGEJO_OIDC_AUDIENCE" in str(ctx.exception)

    def test_registry_without_auth_passes(self):
        FakeRegistry.mode = "open"
        login.verify("reg", "anything", self.base)

    def test_unexpected_server_error_only_warns(self):
        FakeRegistry.mode = "broken"
        login.verify("reg", GOOD_TOKEN, self.base)

    def test_unreachable_registry_only_warns(self):
        login.verify("reg", GOOD_TOKEN, "http://127.0.0.1:9")

    def test_token_endpoint_is_read_from_the_challenge(self):
        assert login.token_endpoint("reg", self.base).endswith("/v2/token?service=container_registry")

    def test_main_requires_the_audience(self):
        os.environ.pop("FORGEJO_OIDC_AUDIENCE", None)
        assert login.main() == 1


if __name__ == "__main__":
    unittest.main()

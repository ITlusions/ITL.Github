"""Tests for publish_helm_chart.py, with a fake opener. Run: python -m unittest discover -s actions/publish-helm-chart"""
import hashlib
import io
import os
import tarfile
import tempfile
import unittest
import unittest.mock
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path

import publish_helm_chart

CHART_YAML = "apiVersion: v2\nname: my-chart\ndescription: A chart # not the name: nope\nversion: 1.2.3\nappVersion: \"4.5.6\"\n"


def make_package(directory, name="my-chart", version="1.2.3", chart_yaml=None):
    path = Path(directory) / f"{name}-{version}.tgz"
    text = chart_yaml if chart_yaml is not None else CHART_YAML.replace("my-chart", name).replace("1.2.3", version)
    with tarfile.open(path, "w:gz") as archive:
        for member_name, data in ((f"{name}/Chart.yaml", text.encode()), (f"{name}/templates/x.yaml", b"kind: ConfigMap\n"),
                                  (f"{name}/charts/dep/Chart.yaml", b"name: dep\nversion: 9.9.9\n")):
            info = tarfile.TarInfo(member_name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


class FakeResponse(io.BytesIO):
    def __init__(self, body=b"", status=201):
        super().__init__(body)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeRegistry:
    """Answers the upload with `upload_status` and then serves back `served` (the uploaded bytes unless told otherwise)."""

    def __init__(self, upload_status=201, upload_body=b"", served="same", download_error=None):
        self.requests = []
        self.upload_status, self.upload_body, self.served, self.download_error = upload_status, upload_body, served, download_error
        self.uploaded = None

    def __call__(self, request, timeout):
        self.requests.append(request)
        if request.get_method() == "POST":
            self.uploaded = request.data
            if self.upload_status >= 400:
                raise urllib.error.HTTPError(request.full_url, self.upload_status, "x", {}, io.BytesIO(self.upload_body))
            return FakeResponse(status=self.upload_status)
        if self.download_error:
            raise self.download_error
        return FakeResponse(self.uploaded if self.served == "same" else self.served, status=200)


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def test_name_and_version_come_from_the_chart_yaml_at_the_top(self):
        package = make_package(self.directory.name)
        self.assertEqual(publish_helm_chart.read_chart_identity(package), ("my-chart", "1.2.3"))

    def test_a_comment_or_a_dependency_does_not_change_the_identity(self):
        package = make_package(self.directory.name, chart_yaml="name: real-one  # name: fake\nversion: '2.0.0'\n")
        self.assertEqual(publish_helm_chart.read_chart_identity(package), ("real-one", "2.0.0"))

    def test_quoted_values_are_unquoted(self):
        package = make_package(self.directory.name, chart_yaml='name: "q-chart"\nversion: "0.1.0-rc.1"\n')
        self.assertEqual(publish_helm_chart.read_chart_identity(package), ("q-chart", "0.1.0-rc.1"))

    def test_a_package_without_a_version_is_refused(self):
        package = make_package(self.directory.name, chart_yaml="name: x\n")
        with self.assertRaisesRegex(publish_helm_chart.PublishError, "no version"):
            publish_helm_chart.read_chart_identity(package)

    def test_a_name_that_is_not_a_helm_name_is_refused(self):
        package = make_package(self.directory.name, chart_yaml="name: Not_Valid\nversion: 1.0.0\n")
        with self.assertRaisesRegex(publish_helm_chart.PublishError, "not a valid Helm chart name"):
            publish_helm_chart.read_chart_identity(package)

    def test_a_tgz_that_is_not_a_chart_is_refused(self):
        path = Path(self.directory.name) / "plain.tgz"
        with tarfile.open(path, "w:gz") as archive:
            info = tarfile.TarInfo("readme.txt")
            info.size = 2
            archive.addfile(info, io.BytesIO(b"hi"))
        with self.assertRaisesRegex(publish_helm_chart.PublishError, "not a packaged Helm chart"):
            publish_helm_chart.read_chart_identity(path)

    def test_a_file_that_is_not_gzip_is_refused(self):
        path = Path(self.directory.name) / "broken.tgz"
        path.write_bytes(b"not a tarball")
        with self.assertRaisesRegex(publish_helm_chart.PublishError, "cannot be read"):
            publish_helm_chart.read_chart_identity(path)


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.package = make_package(self.directory.name)
        patcher = unittest.mock.patch.object(publish_helm_chart, "fetch_token", return_value="tok")
        self.fetch = patcher.start()
        self.addCleanup(patcher.stop)

    def args(self, **changes):
        values = {"chart_package": str(self.package), "host": "git.example.com", "namespace": "ORG", "audience": "aud"}
        values.update(changes)
        return type("Args", (), values)()

    def test_a_chart_is_posted_to_the_helm_endpoint_with_a_bearer_token(self):
        registry = FakeRegistry()
        outputs = publish_helm_chart.publish(self.args(), registry)
        post = registry.requests[0]
        self.assertEqual(post.full_url, "https://git.example.com/api/packages/ORG/helm/api/charts")
        self.assertEqual(post.get_header("Authorization"), "Bearer tok")
        self.assertEqual(registry.uploaded, self.package.read_bytes())
        self.assertEqual(outputs, {"published": "true", "name": "my-chart", "version": "1.2.3", "package": "my-chart-1.2.3",
                                   "sha256": hashlib.sha256(self.package.read_bytes()).hexdigest(),
                                   "repository-url": "https://git.example.com/api/packages/ORG/helm"})

    def test_the_published_file_is_downloaded_again_by_its_file_name(self):
        registry = FakeRegistry()
        publish_helm_chart.publish(self.args(), registry)
        self.assertEqual(registry.requests[1].full_url, "https://git.example.com/api/packages/ORG/helm/my-chart-1.2.3.tgz")

    def test_an_identical_published_version_succeeds_with_a_notice(self):
        out = io.StringIO()
        with redirect_stdout(out):
            outputs = publish_helm_chart.publish(self.args(), FakeRegistry(upload_status=409))
        self.assertEqual(outputs["published"], "false")
        self.assertIn("::notice title=Publish Helm chart::This exact package is already published", out.getvalue())

    def test_a_different_or_unreadable_published_version_fails(self):
        for registry in (FakeRegistry(upload_status=409, served=b"other"),
                         FakeRegistry(upload_status=409, download_error=urllib.error.URLError("x"))):
            with self.assertRaisesRegex(publish_helm_chart.PublishError, "already in the registry.*raise the version"):
                publish_helm_chart.publish(self.args(), registry)

    def test_a_refused_token_says_what_to_check(self):
        for code in (401, 403):
            with self.assertRaisesRegex(publish_helm_chart.PublishError, f"HTTP {code}.*Authorized Integration.*audience.*ORG"):
                publish_helm_chart.publish(self.args(), FakeRegistry(upload_status=code))

    def test_a_missing_endpoint_names_the_host_and_organization(self):
        with self.assertRaisesRegex(publish_helm_chart.PublishError, "no Helm package endpoint for ORG on git.example.com"):
            publish_helm_chart.publish(self.args(), FakeRegistry(upload_status=404))

    def test_the_body_of_an_error_is_part_of_the_message(self):
        with self.assertRaisesRegex(publish_helm_chart.PublishError, "HTTP 500.*boom happened"):
            publish_helm_chart.publish(self.args(), FakeRegistry(upload_status=500, upload_body=b"boom\n happened"))

    def test_a_registry_that_cannot_be_reached_fails(self):
        def unreachable(request, timeout):
            raise urllib.error.URLError("no network")
        with self.assertRaisesRegex(publish_helm_chart.PublishError, "could not be reached"):
            publish_helm_chart.publish(self.args(), unreachable)

    def test_another_digest_after_upload_fails_the_run(self):
        with self.assertRaisesRegex(publish_helm_chart.PublishError, "another sha256"):
            publish_helm_chart.publish(self.args(), FakeRegistry(served=b"something else"))

    def test_a_download_that_cannot_be_made_is_a_notice_and_not_a_failure(self):
        out = io.StringIO()
        with redirect_stdout(out):
            outputs = publish_helm_chart.publish(self.args(), FakeRegistry(download_error=urllib.error.HTTPError("u", 403, "x", {}, None)))
        self.assertEqual(outputs["published"], "true")
        self.assertIn("::notice title=Publish Helm chart::The published chart could not be downloaded", out.getvalue())

    def test_the_token_is_masked_before_the_first_request(self):
        out = io.StringIO()
        registry = FakeRegistry()

        def opener(request, timeout):
            self.assertIn("::add-mask::tok\n", out.getvalue())
            return registry(request, timeout)
        with redirect_stdout(out):
            publish_helm_chart.publish(self.args(), opener)
        self.fetch.assert_called_once_with("aud")
        self.assertEqual(out.getvalue().count("tok"), 1)

    def test_a_missing_audience_or_permission_is_refused_before_anything_is_sent(self):
        registry = FakeRegistry()
        with self.assertRaisesRegex(publish_helm_chart.PublishError, "No audience"):
            publish_helm_chart.publish(self.args(audience=""), registry)
        self.fetch.side_effect = KeyError("ACTIONS_ID_TOKEN_REQUEST_URL")
        with self.assertRaisesRegex(publish_helm_chart.PublishError, "id-token: write"):
            publish_helm_chart.publish(self.args(), registry)
        self.assertEqual(registry.requests, [])

    def test_a_file_that_is_not_a_tgz_is_refused_before_anything_is_sent(self):
        (Path(self.directory.name) / "x.txt").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(publish_helm_chart.PublishError, "not a packaged chart"):
            publish_helm_chart.publish(self.args(chart_package=str(Path(self.directory.name) / "x.txt")), FakeRegistry())

    def test_the_token_never_appears_in_a_message(self):
        try:
            self.fetch.return_value = "s3cret-token-value"
            with redirect_stdout(io.StringIO()):
                publish_helm_chart.publish(self.args(), FakeRegistry(upload_status=403))
        except publish_helm_chart.PublishError as error:
            self.assertNotIn("s3cret-token-value", str(error))


class MainTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.package = make_package(self.root)
        self.output = self.root / "github_output.txt"
        self.summary = self.root / "summary.md"
        environment = {"FORGEJO_OIDC_AUDIENCE": "aud", "GITHUB_OUTPUT": str(self.output), "GITHUB_STEP_SUMMARY": str(self.summary)}
        patcher = unittest.mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)
        token = unittest.mock.patch.object(publish_helm_chart, "fetch_token", return_value="tok")
        token.start()
        self.addCleanup(token.stop)

    def run_main(self, registry):
        out = io.StringIO()
        with unittest.mock.patch.object(publish_helm_chart.urllib.request, "urlopen", registry), redirect_stdout(out):
            code = publish_helm_chart.main(["--chart-package", str(self.package), "--host", "git.example.com", "--namespace", "ORG"])
        return code, out.getvalue()

    def test_success_writes_the_outputs_and_a_summary_with_the_install_commands(self):
        code, _ = self.run_main(FakeRegistry())
        self.assertEqual(code, 0)
        outputs = self.output.read_text(encoding="utf-8")
        self.assertIn("published=true\n", outputs)
        self.assertIn("package=my-chart-1.2.3\n", outputs)
        summary = self.summary.read_text(encoding="utf-8")
        self.assertIn("helm repo add org https://git.example.com/api/packages/ORG/helm", summary)
        self.assertIn("helm install my-chart org/my-chart --version 1.2.3", summary)

    def test_failure_is_an_error_annotation_and_exit_code_one_and_published_false(self):
        code, out = self.run_main(FakeRegistry(upload_status=409, served=b"other"))
        self.assertEqual(code, 1)
        self.assertIn("::error title=Publish Helm chart::This chart version is already in the registry", out)
        self.assertEqual(self.output.read_text(encoding="utf-8"), "published=false\n")
        self.assertFalse(self.summary.exists())


if __name__ == "__main__":
    unittest.main()

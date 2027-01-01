import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from helm_pipeline.security.chart_scan import ChartScanner
from case import test_case


class ChartScannerEmptyRenderTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        chart = self.root / 'charts' / 'example'
        chart.mkdir(parents=True)
        (chart / 'Chart.yaml').write_text('apiVersion: v2\nname: example\nversion: 0.1.0\n', encoding='utf-8')
        self.manifest = self.root / 'dist' / 'render' / 'example.yaml'
        self.manifest.parent.mkdir(parents=True)

    def scanner(self, rendered):
        """Return a ChartScanner whose renderer writes the given manifest, with every other collaborator mocked."""
        self.manifest.write_text(rendered, encoding='utf-8')
        config = MagicMock()
        config.scanner_enabled.return_value = True
        renderer = MagicMock()
        renderer.render.return_value = self.manifest
        finder = MagicMock()
        finder.find.return_value = []
        self.trivy = MagicMock()
        self.kubescape = MagicMock()
        return ChartScanner(self.root, config, renderer, self.trivy, self.kubescape, MagicMock(), MagicMock(), finder)

    @test_case('TC-CSN-001', 'A chart that renders no resources with its default values is skipped by every scanner')
    def test_empty_render_is_skipped(self):
        """Test that a chart that renders no resources with its default values is skipped by every scanner."""
        scanner = self.scanner('---\n# Source: example/templates/applications.yaml\n')
        scanner.scan('example')
        self.trivy.config_scan.assert_not_called()
        self.trivy.image_scan.assert_not_called()
        self.kubescape.scan.assert_not_called()

    @test_case('TC-CSN-002', 'A chart that renders resources is still scanned')
    def test_render_with_resources_is_scanned(self):
        """Test that a chart that renders resources is still scanned."""
        scanner = self.scanner('apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: example\n')
        scanner.scan('example')
        self.trivy.config_scan.assert_called_once()
        self.kubescape.scan.assert_called_once()


    @test_case('TC-CSN-003', 'Image scans get the Trivy exception file of the chart')
    def test_image_scans_get_the_exception_file(self):
        """Test that image scans get the Trivy exception file of the chart."""
        scanner = self.scanner('apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: example\n')
        scanner.finder.find.return_value = ['registry.example.com/team/api:2.4.1']
        scanner.exceptions.trivy_ignorefile.return_value = 'trivy-ignore.yaml'
        scanner.scan('example')
        self.assertEqual(self.trivy.image_scan.call_args.args[3], 'trivy-ignore.yaml')
        self.assertEqual(self.trivy.high_report.call_args.args[3], 'trivy-ignore.yaml')


if __name__ == '__main__':
    unittest.main()

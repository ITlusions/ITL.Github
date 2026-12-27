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
        gate = MagicMock()
        gate.level.return_value = 'basic'
        gate.lowering_problems.return_value = []
        gate.manifest_problems.return_value = []
        gate.scanner_problems.return_value = []
        return ChartScanner(self.root, config, renderer, self.trivy, self.kubescape, MagicMock(), MagicMock(), finder, gate)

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


if __name__ == '__main__':
    unittest.main()

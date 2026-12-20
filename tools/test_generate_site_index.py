#!/usr/bin/env python3
"""Tests for tools/generate-site-index.py."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

GENERATOR = Path(__file__).resolve().parent / "generate-site-index.py"


class GenerateSiteIndexTests(unittest.TestCase):
    def test_generates_dashboard_index_loading_manifest(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            output_path = Path(tmpdir) / "index.html"
            result = subprocess.run(
                [sys.executable, str(GENERATOR), str(output_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            content = output_path.read_text()
            self.assertIn("<title>OSAC Dashboards</title>", content)
            self.assertIn('fetch("dashboards.json")', content)
            self.assertIn('id="tools-cards"', content)


if __name__ == "__main__":
    unittest.main()

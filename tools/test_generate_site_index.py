#!/usr/bin/env python3
"""Tests for tools/generate-site-index.py."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

GENERATOR = Path(__file__).resolve().parent / "generate-site-index.py"


class GenerateSiteIndexTests(unittest.TestCase):
    def run_generator(self, presentations_dir: Path, output_path: Path):
        return subprocess.run(
            [sys.executable, str(GENERATOR), str(presentations_dir), str(output_path)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_generates_dashboard_and_valid_marp_presentation_cards(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            presentations_dir = tmp / "presentations"
            presentations_dir.mkdir()
            (presentations_dir / "valid.md").write_text(
                "---\nmarp: true\ntitle: 'A & B'\ndescription: 'Use <care>'\n---\n",
                encoding="utf-8",
            )
            (presentations_dir / "ignored.md").write_text(
                "---\nmarp: false\ntitle: Ignored\ndescription: Ignored\n---\n",
                encoding="utf-8",
            )
            output_path = tmp / "index.html"

            result = self.run_generator(presentations_dir, output_path)

            self.assertEqual(result.returncode, 0, result.stderr)
            content = output_path.read_text(encoding="utf-8")
            self.assertIn("<title>OSAC Dashboards</title>", content)
            self.assertIn('fetch("dashboards.json")', content)
            self.assertIn('id="tools-cards"', content)
            self.assertIn('href="presentations/valid.html"', content)
            self.assertIn("A &amp; B", content)
            self.assertIn("Use &lt;care&gt;", content)
            self.assertNotIn("presentations/ignored.html", content)

    def test_rejects_marp_presentations_without_required_metadata(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            presentations_dir = tmp / "presentations"
            presentations_dir.mkdir()
            (presentations_dir / "incomplete.md").write_text(
                "---\nmarp: true\ntitle: Incomplete\n---\n",
                encoding="utf-8",
            )
            output_path = tmp / "index.html"

            result = self.run_generator(presentations_dir, output_path)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("incomplete.md is missing frontmatter: description", result.stderr)
            self.assertFalse(output_path.exists())

    def test_rejects_presentations_with_unclosed_frontmatter(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            presentations_dir = tmp / "presentations"
            presentations_dir.mkdir()
            (presentations_dir / "unclosed.md").write_text(
                "---\nmarp: true\ntitle: Unclosed\n",
                encoding="utf-8",
            )
            output_path = tmp / "index.html"

            result = self.run_generator(presentations_dir, output_path)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unclosed.md has an unclosed frontmatter block", result.stderr)
            self.assertFalse(output_path.exists())


if __name__ == "__main__":
    unittest.main()

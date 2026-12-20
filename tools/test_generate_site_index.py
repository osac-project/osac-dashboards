#!/usr/bin/env python3
"""Tests for tools/generate-site-index.py."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

GENERATOR = Path(__file__).resolve().parent / "generate-site-index.py"


class GenerateSiteIndexTests(unittest.TestCase):
    def run_generator(
        self,
        presentations_dir: Path,
        output_path: Path,
        presentations_index: Path | None = None,
    ):
        cmd = [sys.executable, str(GENERATOR), str(presentations_dir), str(output_path)]
        if presentations_index is not None:
            cmd.extend(["--presentations-index", str(presentations_index)])
        return subprocess.run(
            cmd,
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
                "﻿---\nmarp: true # slides\ntitle: 'A & B'\ndescription: >-\n  Use <care>\n  always\n---\n",
                encoding="utf-8",
            )
            (presentations_dir / "release#1.md").write_text(
                '---\nmarp: true\ntitle: "Caf\\u00e9 #1"\ndescription: "# TODO"\n---\n',
                encoding="utf-8",
            )
            (presentations_dir / "ignored.md").write_text(
                "---\nmarp: false\ntitle: Ignored\ndescription: Ignored\n---\n",
                encoding="utf-8",
            )
            (presentations_dir / "empty-fm.md").write_text(
                "---\n---\nNotes\n",
                encoding="utf-8",
            )
            output_path = tmp / "index.html"
            presentations_index = tmp / "presentations_out" / "index.html"

            result = self.run_generator(
                presentations_dir, output_path, presentations_index=presentations_index
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            content = output_path.read_text(encoding="utf-8")
            self.assertIn("<title>OSAC Dashboards</title>", content)
            self.assertIn('fetch("dashboards.json")', content)
            self.assertIn('id="tools-cards"', content)
            self.assertIn('href="presentations/valid.html"', content)
            self.assertIn('href="presentations/release%231.html"', content)
            self.assertIn("Café #1", content)
            self.assertIn("# TODO", content)
            self.assertIn("A &amp; B", content)
            self.assertIn("Use &lt;care&gt; always", content)
            self.assertNotIn("presentations/ignored.html", content)
            self.assertNotIn("presentations/empty-fm.html", content)

            sub_content = presentations_index.read_text(encoding="utf-8")
            self.assertIn("<title>OSAC Presentations</title>", sub_content)
            self.assertIn('href="../"', sub_content)
            self.assertIn('href="valid.html"', sub_content)
            self.assertIn('href="release%231.html"', sub_content)
            self.assertIn("Use &lt;care&gt; always", sub_content)

    def test_rejects_reserved_index_presentation_basename(self):
        for body in (
            "---\nmarp: true\ntitle: Colliding\ndescription: Collides with landing page\n---\n",
            "# Ordinary Markdown without frontmatter\n",
        ):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                presentations_dir = tmp / "presentations"
                presentations_dir.mkdir()
                (presentations_dir / "index.md").write_text(body, encoding="utf-8")
                output_path = tmp / "index.html"

                result = self.run_generator(presentations_dir, output_path)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("reserved basename 'index'", result.stderr)
                self.assertFalse(output_path.exists())

    def test_rejects_marp_presentations_without_required_metadata(self):
        for body in (
            "---\nmarp: true\ntitle: Incomplete\n---\n",
            "---\nmarp: true\ntitle: Incomplete\ndescription: # TODO\n---\n",
        ):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                presentations_dir = tmp / "presentations"
                presentations_dir.mkdir()
                (presentations_dir / "incomplete.md").write_text(body, encoding="utf-8")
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

#!/usr/bin/env python3
"""Generate index.html (and optional presentations/index.html) for OSAC Dashboards."""

import argparse
import glob
import html
import os
import re
import sys
from urllib.parse import quote

PAGE_STYLES = """\
    * { margin: 0; padding: 0; box-sizing: border-box; }
    body {
      font-family: 'Red Hat Text', sans-serif;
      background: #f2f2f2;
      color: #151515;
      min-height: 100vh;
    }
    header {
      background: #151515;
      border-top: 4px solid #ee0000;
      padding: 32px 40px;
    }
    header h1 {
      font-family: 'Red Hat Display', sans-serif;
      color: #fff;
      font-size: 1.8em;
      font-weight: 700;
    }
    header p {
      color: #a0a0a0;
      margin-top: 6px;
      font-size: 0.95em;
    }
    header a {
      color: #ff6b6b;
      text-decoration: none;
    }
    header a:hover {
      text-decoration: underline;
    }
    .cards {
      max-width: 900px;
      margin: 40px auto;
      padding: 0 24px;
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
      gap: 20px;
    }
    .card {
      background: #fff;
      border-radius: 8px;
      padding: 28px 24px;
      text-decoration: none;
      color: inherit;
      border: 1px solid #e0e0e0;
      transition: box-shadow 0.15s, border-color 0.15s;
    }
    .card:hover {
      border-color: #ee0000;
      box-shadow: 0 4px 12px rgba(0,0,0,0.08);
    }
    .card h2 {
      font-family: 'Red Hat Display', sans-serif;
      font-size: 1.2em;
      margin-bottom: 8px;
      color: #ee0000;
    }
    .card p {
      font-size: 0.9em;
      color: #4d4d4d;
      line-height: 1.5;
    }
    .section-title {
      max-width: 900px;
      margin: 40px auto 12px;
      padding: 0 24px;
      font-family: 'Red Hat Display', sans-serif;
      font-size: 0.85em;
      text-transform: uppercase;
      letter-spacing: 2px;
      color: #707070;
    }"""


_YAML_SIMPLE_ESCAPES = {
    "0": "\0",
    "a": "\a",
    "b": "\b",
    "t": "\t",
    "\t": "\t",
    "n": "\n",
    "v": "\v",
    "f": "\f",
    "r": "\r",
    "e": "\x1b",
    " ": " ",
    '"': '"',
    "/": "/",
    "\\": "\\",
    "N": "\x85",
    "_": "\xa0",
    "L": " ",
    "P": " ",
}


def _decode_double_quoted(value: str) -> str:
    i = 1
    out: list[str] = []
    n = len(value)
    while i < n:
        ch = value[i]
        if ch == '"':
            return "".join(out)
        if ch == "\\" and i + 1 < n:
            esc = value[i + 1]
            if esc in _YAML_SIMPLE_ESCAPES:
                out.append(_YAML_SIMPLE_ESCAPES[esc])
                i += 2
                continue
            hex_len = {"x": 2, "u": 4, "U": 8}.get(esc)
            if hex_len and i + 2 + hex_len <= n:
                hex_digits = value[i + 2 : i + 2 + hex_len]
                if all(c in "0123456789abcdefABCDEF" for c in hex_digits):
                    out.append(chr(int(hex_digits, 16)))
                    i += 2 + hex_len
                    continue
            out.append(esc)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_scalar(raw: str) -> str:
    value = raw.strip()
    if not value:
        return ""
    if value[0] == '"':
        return _decode_double_quoted(value)
    if value[0] == "'":
        i = 1
        out: list[str] = []
        while i < len(value):
            ch = value[i]
            if ch == "'" and i + 1 < len(value) and value[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            if ch == "'":
                return "".join(out)
            out.append(ch)
            i += 1
        return "".join(out)
    if value.startswith("#"):
        return ""
    value = re.sub(r"\s+#.*$", "", value)
    return value.strip()


def parse_frontmatter(path: str) -> dict[str, str]:
    """Extract key-value pairs from a YAML frontmatter block (``---`` delimited)."""
    with open(path, encoding="utf-8-sig") as f:
        text = f.read()
    if not re.match(r"^---[ \t]*(?:\r?\n|$)", text):
        return {}
    block = re.match(r"^---[ \t]*\r?\n(?:(.*?)\r?\n)?---[ \t]*(?:\r?\n|$)", text, re.DOTALL)
    if not block:
        raise ValueError("has an unclosed frontmatter block")
    body = block.group(1) or ""
    fields: dict[str, str] = {}
    lines = body.splitlines()
    i = 0
    while i < len(lines):
        kv = re.match(r"^(\w[\w-]*):[ \t]*(.*)$", lines[i])
        if not kv:
            i += 1
            continue
        key = kv.group(1)
        raw_val = kv.group(2).strip()
        block_indicator = re.match(r"^([>|])([+-]?)(?:\s+#.*)?$", raw_val)
        if block_indicator:
            style = block_indicator.group(1)
            i += 1
            block_lines: list[str] = []
            indent: int | None = None
            while i < len(lines):
                line = lines[i]
                if not line.strip():
                    block_lines.append("")
                    i += 1
                    continue
                leading = len(line) - len(line.lstrip(" "))
                if leading == 0:
                    break
                if indent is None:
                    indent = leading
                block_lines.append(line[min(leading, indent) :])
                i += 1
            while block_lines and block_lines[-1] == "":
                block_lines.pop()
            if style == ">":
                fields[key] = " ".join(part.strip() for part in block_lines if part.strip())
            else:
                fields[key] = "\n".join(block_lines)
            continue
        fields[key] = _parse_scalar(raw_val)
        i += 1
    return fields


def card_html(href: str, title: str, description: str) -> str:
    return (
        f'    <a class="card" href="{html.escape(href, quote=True)}">\n'
        f"      <h2>{html.escape(title)}</h2>\n"
        f"      <p>{html.escape(description)}</p>\n"
        f"    </a>"
    )


def build_index_html(presentations: list[tuple[str, str, str]]) -> str:
    cards_markup = "".join(
        f"\n{card_html(f'presentations/{quote(slug, safe="")}.html', title, desc)}"
        for slug, title, desc in presentations
    )
    return f"""\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>OSAC Dashboards</title>
  <link href="https://fonts.googleapis.com/css2?family=Red+Hat+Display:wght@400;700&family=Red+Hat+Text:wght@400;500&display=swap" rel="stylesheet">
  <style>
{PAGE_STYLES}
  </style>
</head>
<body>
  <header>
    <h1>OSAC Dashboards</h1>
    <p>Pull request dashboards and presentations for OSAC working groups</p>
  </header>

  <div class="section-title">Dashboards</div>
  <div class="cards" id="tools-cards"><p style="color:#6a6e73">Loading dashboards...</p></div>

  <div class="section-title">Presentations</div>
  <div class="cards">{cards_markup}
  </div>

  <script>
    fetch("dashboards.json")
      .then(function(r) {{
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      }})
      .then(function(dashboards) {{
        var container = document.getElementById("tools-cards");
        if (!dashboards.length) {{
          container.innerHTML = '<p style="color:#6a6e73">No dashboards configured.</p>';
          return;
        }}
        container.innerHTML = "";
        dashboards.forEach(function(d) {{
          var a = document.createElement("a");
          a.className = "card";
          a.href = d.slug + "/";
          var h2 = document.createElement("h2");
          h2.textContent = d.title;
          var p = document.createElement("p");
          p.textContent = d.description;
          a.appendChild(h2);
          a.appendChild(p);
          container.appendChild(a);
        }});
      }})
      .catch(function() {{
        document.getElementById("tools-cards").innerHTML =
          '<p style="color:#6a6e73">Could not load dashboards.</p>';
      }});
  </script>
</body>
</html>
"""


def build_presentations_index_html(presentations: list[tuple[str, str, str]]) -> str:
    cards_markup = "".join(
        f"\n{card_html(f'{quote(slug, safe="")}.html', title, desc)}"
        for slug, title, desc in presentations
    )
    return f"""\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>OSAC Presentations</title>
  <link href="https://fonts.googleapis.com/css2?family=Red+Hat+Display:wght@400;700&family=Red+Hat+Text:wght@400;500&display=swap" rel="stylesheet">
  <style>
{PAGE_STYLES}
  </style>
</head>
<body>
  <header>
    <h1>OSAC Presentations</h1>
    <p><a href="../">&larr; Back to OSAC Dashboards</a></p>
  </header>

  <div class="section-title">Presentations</div>
  <div class="cards">{cards_markup}
  </div>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate index.html for the OSAC Dashboards GitHub Pages site."
    )
    parser.add_argument("presentations_dir", nargs="?", default="presentations")
    parser.add_argument("output_path", nargs="?", default="index.html")
    parser.add_argument(
        "--presentations-index",
        help="Optional output path for the presentations/index.html landing page",
    )
    args = parser.parse_args()

    presentations: list[tuple[str, str, str]] = []
    for md in sorted(glob.glob(os.path.join(args.presentations_dir, "*.md"))):
        slug = os.path.splitext(os.path.basename(md))[0]
        if slug.lower() == "index":
            print(
                f"error: {md} uses reserved basename 'index' (collides with presentations/index.html)",
                file=sys.stderr,
            )
            return 1
        try:
            fm = parse_frontmatter(md)
        except ValueError as error:
            print(f"error: {md} {error}", file=sys.stderr)
            return 1
        if fm.get("marp") != "true":
            continue
        missing = [k for k in ("title", "description") if not fm.get(k)]
        if missing:
            print(
                f"error: {md} is missing frontmatter: {', '.join(missing)}",
                file=sys.stderr,
            )
            return 1
        presentations.append((slug, fm["title"], fm["description"]))

    if not presentations:
        print("warning: no presentations found", file=sys.stderr)

    with open(args.output_path, "w", encoding="utf-8") as f:
        f.write(build_index_html(presentations))
    if args.presentations_index:
        parent = os.path.dirname(args.presentations_index)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(args.presentations_index, "w", encoding="utf-8") as f:
            f.write(build_presentations_index_html(presentations))
    print(f"wrote {args.output_path} with {len(presentations)} presentation(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

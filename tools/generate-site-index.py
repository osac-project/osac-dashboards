#!/usr/bin/env python3
"""Generate index.html for the OSAC Dashboards GitHub Pages site."""

import argparse
import glob
import html
import os
import re
import sys


def parse_frontmatter(path: str) -> dict[str, str]:
    """Extract key-value pairs from a YAML frontmatter block (``---`` delimited)."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    block = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    if not block:
        if text.startswith("---"):
            raise ValueError("has an unclosed frontmatter block")
        return {}
    fields: dict[str, str] = {}
    for line in block.group(1).splitlines():
        kv = re.match(r"^(\w[\w-]*):\s*(.+)$", line)
        if kv:
            value = kv.group(2).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            fields[kv.group(1)] = value
    return fields


def card_html(href: str, title: str, description: str) -> str:
    return (
        f'    <a class="card" href="{html.escape(href, quote=True)}">\n'
        f"      <h2>{html.escape(title)}</h2>\n"
        f"      <p>{html.escape(description)}</p>\n"
        f"    </a>"
    )


def build_index_html(presentation_cards: list[str]) -> str:
    cards_markup = "".join(f"\n{c}" for c in presentation_cards)
    return f"""\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>OSAC Dashboards</title>
  <link href="https://fonts.googleapis.com/css2?family=Red+Hat+Display:wght@400;700&family=Red+Hat+Text:wght@400;500&display=swap" rel="stylesheet">
  <style>
    * {{ margin: 0; padding: 0; box-sizing: border-box; }}
    body {{
      font-family: 'Red Hat Text', sans-serif;
      background: #f2f2f2;
      color: #151515;
      min-height: 100vh;
    }}
    header {{
      background: #151515;
      border-top: 4px solid #ee0000;
      padding: 32px 40px;
    }}
    header h1 {{
      font-family: 'Red Hat Display', sans-serif;
      color: #fff;
      font-size: 1.8em;
      font-weight: 700;
    }}
    header p {{
      color: #a0a0a0;
      margin-top: 6px;
      font-size: 0.95em;
    }}
    .cards {{
      max-width: 900px;
      margin: 40px auto;
      padding: 0 24px;
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
      gap: 20px;
    }}
    .card {{
      background: #fff;
      border-radius: 8px;
      padding: 28px 24px;
      text-decoration: none;
      color: inherit;
      border: 1px solid #e0e0e0;
      transition: box-shadow 0.15s, border-color 0.15s;
    }}
    .card:hover {{
      border-color: #ee0000;
      box-shadow: 0 4px 12px rgba(0,0,0,0.08);
    }}
    .card h2 {{
      font-family: 'Red Hat Display', sans-serif;
      font-size: 1.2em;
      margin-bottom: 8px;
      color: #ee0000;
    }}
    .card p {{
      font-size: 0.9em;
      color: #4d4d4d;
      line-height: 1.5;
    }}
    .section-title {{
      max-width: 900px;
      margin: 40px auto 12px;
      padding: 0 24px;
      font-family: 'Red Hat Display', sans-serif;
      font-size: 0.85em;
      text-transform: uppercase;
      letter-spacing: 2px;
      color: #707070;
    }}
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


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate index.html for the OSAC Dashboards GitHub Pages site."
    )
    parser.add_argument("presentations_dir", nargs="?", default="presentations")
    parser.add_argument("output_path", nargs="?", default="index.html")
    args = parser.parse_args()

    cards: list[str] = []
    for md in sorted(glob.glob(os.path.join(args.presentations_dir, "*.md"))):
        try:
            fm = parse_frontmatter(md)
        except ValueError as error:
            print(f"error: {md} {error}", file=sys.stderr)
            return 1
        if fm.get("marp") != "true":
            continue
        slug = os.path.splitext(os.path.basename(md))[0]
        missing = [k for k in ("title", "description") if not fm.get(k)]
        if missing:
            print(
                f"error: {md} is missing frontmatter: {', '.join(missing)}",
                file=sys.stderr,
            )
            return 1
        cards.append(card_html(f"presentations/{slug}.html", fm["title"], fm["description"]))

    if not cards:
        print("warning: no presentations found", file=sys.stderr)

    with open(args.output_path, "w", encoding="utf-8") as f:
        f.write(build_index_html(cards))
    print(f"wrote {args.output_path} with {len(cards)} presentation(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

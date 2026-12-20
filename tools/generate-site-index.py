#!/usr/bin/env python3
"""Generate index.html for the OSAC Dashboards GitHub Pages site."""

import sys


def build_index_html() -> str:
    return """\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>OSAC Dashboards</title>
  <link href="https://fonts.googleapis.com/css2?family=Red+Hat+Display:wght@400;700&family=Red+Hat+Text:wght@400;500&display=swap" rel="stylesheet">
  <style>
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
    }
  </style>
</head>
<body>
  <header>
    <h1>OSAC Dashboards</h1>
    <p>Pull request dashboards for OSAC working groups</p>
  </header>

  <div class="section-title">Dashboards</div>
  <div class="cards" id="tools-cards"><p style="color:#6a6e73">Loading dashboards...</p></div>

  <script>
    fetch("dashboards.json")
      .then(function(r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function(dashboards) {
        var container = document.getElementById("tools-cards");
        if (!dashboards.length) {
          container.innerHTML = '<p style="color:#6a6e73">No dashboards configured.</p>';
          return;
        }
        container.innerHTML = "";
        dashboards.forEach(function(d) {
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
        });
      })
      .catch(function() {
        document.getElementById("tools-cards").innerHTML =
          '<p style="color:#6a6e73">Could not load dashboards.</p>';
      });
  </script>
</body>
</html>
"""


def main() -> int:
    output_path = sys.argv[1] if len(sys.argv) > 1 else "index.html"
    with open(output_path, "w") as f:
        f.write(build_index_html())
    print(f"wrote {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

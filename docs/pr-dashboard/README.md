# PR dashboard

This directory holds the static pull-request dashboard template for
`osac-project/osac-dashboards`. The GitHub Pages workflow at
`.github/workflows/publish-site.yml` publishes all configured dashboards using
this template.

`tools/pr-notify/` generates `data.json` for each configured dashboard and
`dashboards.json` for the site index. The workflow uses the built-in
`GITHUB_TOKEN` to read public repositories; no credentials belong in this
directory.

The dashboard template and its `.nojekyll` marker are source files. Generated
`data.json` files and assembled site output are deployment artifacts and are
not committed.

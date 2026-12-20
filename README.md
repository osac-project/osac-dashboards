> [!WARNING]
> Be mindful of the content you commit to this repository. Do not commit any
> material containing Red Hat confidential content, including information about
> future product development plans.

# OSAC Dashboards

GitHub Pages dashboards for OSAC working groups, published at
https://osac-project.github.io/osac-dashboards/.

## Dashboards

- **OSAC PR Dashboard:** https://osac-project.github.io/osac-dashboards/pr-dashboard/
- **Storage WG PR Dashboard:** https://osac-project.github.io/osac-dashboards/storage-pr-dashboard/
- **Connectivity & Fabric WG PR Dashboard:** https://osac-project.github.io/osac-dashboards/connectivity-pr-dashboard/
- **Storage PR Kanban (pilot):** https://osac-project.github.io/osac-dashboards/storage-pr-kanban/

## Local verification

```bash
python3 -m unittest discover -s tools/pr-notify -p 'test_*.py'
python3 tools/test_generate_site_index.py
node tools/test_pr_dashboard.js
```

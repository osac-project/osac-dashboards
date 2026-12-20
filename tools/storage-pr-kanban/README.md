# Storage PR Kanban tools

This is an independent GitHub-only pilot for `/osac-dashboards/storage-pr-kanban/`.
It does not use the existing dashboard's data model or generated output.
See the [public projection contract and limits](../../docs/storage-pr-kanban/README.md).

## Run the focused checks

From the repository root, with Python 3.13 or newer:

```bash
python3 -m venv .artifacts/storage-kanban-venv
.artifacts/storage-kanban-venv/bin/python -m pip install -r tools/storage-pr-kanban/requirements.txt
.artifacts/storage-kanban-venv/bin/python -m unittest discover -s tools/storage-pr-kanban -p 'test_*.py'
```

The suite uses synthetic GitHub transports and temporary site directories.
It exercises scope filtering, a distinct merge query/window, projection,
schema validation, rendering and the actual site assembler. It also checks
private-metadata rejection, unavailable versus empty, exact queue binding,
public team boundaries, fixture/publication separation, rollback, and unchanged
legacy dashboard files. It does not qualify a credential or contact GitHub.

### Browser filter checks

The UI test exercises generated HTML from the actual fixture assembler, plus
synthetic variants rendered through the same renderer. From the repository
root, with the Python environment above and Node.js available:

```bash
npm install --prefix .artifacts/storage-kanban-browser --no-save playwright@1.66.1 axe-core@4.14.1
.artifacts/storage-kanban-browser/node_modules/.bin/playwright install chromium
NODE_PATH="$PWD/.artifacts/storage-kanban-browser/node_modules" \
  PYTHON="$PWD/.artifacts/storage-kanban-venv/bin/python" \
  node tools/storage-pr-kanban/test_filters.cjs
```

Dependencies are for tests only. Once installed, the browser checks use only
fictional local files and block HTTP requests. They cover all three modes,
case-insensitive choices, overlapping roles, team exclusion, unknown/partial/
empty data, native radio-chip selection and keyboard focus, visible counts,
unchanged queue evidence, and Everyone restoration. They check desktop and
320/390px mobile layouts, touch interaction, accessibility and the no-script
fallback. An 83-user synthetic variant tests a long list and maximum-length
login, local search, keyboard navigation past nonmatching choices, and clearing
search without changing the selected user or work mode.
Set `KANBAN_TEST_OUTPUT` to a separate preview directory to save screenshots.
The test creates temporary fixture files and removes them when it finishes.

## Build a fictional preview

These commands use the same assembler as the Pages workflow. They do not
collect live data, deploy, or require credentials. Run from the repository root:

```bash
kanban_preview="$PWD/.artifacts/storage-kanban-fixture"
mkdir -p "$kanban_preview"
python3 -c 'import json,sys; from pathlib import Path; Path(sys.argv[1]).write_text(json.dumps([]))' "$kanban_preview/dashboards.json"
.artifacts/storage-kanban-venv/bin/python tools/storage-pr-kanban/publish.py \
  --site-root "$kanban_preview" \
  --fixture tools/storage-pr-kanban/fixtures/demo.json --allow-fixture
```

Open `.artifacts/storage-kanban-fixture/storage-pr-kanban/index.html` directly.
The fixture identifies every observation as fictional, disables example PR
links, and displays all cards without scripts or external assets. The script
for its user and work-mode chips is bundled inline with an exact CSP hash.
Search for long user lists runs locally; it makes no requests and stores no
preferences. The output package has
`index.html`, `data.json` and `schema.json`. The source template itself contains
only unavailable states until assembly.

Use a fresh preview directory: the initialization command above replaces its
manifest. Never initialize a real `_site/dashboards.json` this way.

## Exercise the live publication data path later

This is a later validation procedure, not a claim that live collection has
been qualified. Use the intended GitHub CLI credential, without printing it.
The existing [Publish site workflow](../../.github/workflows/publish-site.yml)
builds legacy dashboards, presentations and OpenAPI first. Stop after its
**Assemble site** step to obtain `_site` and the existing manifest. Do not run
upload or deploy during validation.

From the repository root, after installing the dependencies:

```bash
kanban_until=$(date -u +%Y-%m-%dT%H:%M:%SZ)
kanban_since=$(date -u -d '7 days ago' +%Y-%m-%dT%H:%M:%SZ)
.artifacts/storage-kanban-venv/bin/python tools/storage-pr-kanban/publish.py \
  --site-root _site --live --since "$kanban_since" --until "$kanban_until"
```

This runs `collect_snapshot` → `project_pull_request` → schema/semantic checks
→ static renderer → isolated assembly, the same call path as the workflow.
The window is inclusive and stored as UTC instants. The assembler adds one
`storage-pr-kanban` entry to `dashboards.json`; the existing site index already
loads that manifest. It leaves the main index and every other dashboard file
unchanged. Its writes are staged outside `_site`; a manifest-write failure
rolls back the pilot directory.

Before any later publication, compare hashes of all pre-existing site files
except `dashboards.json`, and compare the other manifest entries semantically.
Inspect both new `data.json` and generated HTML for unexpected public scope or
metadata. Reject raw responses, bodies, assignees, team rosters, private team
associations, unknown fields, and fixture data. Run the focused tests above;
their synthetic failure cases enforce these boundaries. Independently run the
same live schema gate on the assembled file:

```bash
.artifacts/storage-kanban-venv/bin/python - <<'PY'
import json
from pathlib import Path
import sys
sys.path.insert(0, 'tools/storage-pr-kanban')
from projection import validate_snapshot
snapshot = json.loads(Path('_site/storage-pr-kanban/data.json').read_text())
validate_snapshot(snapshot)  # Rejects fixtures; no allow_fixture here.
assert snapshot['mode'] == 'live'
print('Public schema and live-mode checks passed; review source evidence separately.')
PY
```

Check observed queue positions against public GitHub for the same repo, base,
PR and timestamp; do not compare unrelated queues or infer a rank from CI.
Check requested reviewers, base rules, classic protection availability and
custom CI evidence separately. Verify desktop/mobile rendering and the new
index link through the assembled site. Full hosted workflow execution, the
intended credential, rate limits and Pages remain external qualification gates.

## Scope and failure behavior

The default is the unchanged
[`config.storage.example.toml`](../pr-notify/config.storage.example.toml).
It reuses `resolve_effective_author` for comparison with the existing Storage
dashboard and discards the attribution body. No author/team roster is exported.
Use an explicit reviewed `--scope PATH` with nonempty `repos` and
`filter_authors` for a different pilot scope. A repeatable
`--include-pr OWNER/REPO#NUMBER` adds a specific dependency across authors;
its repository must already be in that explicit scope. The public visibility
gate still applies. An empty or invalid scope never silently widens collection.

Repository visibility probes (initial and final `GET /repos/<owner>/<repo>`) and
open-PR `requested_reviewers` reads are strictly anonymous and never use
credentials. Repository probes require the matching full name, `private: false`,
and explicit `visibility: public`. Every exported team request is anonymously
corroborated. Merged PRs skip `requested_reviewers`. The v1 data retains an
unavailable observation with a null value, and the board derives “not
applicable” from the merged lane. Once a repository is proven
public, PR lists, PR details, changed paths, reviews, policy, base CODEOWNERS,
and GraphQL queries use the available GitHub credential. In Actions, the
workflow passes `secrets.GITHUB_TOKEN` as `GH_TOKEN`. REST sends it directly
and GraphQL uses `gh api graphql`. The token's granted permissions are scoped
to the workflow repository. Cross-repository GraphQL and classic protection
availability depend on GitHub's permissions and must be verified in Actions.
GraphQL identities are withheld
unless corroborated by REST requests. Negative privacy evidence still withholds
a team when the GraphQL connection is truncated. The repository is re-checked
anonymously before export; if the final check cannot prove public visibility,
that repository is omitted. Allowlisted PR URLs are emitted only after a
successful PR projection. No roster endpoint is called. Nonempty review-team
representations remain unavailable because their public association is not
established.

Ordinary reads have up to 15 seconds per request, a shared 180-second
collection budget and bounded pagination. The collector checks initial
visibility, reads open and recent merge lists across the scope, and fetches
the selected PR details. It
attempts anonymous pending reviews for every open card before GraphQL, review
history, changed paths, policies or CODEOWNERS. Each configured repository
reserves one anonymous request and up to five seconds for its final probe.
The four configured repositories reserve 20 seconds, leaving 160 seconds for
ordinary reads and 60 seconds in the four-minute Pages step for local work
outside the request budget, including validation and writing the site files.
The deterministic timing test uses four repositories with 16 open and eight
merged PRs. It completes the primary and pending-review reads in 74 seconds,
leaving 86 seconds of ordinary-read headroom for enrichment.
These are simulated timings. REST uses a socket timeout, and actual latency,
credential permissions and anonymous quota vary independently.
The anonymous request allowance starts at 60 and is lowered by
`X-RateLimit-Remaining` responses. A shared IP's
other callers or a failed request can still exhaust that allowance; if the
final check cannot prove public visibility, that repository is omitted.
No cached initial visibility substitutes for the final check.

The live assembler logs one line per configured repository in scope order,
with visibility outcomes, primary and enrichment failure classes, and pending
review coverage counts. Repositories withheld at either visibility check
report only visibility outcomes. The logs include no repository or PR
identifiers, response bodies, or raw diagnostics.

Truncation, denial, malformed evidence and missing positions must
not be interpreted as empty or successful. Expected GitHub failures preserve
safe PR cards where evidence permits, with unavailable fields. Invalid output
fails before assembly. The two optional pilot steps in the existing publishing
workflow isolate installation/collection failures from legacy dashboards.
There is no new schedule or changed schedule expression.
The generic dashboard copy step excludes the pilot route, so a stray fixture
or rejected `docs/storage-pr-kanban/data.json` cannot bypass the live assembler.

`--fixture` requires `--allow-fixture`, accepts only `mode: fixture`, and is
refused inside the existing `Publish site` workflow. The production path uses
`--live`, never accepts a fixture file, and rejects fixture acknowledgment.
Fixture checks must remain in the test job or a separate local preview.

## Files

| File | Boundary |
| --- | --- |
| `github_client.py` | Bounded reads; anonymous probes never use credentials |
| `collect.py` | Existing scope, separate open/merged reads and public evidence |
| `projection.py` | Strict field projection, unknowns and source binding |
| `render.py` | Escaped, standalone rendering with a no-script default |
| `docs/storage-pr-kanban/filter.js` | Local user/role filtering of projected identities only |
| `publish.py` | Local site assembly only; no remote writes |
| `fixtures/demo.json` | Entirely fictional schema-valid smoke data |

Use `collect.py --since ... --until ... --output PATH` to inspect only the
public projection, or `render.py --data PATH --output PATH` for only rendering.
Rendering a fixture additionally requires `--allow-fixture`.

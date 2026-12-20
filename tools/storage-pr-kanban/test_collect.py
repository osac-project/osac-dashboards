"""Scope and failure contracts using a synthetic GitHub transport."""

import base64
from contextlib import redirect_stderr
from copy import deepcopy
from datetime import datetime, timezone
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from collect import collect_snapshot, load_scope, main
from github_client import GitHubClient, GitHubUnavailable
from projection import validate_snapshot
from test_support import AT, BASE, HEAD, REPO, graph, pull

FAKE_GH_TOKEN = "fake-placeholder-value"

NOW = datetime(2026, 12, 17, 14, tzinfo=timezone.utc)
SINCE = datetime(2026, 12, 10, 14, tzinfo=timezone.utc)
REPOS = [REPO, "example-storage/frontend", "example-storage/tests", "example-storage/proposals"]


class FakeGitHub:
    def __init__(self):
        self.open = [pull()]
        self.closed = []
        self.calls = []
        self.visibility = "public"
        self.fail_graphql = False
        self.fail_closed = False

    def get(self, endpoint, *, public=False, final_check=False):
        self.calls.append((endpoint, public))
        path = urlsplit(endpoint).path
        if path == f"repos/{REPO}":
            return {"full_name": REPO, "visibility": self.visibility, "private": self.visibility != "public"}
        if path.endswith("requested_reviewers"):
            return {"users": [], "teams": []}
        if "/rules/branches/" in path:
            return []
        if path.endswith("protection"):
            raise GitHubUnavailable(401)
        if path.endswith("contents/CODEOWNERS"):
            return {"encoding": "base64", "content": base64.b64encode(b"* @example-storage/maintainers\n").decode()}
        if "/contents/" in path:
            raise GitHubUnavailable(404)
        if "/pulls/" in path:
            return deepcopy(next(p for p in self.open + self.closed if str(p["number"]) == path.rsplit("/", 1)[1]))
        raise AssertionError(endpoint)

    def paginate(self, endpoint, *, public=False, updated_since=None):
        self.calls.append((endpoint, public))
        parts = urlsplit(endpoint)
        query = parse_qs(parts.query)
        if parts.path.endswith("/pulls"):
            if query.get("state") == ["closed"]:
                if self.fail_closed:
                    raise GitHubUnavailable(503)
                return deepcopy(self.closed)
            return deepcopy(self.open)
        if parts.path.endswith("/files"):
            return [{"filename": "driver/main.py", "status": "modified"}]
        if parts.path.endswith("/reviews"):
            return []
        raise AssertionError(endpoint)

    def graphql(self, query, variables):
        self.calls.append(("graphql", variables))
        if self.fail_graphql:
            raise GitHubUnavailable(403)
        return graph(variables["number"])


class CollectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / "scope.toml"
        self.config.write_text(f'repos = ["{REPO}"]\nfilter_authors = ["fixture-contributor"]\n')
        self.client = FakeGitHub()

    def snapshot(self, **kwargs):
        return collect_snapshot(self.client, load_scope(self.config, **kwargs), SINCE, NOW, clock=lambda: NOW)

    def test_slow_first_repo_enrichment_cannot_starve_primary_or_requests(self):
        elapsed = 0
        calls = []

        def request(endpoint, *, public=False, final_check=False, updated_since=None):
            nonlocal elapsed
            path = urlsplit(endpoint).path
            repo = "/".join(path.split("/")[1:3])
            repository = {"full_name": repo, "private": False, "visibility": "public"}
            pr = pull(base={"ref": "main", "sha": BASE, "repo": repository})
            calls.append((endpoint, public, final_check))
            if elapsed >= 160 and not final_check:
                raise GitHubUnavailable()
            if path == f"repos/{repo}":
                return repository
            if path.endswith("/pulls"):
                return [pr] if "state=open" in endpoint else []
            if path.endswith("/pulls/701"):
                return pr
            if path.endswith("/requested_reviewers"):
                return {"users": [{"login": "reviewer"}], "teams": []}
            raise GitHubUnavailable(404)

        def graphql(query, variables):
            nonlocal elapsed
            calls.append(("graphql", False, False))
            elapsed = 160
            raise GitHubUnavailable()

        with (patch.object(self.client, "get", side_effect=request),
              patch.object(self.client, "paginate", side_effect=request),
              patch.object(self.client, "graphql", side_effect=graphql)):
            scope = {"repos": REPOS, "authors": {"fixture-contributor"}, "included": set()}
            result = collect_snapshot(self.client, scope, SINCE, NOW, clock=lambda: NOW)

        self.assertEqual(result["scope"]["repositories"], REPOS)
        self.assertEqual(result["open_pull_requests"], {"status": "known", "count": 4})
        self.assertEqual(result["recent_merges"]["count"], 0)
        self.assertEqual(result["availability"], "known")
        self.assertTrue(all(card["review_requests"]["status"] == "known" for card in result["cards"]))
        first_optional = next(i for i, (path, _, _) in enumerate(calls) if path == "graphql")
        self.assertEqual([path for path, public, _ in calls[:first_optional]
                          if public and path.endswith("/requested_reviewers")],
                         [f"repos/{repo}/pulls/701/requested_reviewers" for repo in REPOS])
        self.assertEqual([path for path, public, final in calls if public and final],
                         [f"repos/{repo}" for repo in REPOS])

    def test_storage_budget_preserves_primary_and_pending_review_headroom(self):
        scope = {"repos": REPOS, "authors": {"fixture-contributor"}, "included": set()}

        def replay(budget_options):
            elapsed = 0
            enrichment_started = None
            initial_probes = set()
            final_probes = 0

            def respond(endpoint, *, timeout, token=None, observe_public_quota=False):
                nonlocal elapsed, final_probes
                parts = urlsplit(endpoint)
                repo = "/".join(parts.path.split("/")[1:3])
                identity = {"full_name": repo, "private": False, "visibility": "public"}

                def row(number):
                    merged = number >= 705
                    return pull(number, base={"ref": "main", "sha": BASE, "repo": identity},
                                state="closed" if merged else "open", merged_at=AT if merged else None)

                if parts.path == f"repos/{repo}":
                    self.assertTrue(observe_public_quota)
                    if repo in initial_probes:
                        final_probes += 1
                        self.assertEqual(timeout, 5)
                        duration = 5
                    else:
                        initial_probes.add(repo)
                        duration = 1
                    data = identity
                elif parts.path.endswith("/pulls"):
                    closed = parse_qs(parts.query)["state"] == ["closed"]
                    duration, data = 1.25, [row(n) for n in (range(705, 707) if closed else range(701, 705))]
                elif parts.path.endswith("/requested_reviewers"):
                    self.assertTrue(observe_public_quota)
                    duration, data = 1.5, {"users": [], "teams": []}
                elif parts.path.rsplit("/", 1)[1].isdigit():
                    duration, data = 1.5, row(int(parts.path.rsplit("/", 1)[1]))
                else:
                    elapsed += timeout
                    raise GitHubUnavailable(failure="timeout")

                elapsed += min(duration, timeout)
                if duration > timeout:
                    raise GitHubUnavailable(failure="timeout")
                return data

            def optional_query(cmd, *, timeout, **kwargs):
                nonlocal elapsed, enrichment_started
                if enrichment_started is None:
                    enrichment_started = elapsed
                elapsed += timeout
                raise subprocess.TimeoutExpired(cmd, timeout)

            with (patch.dict("os.environ", {"GH_TOKEN": FAKE_GH_TOKEN}, clear=True),
                  patch("github_client.time.monotonic", side_effect=lambda: elapsed),
                  patch("github_client.subprocess.run", side_effect=optional_query)):
                client = GitHubClient(final_checks=len(REPOS), **budget_options)
                with patch.object(client, "_http_get", side_effect=respond):
                    data = collect_snapshot(client, scope, SINCE, NOW, clock=lambda: NOW)
            self.assertEqual(final_probes, 4)
            self.assertEqual(data["open_pull_requests"], {"status": "known", "count": 16})
            self.assertEqual(data["recent_merges"]["count"], 8)
            known_reviews = sum(card["review_requests"]["status"] == "known" for card in data["cards"])
            return known_reviews, enrichment_started, elapsed

        # 4 initial probes, 8 list reads, 24 details, then 16 pending reviewer reads.
        self.assertEqual(replay({"budget_seconds": 90}), (13, None, 90))
        self.assertEqual(replay({}), (16, 74, 180))

    def test_scope_filters_authors_and_fetches_recent_merges_distinctly(self):
        self.client.open.append(pull(702, user={"login": "outside-author"}))
        self.client.closed = [pull(703, state="closed", merged_at=AT), pull(704, state="closed", merged_at="2026-12-01T00:00:00Z"), pull(705, state="closed", merged_at=None)]
        result = self.snapshot()
        self.assertEqual([card["number"] for card in result["cards"]], [701, 703])
        merged_card = next(card for card in result["cards"] if card["number"] == 703)
        self.assertEqual(merged_card["review_requests"]["status"], "unavailable")
        self.assertIsNone(merged_card["review_requests"]["value"])
        self.assertEqual(result["recent_merges"]["since"], "2026-12-10T14:00:00Z")
        self.assertEqual(result["recent_merges"]["until"], AT)
        states = [parse_qs(urlsplit(endpoint).query).get("state") for endpoint, _ in self.client.calls if urlsplit(endpoint).path.endswith("/pulls")]
        self.assertIn(["open"], states)
        self.assertIn(["closed"], states)
        validate_snapshot(result)

    def test_effective_author_compatibility_does_not_export_attribution_body(self):
        self.client.open = [pull(user={"login": "redhat-chai-bot"}, body="@fixture-contributor requested via an external source\nDO_NOT_EXPORT_BODY")]
        result = self.snapshot()
        self.assertEqual(len(result["cards"]), 1)
        self.assertNotIn("DO_NOT_EXPORT_BODY", str(result))
        self.assertEqual(result["cards"][0]["author"]["value"], "redhat-chai-bot")
        self.assertEqual(result["cards"][0]["author"]["observed_at"], AT)
        self.assertFalse(any('/users/' in endpoint or '/members' in endpoint
                             for endpoint, _ in self.client.calls))

    def test_explicit_pr_allowlist_can_include_a_dependency_across_authors(self):
        self.client.open = [pull(user={"login": "outside-author"})]
        self.assertEqual(self.snapshot()["cards"], [])
        result = self.snapshot(include_prs=[f"{REPO}#701"])
        self.assertEqual(len(result["cards"]), 1)
        self.assertEqual(result["scope"]["included_prs"], [f"https://github.com/{REPO}/pull/701"])

    def test_unobservable_allowlist_identity_is_not_exported(self):
        original_get = self.client.get

        def get(endpoint, **kwargs):
            if endpoint == f"repos/{REPO}/pulls/712":
                raise GitHubUnavailable(404)
            return original_get(endpoint, **kwargs)

        with patch.object(self.client, "get", side_effect=get):
            data = self.snapshot(include_prs=[f"{REPO}#712"])
        self.assertEqual(data["scope"]["included_prs"], [])
        self.assertNotIn("/pull/712", str(data))
        self.assertEqual(data["open_pull_requests"]["status"], "unavailable")
        self.assertEqual(data["recent_merges"]["status"], "unavailable")

    def test_public_allowlist_fetches_dependency_missing_from_lists(self):
        original_get = self.client.get

        def get(endpoint, **kwargs):
            if endpoint == f"repos/{REPO}/pulls/712":
                self.assertFalse(kwargs.get("public", False))
                return pull(712, user={"login": "fixture-other"})
            return original_get(endpoint, **kwargs)

        with patch.object(self.client, "get", side_effect=get):
            data = self.snapshot(include_prs=[f"{REPO}#712"])
        self.assertEqual([c["number"] for c in data["cards"]], [701, 712])
        self.assertEqual(data["scope"]["included_prs"], [f"https://github.com/{REPO}/pull/712"])

    def test_enrichment_failure_preserves_public_cards_with_unknown_fields(self):
        self.client.fail_graphql = True
        result = self.snapshot()
        self.assertEqual(len(result["cards"]), 1)
        self.assertEqual(result["cards"][0]["queue"]["status"], "unavailable")
        self.assertEqual(result["cards"][0]["review_requests"]["value"], [])
        validate_snapshot(result)

    def test_primary_cards_and_final_visibility_survive_authenticated_reads(self):
        backend = self.client
        backend.open = [pull(number) for number in range(701, 716)]
        self.client = GitHubClient()
        requests = []
        logs = []

        def respond(request, timeout):
            endpoint = request.full_url.removeprefix("https://api.github.com/")
            auth = "Authorization" in request.headers
            requests.append((endpoint, auth))
            path = urlsplit(endpoint).path
            if path.endswith("/protection"):
                raise HTTPError(request.full_url, 403, "PRIVATE_ERROR_MARKER", {}, io.BytesIO(b"PRIVATE_ERROR_BODY"))
            if path.endswith(("/pulls", "/files", "/reviews")):
                data = backend.paginate(endpoint, public=not auth)
            else:
                data = backend.get(endpoint, public=not auth)
            response = io.BytesIO(json.dumps(data).encode())
            response.headers = {"X-RateLimit-Remaining": "58" if not auth else "999"}
            return response

        graph_denied = subprocess.CompletedProcess([], 1, '{"message": "GRAPHQL_BODY_MARKER"}', "gh: Forbidden (HTTP 403)")
        with patch.dict("os.environ", {"GH_TOKEN": FAKE_GH_TOKEN, "GITHUB_ACTIONS": "true"}, clear=True), \
                patch.object(self.client.opener, "open", side_effect=respond), \
                patch("github_client.subprocess.run", return_value=graph_denied) as gh:
            result = collect_snapshot(self.client, load_scope(self.config), SINCE, NOW,
                                      clock=lambda: NOW, report=logs.append)
        self.assertEqual(len(result["cards"]), 15)
        self.assertEqual(result["open_pull_requests"], {"status": "known", "count": 15})
        self.assertEqual(result["availability"], "known")
        anonymous = [ep for ep, auth in requests if not auth]
        authenticated = [ep for ep, auth in requests if auth]
        self.assertEqual(anonymous.count(f"repos/{REPO}"), 2)
        self.assertTrue(all(ep == f"repos/{REPO}" or ep.endswith("/requested_reviewers") for ep in anonymous))
        self.assertTrue(authenticated)
        self.assertTrue(all(call.args[0] == ["gh", "api", "--hostname", "github.com", "graphql", "--input", "-"]
                            for call in gh.call_args_list))
        self.assertEqual(gh.call_count, 15)
        self.assertIn("enrichment=denied:16", logs[0])
        self.assertIn("reviews_known/partial/unavailable=15/0/0", logs[0])
        for withheld in ("PRIVATE_ERROR_MARKER", "PRIVATE_ERROR_BODY", "GRAPHQL_BODY_MARKER", FAKE_GH_TOKEN):
            self.assertNotIn(withheld, json.dumps(result) + "\n".join(logs))
        first_optional = next(i for i, (ep, _) in enumerate(requests) if ep.endswith("/requested_reviewers"))
        self.assertLess(next(i for i, (ep, _) in enumerate(requests) if ep == f"repos/{REPO}/pulls/715"), first_optional)
        validate_snapshot(result)

    def test_unavailable_final_visibility_still_discards_collected_cards(self):
        original_get = self.client.get
        probes = 0

        def get(endpoint, **kwargs):
            nonlocal probes
            if endpoint == f"repos/{REPO}":
                probes += 1
                if probes == 2:
                    raise GitHubUnavailable(429)
            return original_get(endpoint, **kwargs)

        with patch.object(self.client, "get", side_effect=get):
            data = self.snapshot(include_prs=[f"{REPO}#701"])
        self.assertEqual(probes, 2)
        self.assertEqual(data["cards"], [])
        self.assertEqual(data["scope"]["repositories"], [])
        self.assertEqual(data["scope"]["included_prs"], [])
        self.assertEqual(data["availability"], "unavailable")

    def test_changed_file_evidence_requires_matching_public_revision_rechecks(self):
        original_get = self.client.get
        for phase in (2, 3):
            for change in ("head", "base_sha", "base_ref", "count", "unavailable"):
                with self.subTest(phase=phase, change=change):
                    reads = 0

                    def get(endpoint, **kwargs):
                        nonlocal reads
                        value = original_get(endpoint, **kwargs)
                        if endpoint == f"repos/{REPO}/pulls/701":
                            reads += 1
                            if reads == phase:
                                if change == "unavailable":
                                    raise GitHubUnavailable(503)
                                if change == "head":
                                    value["head"]["sha"] = "c" * 40
                                elif change == "base_sha":
                                    value["base"]["sha"] = "d" * 40
                                elif change == "base_ref":
                                    value["base"]["ref"] = "release/1"
                                else:
                                    value["changed_files"] = 2
                        return value

                    with patch.object(self.client, "get", side_effect=get):
                        card = self.snapshot()["cards"][0]
                    self.assertEqual(card["head_sha"], HEAD)
                    self.assertEqual(card["ci"]["value"], "SUCCESS")
                    self.assertEqual(card["owner_groups"]["status"], "unavailable")
                    self.assertIsNone(card["owner_groups"]["value"])
                    self.assertEqual(card["required_group_status"], "not_verified")

    def test_stable_file_revision_retains_owner_evidence(self):
        card = self.snapshot()["cards"][0]
        self.assertEqual(card["owner_groups"]["status"], "known")
        self.assertEqual(card["owner_groups"]["value"][0]["paths"], ["driver/main.py"])
        self.assertIn(BASE, card["owner_groups"]["value"][0]["source"])

    def test_invalid_codeowners_degrades_without_falling_through_precedence(self):
        original_get = self.client.get
        for content in (None, "unavailable", {"encoding": "base64", "content": None},
                        {"encoding": "base64", "content": "ordinary non-base64 content"}):
            with self.subTest(content=content):
                self.client.calls.clear()

                def get(endpoint, **kwargs):
                    if urlsplit(endpoint).path.endswith("contents/.github/CODEOWNERS"):
                        return content
                    return original_get(endpoint, **kwargs)

                with patch.object(self.client, "get", side_effect=get):
                    result = self.snapshot()
                self.assertEqual(len(result["cards"]), 1)
                self.assertEqual(result["cards"][0]["owner_groups"]["status"], "unavailable")
                self.assertFalse(any("/contents/CODEOWNERS" in endpoint for endpoint, _ in self.client.calls))

    def test_directory_codeowners_candidate_can_use_the_next_file(self):
        original_get = self.client.get
        for directory in ([], [{"type": "file", "name": "readme.md"}], {"type": "dir"}):
            with self.subTest(directory=directory):
                def get(endpoint, **kwargs):
                    if urlsplit(endpoint).path.endswith("contents/.github/CODEOWNERS"):
                        return directory
                    return original_get(endpoint, **kwargs)

                with patch.object(self.client, "get", side_effect=get):
                    card = self.snapshot()["cards"][0]
                self.assertEqual(card["owner_groups"]["status"], "known")
                self.assertTrue(card["owner_groups"]["value"][0]["source"].endswith("/CODEOWNERS#L1"))

    def test_wrapped_base64_codeowners_remains_supported(self):
        original_get = self.client.get

        def get(endpoint, **kwargs):
            if urlsplit(endpoint).path.endswith("contents/.github/CODEOWNERS"):
                encoded = base64.b64encode(b"* @example-storage/maintainers\n").decode()
                return {"type": "file", "encoding": "base64", "content": encoded[:20] + "\n" + encoded[20:] + "\n"}
            return original_get(endpoint, **kwargs)

        with patch.object(self.client, "get", side_effect=get):
            self.assertEqual(self.snapshot()["cards"][0]["owner_groups"]["status"], "known")

    def test_repo_visibility_probes_are_anonymous_and_pr_reads_use_token(self):
        self.snapshot()
        rest_calls = [(endpoint, public) for endpoint, public in self.client.calls if endpoint != "graphql"]
        self.assertTrue(rest_calls)
        repo_probes = [(ep, pub) for ep, pub in rest_calls if ep == f"repos/{REPO}"]
        request_reads = [(ep, pub) for ep, pub in rest_calls if ep.endswith("/requested_reviewers")]
        other_reads = [(ep, pub) for ep, pub in rest_calls if ep != f"repos/{REPO}" and not ep.endswith("/requested_reviewers")]
        self.assertEqual(repo_probes, [(f"repos/{REPO}", True), (f"repos/{REPO}", True)])
        self.assertTrue(request_reads)
        self.assertTrue(all(pub is True for _, pub in request_reads))
        self.assertTrue(other_reads)
        self.assertTrue(all(pub is False for _, pub in other_reads))
        original_get = self.client.get

        def unavailable_pr(endpoint, **kwargs):
            if endpoint == f"repos/{REPO}/pulls/701":
                raise GitHubUnavailable(404)
            return original_get(endpoint, **kwargs)

        with patch.object(self.client, "get", side_effect=unavailable_pr):
            data = self.snapshot()
        self.assertEqual(data["cards"], [])
        self.assertEqual(data["open_pull_requests"]["status"], "unavailable")

    def test_merged_fetch_failure_is_not_a_known_empty_recent_merge_window(self):
        self.client.fail_closed = True
        result = self.snapshot()
        self.assertEqual(result["availability"], "partial")
        self.assertEqual(result["recent_merges"]["status"], "unavailable")
        self.assertEqual(result["open_pull_requests"]["status"], "known")

    def test_private_repository_is_not_exported_or_enriched(self):
        self.client.visibility = "private"
        result = self.snapshot()
        self.assertEqual(result["cards"], [])
        self.assertEqual(result["scope"]["repositories"], [])
        self.assertEqual(result["availability"], "unavailable")
        self.assertEqual(len(self.client.calls), 1)
        self.assertNotIn(REPO, str(result))

    def test_revoked_public_visibility_discards_collected_cards_and_scope(self):
        original_get = self.client.get
        repository_reads = 0

        def get(endpoint, **kwargs):
            nonlocal repository_reads
            if endpoint == f"repos/{REPO}":
                repository_reads += 1
                if repository_reads == 2:
                    self.client.visibility = "private"
            return original_get(endpoint, **kwargs)

        with patch.object(self.client, "get", side_effect=get):
            data = self.snapshot(include_prs=[f"{REPO}#701"])
        self.assertEqual(data["cards"], [])
        self.assertEqual(data["availability"], "unavailable")
        self.assertNotIn(REPO, str(data))

    def test_missing_explicit_visibility_withholds_only_the_affected_repo(self):
        for at_final in (False, True):
            with self.subTest(at_final=at_final):
                affected = REPOS[0]
                scope = {"repos": REPOS, "authors": {"fixture-contributor"}, "included": {(affected, 701)}}
                logs = []
                calls = []

                def get(endpoint, *, public=False, final_check=False):
                    path = urlsplit(endpoint).path
                    repo = "/".join(path.split("/")[1:3])
                    identity = {"full_name": repo, "private": False, "visibility": "public"}
                    calls.append((path, public, final_check))
                    if path == f"repos/{repo}":
                        if repo == affected and final_check == at_final:
                            del identity["visibility"]
                        return identity
                    if path.endswith("/pulls/701"):
                        return pull(base={"ref": "main", "sha": BASE, "repo": identity}, title="WITHHELD_CARD_TITLE")
                    if path.endswith("/requested_reviewers"):
                        return {"users": [{"login": "withheld-reviewer"}], "teams": []}
                    raise GitHubUnavailable(403)

                with (patch.object(self.client, "get", side_effect=get),
                      patch.object(self.client, "paginate", return_value=[]),
                      patch.object(self.client, "graphql", side_effect=GitHubUnavailable(503))):
                    result = collect_snapshot(self.client, scope, SINCE, NOW, clock=lambda: NOW, report=logs.append)

                self.assertEqual(result["scope"]["repositories"], REPOS[1:])
                self.assertEqual(result["cards"], [])
                self.assertEqual(result["scope"]["included_prs"], [])
                self.assertIsNone(result["open_pull_requests"]["count"])
                self.assertIsNone(result["recent_merges"]["count"])
                self.assertEqual([path for path, public, final in calls if public and final],
                                 [f"repos/{repo}" for repo in (REPOS if at_final else REPOS[1:])])
                expected = "initial_visibility=ok final_visibility=public_unverified:1" if at_final else "initial_visibility=public_unverified:1 final_visibility=skipped"
                self.assertEqual(logs[0], f"Storage kanban repo[1] {expected}")
                for withheld in (affected, "WITHHELD_CARD_TITLE", "withheld-reviewer"):
                    self.assertNotIn(withheld, json.dumps(result) + "\n".join(logs))

    def test_malformed_optional_evidence_leaves_known_primary_totals(self):
        get = self.client.get
        paginate = self.client.paginate

        def malformed_rules(endpoint, **kwargs):
            if "/rules/branches/" in endpoint:
                return [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "x" * 2001}]}}]
            return get(endpoint, **kwargs)

        def malformed_files(endpoint, **kwargs):
            if endpoint.endswith("/files"):
                return [{"filename": "x" * 2001, "status": "modified"}]
            return paginate(endpoint, **kwargs)

        with (patch.object(self.client, "get", side_effect=malformed_rules),
              patch.object(self.client, "paginate", side_effect=malformed_files)):
            result = self.snapshot()
        self.assertEqual(result["availability"], "known")
        self.assertEqual(result["open_pull_requests"]["count"], 1)
        self.assertEqual(result["cards"][0]["policy"]["rules"]["status"], "unavailable")
        self.assertEqual(result["cards"][0]["owner_groups"]["status"], "unavailable")

    def test_mismatched_primary_detail_is_unavailable_and_never_logged(self):
        get = self.client.get

        def wrong_number(endpoint, **kwargs):
            if endpoint.endswith("/pulls/701"):
                return pull(999, title="UNMATCHED_PRIMARY_MARKER")
            return get(endpoint, **kwargs)

        logs = []
        with patch.object(self.client, "get", side_effect=wrong_number):
            result = collect_snapshot(self.client, load_scope(self.config), SINCE, NOW,
                                      clock=lambda: NOW, report=logs.append)
        self.assertEqual(result["cards"], [])
        self.assertEqual(result["open_pull_requests"], {"status": "unavailable", "count": None})
        self.assertEqual(result["recent_merges"]["count"], 0)
        self.assertIn("open=invalid_response:1 merged=ok", logs[0])
        self.assertNotIn("999", logs[0])
        self.assertNotIn("UNMATCHED_PRIMARY_MARKER", logs[0])

    def test_initial_visibility_failure_releases_final_probe_reserve(self):
        scope = {"repos": REPOS, "authors": {"fixture-contributor"}, "included": set()}
        elapsed = 0
        with patch("github_client.time.monotonic", side_effect=lambda: elapsed):
            client = GitHubClient(final_checks=len(REPOS))
            client.public_remaining = 7

            def respond(endpoint, *, timeout, token=None, observe_public_quota=False):
                parts = urlsplit(endpoint)
                repo = "/".join(parts.path.split("/")[1:3])
                if parts.path == f"repos/{repo}":
                    if repo == REPOS[0]:
                        raise GitHubUnavailable(404)
                    return {"full_name": repo, "private": False, "visibility": "public"}
                return []

            with (patch.dict("os.environ", {"GH_TOKEN": FAKE_GH_TOKEN}, clear=True),
                  patch.object(client, "_http_get", side_effect=respond)):
                result = collect_snapshot(client, scope, SINCE, NOW, clock=lambda: NOW)
        self.assertEqual(result["scope"]["repositories"], REPOS[1:])
        self.assertEqual(client.final_checks, 0)
        self.assertEqual(client.public_remaining, 0)

    def test_malformed_list_and_detail_inputs_record_phase_failures(self):
        list_cases = [
            ("non_list", {"not": "a list"}, "open=invalid_response:1"),
            ("bad_row_state", [pull(701, state="closed")], "open=invalid_response:1"),
            ("bad_merged_open", [pull(701, state="open", merged_at=AT)], "open=invalid_response:1"),
            ("bad_user", [pull(701, user={"login": "bad login!"})], "open=scope_unverified:1"),
            ("bad_body", [pull(701, body=123)], "open=scope_unverified:1"),
        ]
        for label, open_rows, expected_log in list_cases:
            with self.subTest(list_case=label):
                logs = []
                paginate = self.client.paginate

                def bad_paginate(endpoint, **kwargs):
                    if "state=open" in endpoint:
                        return open_rows
                    return paginate(endpoint, **kwargs)

                with patch.object(self.client, "paginate", side_effect=bad_paginate):
                    result = collect_snapshot(self.client, load_scope(self.config), SINCE, NOW,
                                              clock=lambda: NOW, report=logs.append)
                self.assertEqual(result["open_pull_requests"], {"status": "unavailable", "count": None})
                self.assertIn(expected_log, logs[0])

        detail_cases = [
            ("bad_ref", {"base": {"ref": "bad ref", "sha": BASE, "repo": {"full_name": REPO, "private": False}}}),
            ("dotdot_ref", {"base": {"ref": "..", "sha": BASE, "repo": {"full_name": REPO, "private": False}}}),
            ("bad_sha", {"head": {"sha": "not-a-sha"}}),
            ("overlong_title", {"title": "x" * 2001}),
            ("bad_updated_at", {"updated_at": "2026-02-30T00:00:00Z"}),
        ]
        for label, changes in detail_cases:
            with self.subTest(detail_case=label):
                logs = []
                get = self.client.get

                def bad_detail(endpoint, **kwargs):
                    if endpoint.endswith("/pulls/701"):
                        return pull(701, **changes)
                    return get(endpoint, **kwargs)

                with patch.object(self.client, "get", side_effect=bad_detail):
                    result = collect_snapshot(self.client, load_scope(self.config), SINCE, NOW,
                                              clock=lambda: NOW, report=logs.append)
                self.assertEqual(result["cards"], [])
                self.assertEqual(result["open_pull_requests"], {"status": "unavailable", "count": None})
                self.assertIn("open=invalid_response:1", logs[0])

    def test_cli_writes_only_projection_and_sanitizes_failure(self):
        output = Path(self.tmp.name) / "snapshot.json"
        argv = ["collect.py", "--scope", str(self.config), "--since", "2026-12-10T14:00:00Z",
                "--until", AT, "--output", str(output)]
        with patch.object(sys, "argv", argv), patch("collect.GitHubClient", return_value=self.client):
            main()
        validate_snapshot(json.loads(output.read_text()))
        output.unlink()
        self.config.write_text('repos = ["INVALID_SCOPE_NOT_FOR_DIAGNOSTICS"]')
        errors = io.StringIO()
        with patch.object(sys, "argv", argv), redirect_stderr(errors), self.assertRaises(SystemExit) as exit:
            main()
        self.assertEqual(exit.exception.code, 1)
        self.assertFalse(output.exists())
        self.assertNotIn("INVALID_SCOPE_NOT_FOR_DIAGNOSTICS", errors.getvalue())

    def test_schema_rejects_additional_private_metadata_and_unacknowledged_fixtures(self):
        result = self.snapshot()
        result["cards"][0]["private_notes"] = "DO_NOT_EXPORT"
        with self.assertRaises(ValueError):
            validate_snapshot(result)
        del result["cards"][0]["private_notes"]
        result["mode"] = "fixture"
        with self.assertRaises(ValueError):
            validate_snapshot(result)
        validate_snapshot(result, allow_fixture=True)

    def test_invalid_scope_and_window_do_not_silently_widen_collection(self):
        with self.assertRaises(ValueError):
            load_scope(self.config, include_prs=["private/project#1"])
        with self.assertRaises(ValueError):
            collect_snapshot(self.client, load_scope(self.config), NOW, SINCE)
        self.assertEqual(self.client.calls, [])


if __name__ == "__main__":
    unittest.main()

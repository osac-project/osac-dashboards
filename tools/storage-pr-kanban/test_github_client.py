"""Transport contracts: bounded completeness and anonymous public probes."""

import io
from http.client import IncompleteRead
import json
import subprocess
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from github_client import GitHubClient, GitHubUnavailable, github_timestamp

FAKE_GH_TOKEN = "fake-placeholder-value"


class GitHubClientTest(unittest.TestCase):
    def test_time_and_quota_are_reserved_for_all_final_probes(self):
        elapsed = 0
        with patch("github_client.time.monotonic", side_effect=lambda: elapsed):
            client = GitHubClient(final_checks=4)
            client.public_remaining = 4
            elapsed = 160
            repos = [f"repos/example-storage/repo-{n}" for n in range(1, 5)]

            def response(endpoint, *, timeout, observe_public_quota):
                nonlocal elapsed
                self.assertTrue(observe_public_quota)
                self.assertEqual(timeout, 5)
                elapsed += timeout
                if endpoint == repos[0]:
                    raise GitHubUnavailable(failure="timeout")
                return {"private": False}

            with patch.object(client, "_http_get", side_effect=response) as get:
                with self.assertRaises(GitHubUnavailable) as ordinary:
                    client.graphql("query { viewer { login } }", {})
                self.assertEqual(ordinary.exception.failure, "budget")
                with self.assertRaises(GitHubUnavailable) as anonymous:
                    client.get(repos[0] + "/pulls/701/requested_reviewers", public=True)
                self.assertEqual(anonymous.exception.failure, "public_quota")
                with self.assertRaises(GitHubUnavailable) as failed_probe:
                    client.get(repos[0], public=True, final_check=True)
                self.assertEqual(failed_probe.exception.failure, "timeout")
                for repo in repos[1:]:
                    self.assertEqual(client.get(repo, public=True, final_check=True), {"private": False})
                self.assertEqual([call.args[0] for call in get.call_args_list], repos)
                self.assertEqual(elapsed, 180)
                self.assertEqual(client.public_remaining, 0)

    def test_final_probes_share_remaining_time_when_ordinary_reads_overrun_reserve(self):
        elapsed = 0
        with patch("github_client.time.monotonic", side_effect=lambda: elapsed):
            client = GitHubClient(final_checks=4)
            elapsed = 168  # 12s left in 180s budget for 4 final probes (3s share each)
            repos = [f"repos/example-storage/repo-{n}" for n in range(1, 5)]
            timeouts = []

            def response(_endpoint, *, timeout, observe_public_quota):
                nonlocal elapsed
                self.assertTrue(observe_public_quota)
                timeouts.append(timeout)
                elapsed += 3
                return {"private": False, "visibility": "public"}

            with patch.object(client, "_http_get", side_effect=response):
                for repo in repos:
                    self.assertEqual(client.get(repo, public=True, final_check=True),
                                     {"private": False, "visibility": "public"})
            self.assertEqual(timeouts, [3, 3, 3, 3])
            self.assertEqual(elapsed, 180)

    def test_exhausted_final_probe_budget_and_slots_fail_closed(self):
        elapsed = 0
        with patch("github_client.time.monotonic", side_effect=lambda: elapsed):
            client = GitHubClient(final_checks=1)
            with patch.object(client, "_http_get", return_value={"private": False, "visibility": "public"}) as get:
                self.assertEqual(client.get("repos/example-storage/controller", public=True, final_check=True),
                                 {"private": False, "visibility": "public"})
                with self.assertRaises(GitHubUnavailable) as extra:
                    client.get("repos/example-storage/controller", public=True, final_check=True)
                self.assertEqual(extra.exception.failure, "budget")
                self.assertEqual(get.call_count, 1)

            expired = GitHubClient(final_checks=2)
            elapsed = 180
            with patch.object(expired, "_http_get") as get:
                with self.assertRaises(GitHubUnavailable) as over_budget:
                    expired.get("repos/example-storage/controller", public=True, final_check=True)
                self.assertEqual(over_budget.exception.failure, "budget")
                get.assert_not_called()

    def test_http_and_transport_failure_classifications(self):
        client = GitHubClient()
        client.opener = Mock()
        cases = [
            (HTTPError("https://api.github.com/repos/example-storage/controller", 403,
                       "Rate limited", {"X-RateLimit-Remaining": "0"}, None), "rate_limited"),
            (HTTPError("https://api.github.com/repos/example-storage/controller", 403,
                       "Forbidden", {}, None), "denied"),
            (HTTPError("https://api.github.com/repos/example-storage/controller", 429,
                       "Too Many Requests", {}, None), "rate_limited"),
            (HTTPError("https://api.github.com/repos/example-storage/controller", 503,
                       "Service Unavailable", {}, None), "server_error"),
            (TimeoutError("timed out"), "timeout"),
            (URLError(TimeoutError("timed out")), "timeout"),
            (URLError("connection refused"), "transport"),
        ]
        for failure, expected in cases:
            with self.subTest(expected=expected, exc=type(failure).__name__):
                client.public_remaining = 60
                client.opener.open.side_effect = failure
                with self.assertRaises(GitHubUnavailable) as raised:
                    client.get("repos/example-storage/controller", public=True)
                self.assertEqual(raised.exception.failure, expected)

    def test_github_timestamp_requires_valid_utc_z_format(self):
        self.assertTrue(github_timestamp("2026-12-17T14:00:00Z"))
        for bad in ("2026-02-30T00:00:00Z", "2026-12-17T14:00:00+00:00", "2026-12-17", None, 123):
            with self.subTest(value=bad):
                self.assertFalse(github_timestamp(bad))

    def test_anonymous_quota_reserves_the_final_public_read(self):
        client = GitHubClient()
        first = io.BytesIO(b'{"private": false}')
        first.headers = {"X-RateLimit-Remaining": "1"}
        final = io.BytesIO(b'{"private": false}')
        final.headers = {"X-RateLimit-Remaining": "0"}
        client.opener = Mock()
        client.opener.open.side_effect = [first, final]
        client.get("repos/example-storage/controller", public=True)
        with self.assertRaises(GitHubUnavailable):
            client.get("repos/example-storage/controller/pulls/701/reviews", public=True)
        self.assertEqual(client.opener.open.call_count, 1)
        self.assertEqual(client.get("repos/example-storage/controller", public=True,
                                    final_check=True), {"private": False})
        self.assertEqual(client.opener.open.call_count, 2)

    def test_time_reserve_is_available_only_to_the_final_public_read(self):
        with patch("github_client.time.monotonic", return_value=100):
            client = GitHubClient(timeout=5, budget_seconds=20)
        client.opener = Mock()
        client.opener.open.return_value = io.BytesIO(b'{"private": false}')
        with patch("github_client.time.monotonic", return_value=116), patch("github_client.subprocess.run") as run:
            with self.assertRaises(GitHubUnavailable):
                client.get("repos/example-storage/controller/pulls/701/reviews", public=True)
            with self.assertRaises(GitHubUnavailable):
                client.graphql("query { repository { name } }", {})
            run.assert_not_called()
            client.opener.open.assert_not_called()
            client.get("repos/example-storage/controller", public=True, final_check=True)
        self.assertEqual(client.opener.open.call_args.kwargs["timeout"], 4)

    def test_visibility_reserve_cannot_be_used_for_other_reads(self):
        client = GitHubClient()
        client.opener = Mock()
        with patch("github_client.subprocess.run") as run:
            for endpoint, public in (("repos/example-storage/controller", False),
                                     ("repos/example-storage/controller/pulls", True)):
                with self.subTest(endpoint=endpoint, public=public), self.assertRaises(ValueError):
                    client.get(endpoint, public=public, final_check=True)
            run.assert_not_called()
            client.opener.open.assert_not_called()

    def test_exhausted_shared_quota_does_not_turn_the_final_check_into_success(self):
        client = GitHubClient()
        error = HTTPError("https://api.github.com/repos/example-storage/controller", 403,
                          "Synthetic quota exhausted", {"X-RateLimit-Remaining": "0"}, None)
        client.opener = Mock()
        client.opener.open.side_effect = error
        with self.assertRaises(GitHubUnavailable):
            client.get("repos/example-storage/controller", public=True)
        self.assertTrue(error.fp.closed)
        with self.assertRaises(GitHubUnavailable):
            client.get("repos/example-storage/controller", public=True, final_check=True)
        self.assertEqual(client.opener.open.call_count, 1)

    def test_truncated_public_response_is_unavailable_and_closed(self):
        response = io.BytesIO()
        response.read = Mock(side_effect=IncompleteRead(b'{"sample":', 20))
        client = GitHubClient()
        client.opener = Mock()
        client.opener.open.return_value = response
        with patch("github_client.subprocess.run") as run, self.assertRaises(GitHubUnavailable) as raised:
            client.get("repos/example-storage/controller/pulls/701/reviews", public=True)
        self.assertEqual(str(raised.exception), "GitHub observation unavailable")
        self.assertIsNone(raised.exception.status)
        self.assertTrue(response.closed)
        run.assert_not_called()

    def test_exhausted_total_budget_does_not_issue_more_requests(self):
        with patch("github_client.time.monotonic", return_value=100):
            client = GitHubClient(budget_seconds=1)
        with patch("github_client.time.monotonic", return_value=102), patch("github_client.subprocess.run") as run:
            with self.assertRaises(GitHubUnavailable):
                client.get("repos/example-storage/controller/pulls")
        run.assert_not_called()

    def test_public_probe_never_uses_credentials_or_gh(self):
        client = GitHubClient()
        client.opener = Mock()
        client.opener.open.return_value = io.BytesIO(b'{"private": false}')
        with patch.dict("os.environ", {"GH_TOKEN": FAKE_GH_TOKEN, "GITHUB_TOKEN": FAKE_GH_TOKEN}, clear=False):
            with patch("github_client.subprocess.run") as run:
                self.assertEqual(client.get("repos/example-storage/controller", public=True), {"private": False})
        run.assert_not_called()
        request = client.opener.open.call_args.args[0]
        self.assertNotIn("Authorization", request.headers)
        self.assertNotIn("Cookie", request.headers)

    def test_authenticated_rest_uses_env_token_and_preserves_http_status(self):
        client = GitHubClient()
        client.opener = Mock()
        client.opener.open.return_value = io.BytesIO(b'[{"number": 1}]')
        with patch.dict("os.environ", {"GH_TOKEN": FAKE_GH_TOKEN}, clear=True):
            with patch("github_client.subprocess.run") as run:
                data = client.get("repos/example-storage/controller/pulls?state=open")
        self.assertEqual(data, [{"number": 1}])
        run.assert_not_called()
        request = client.opener.open.call_args.args[0]
        self.assertEqual(request.headers["Authorization"], f"Bearer {FAKE_GH_TOKEN}")
        self.assertEqual(client.public_remaining, 60)

        error = HTTPError("https://api.github.com/repos/example-storage/controller/contents/CODEOWNERS",
                          404, f"Not Found {FAKE_GH_TOKEN}", {}, None)
        client.opener.open.side_effect = error
        with patch.dict("os.environ", {"GH_TOKEN": FAKE_GH_TOKEN}, clear=True):
            with self.assertRaises(GitHubUnavailable) as raised:
                client.get("repos/example-storage/controller/contents/CODEOWNERS")
        self.assertEqual(raised.exception.status, 404)
        self.assertNotIn(FAKE_GH_TOKEN, str(raised.exception))
        self.assertTrue(error.fp.closed)

    def test_cli_fallback_preserves_http_status_without_leaking_raw_output(self):
        client = GitHubClient()
        ok = subprocess.CompletedProcess([], 0, "HTTP/2.0 200 OK\r\nContent-Type: application/json\r\n\r\n{\"ok\": true}", "")
        missing = subprocess.CompletedProcess([], 1, "HTTP/2.0 404 Not Found\r\n\r\n{\"message\": \"DO_NOT_EXPORT\"}", "gh: Not Found (HTTP 404)")
        with patch.dict("os.environ", {}, clear=True):
            with patch("github_client.subprocess.run", return_value=ok) as run:
                self.assertEqual(client.get("repos/example-storage/controller/contents/CODEOWNERS"), {"ok": True})
                self.assertIn("--include", run.call_args.args[0])
            with patch("github_client.subprocess.run", return_value=missing), self.assertRaises(GitHubUnavailable) as raised:
                client.get("repos/example-storage/controller/contents/.github/CODEOWNERS")
        self.assertEqual(raised.exception.status, 404)
        self.assertNotIn("DO_NOT_EXPORT", str(raised.exception))

    def test_endpoint_cannot_redirect_reads_outside_github(self):
        client = GitHubClient()
        for endpoint in ["https://example.net/repos/a/b", "//example.net/x", "repos/a/../secrets", "repos/a/b\n"]:
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                client.get(endpoint)

    def test_graphql_errors_never_echo_raw_output(self):
        for result in [subprocess.CompletedProcess([], 1, "DO_NOT_EXPORT", "DO_NOT_EXPORT"),
                       subprocess.CompletedProcess([], 0, json.dumps({"errors": [{"message": "DO_NOT_EXPORT"}]}), "")]:
            with patch("github_client.subprocess.run", return_value=result):
                with self.assertRaises(GitHubUnavailable) as raised:
                    GitHubClient().graphql("query { viewer { login } }", {})
                self.assertNotIn("DO_NOT_EXPORT", str(raised.exception))

    def test_pagination_is_all_or_unavailable_at_the_safety_limit(self):
        client = GitHubClient(max_pages=1)
        with patch.object(client, "get", return_value=[{}] * 100):
            with self.assertRaises(GitHubUnavailable):
                client.paginate("repos/example-storage/controller/pulls?state=open")

    def test_recent_merge_cutoff_stops_only_in_updated_descending_order(self):
        client = GitHubClient()
        with patch.object(client, "get", return_value=[{"updated_at": "2026-12-17T14:00:00Z"}, {"updated_at": "2026-12-01T00:00:00Z"}]) as get:
            result = client.paginate("repos/example-storage/controller/pulls?state=closed&sort=updated&direction=desc", updated_since="2026-12-10T00:00:00Z")
            self.assertEqual(len(result), 1)
            self.assertEqual(get.call_count, 1)
        with self.assertRaises(ValueError):
            client.paginate("repos/example-storage/controller/pulls", updated_since="2026-12-10T00:00:00Z")

    def test_public_denials_and_malformed_responses_have_sanitized_errors(self):
        client = GitHubClient()
        client.opener = Mock()
        for failure in (HTTPError("https://api.github.com/repos/example-storage/controller", 403,
                                  "PRIVATE_ERROR_MARKER", {}, None),
                        URLError("PRIVATE_ERROR_MARKER")):
            with self.subTest(failure=type(failure).__name__), patch("github_client.subprocess.run") as run:
                client.opener.open.side_effect = failure
                with self.assertRaises(GitHubUnavailable) as raised:
                    client.get("repos/example-storage/controller", public=True)
                self.assertNotIn("PRIVATE_ERROR_MARKER", str(raised.exception))
                run.assert_not_called()
                if isinstance(failure, HTTPError):
                    self.assertTrue(failure.fp.closed, "Discard the response without deferred cleanup diagnostics")
        client.opener.open.side_effect = None
        client.opener.open.return_value = io.BytesIO(b"PRIVATE_INVALID_JSON_MARKER")
        with self.assertRaises(GitHubUnavailable) as raised:
            client.get("repos/example-storage/controller", public=True)
        self.assertNotIn("PRIVATE_INVALID_JSON_MARKER", str(raised.exception))

    def test_paginated_public_lists_preserve_completeness_or_report_unavailable(self):
        endpoint = "repos/example-storage/controller/pulls?state=closed&sort=updated&direction=desc"
        client = GitHubClient()
        first = [{"number": n, "updated_at": "2026-12-17T14:00:00Z"} for n in range(100)]
        with patch.object(client, "get", side_effect=[first, [{"number": 100, "updated_at": "2026-12-17T14:00:00Z"}]]) as get:
            self.assertEqual(len(client.paginate(endpoint, public=True)), 101)
            self.assertTrue(all(call.kwargs["public"] for call in get.call_args_list))
            self.assertIn("page=2", get.call_args_list[1].args[0])
        for response in ({"message": "PRIVATE_ERROR_MARKER"}, [None], [{"number": 1}]):
            with patch.object(client, "get", return_value=response), self.assertRaises(GitHubUnavailable):
                client.paginate(endpoint, public=True, updated_since="2026-12-10T00:00:00Z")

    def test_graphql_success_and_transport_failure_do_not_export_raw_errors(self):
        with patch("github_client.subprocess.run", return_value=subprocess.CompletedProcess(
                [], 0, json.dumps({"data": {"repository": None}}), "")):
            self.assertEqual(GitHubClient().graphql("query { repository { name } }", {}), {"repository": None})
        with patch("github_client.subprocess.run", side_effect=subprocess.TimeoutExpired("gh", 15, output="PRIVATE_ERROR_MARKER")):
            with self.assertRaises(GitHubUnavailable) as raised:
                GitHubClient().graphql("query { repository { name } }", {})
        self.assertNotIn("PRIVATE_ERROR_MARKER", str(raised.exception))


if __name__ == "__main__":
    unittest.main()

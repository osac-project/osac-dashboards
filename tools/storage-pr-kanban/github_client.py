"""Bounded GitHub reads with an explicit anonymous visibility boundary."""

from datetime import datetime
from http.client import HTTPException
import json
import os
import re
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler


class GitHubUnavailable(RuntimeError):
    def __init__(self, status=None, *, failure=None):
        super().__init__("GitHub observation unavailable")
        self.status = status
        self.failure = failure or self.http_failure(status)

    @staticmethod
    def http_failure(status):
        if status in (401, 403):
            return "denied"
        if status == 404:
            return "not_found"
        if status == 429:
            return "rate_limited"
        if status is not None:
            return "server_error" if 500 <= status < 600 else "http_error"
        return "unavailable"


def github_timestamp(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return False
        return True
    return False


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHubClient:
    """Only GitHub.com API endpoints; never return API errors or raw diagnostics."""

    def __init__(self, timeout=15, max_pages=40, budget_seconds=180, *, final_checks=1):
        self.timeout = timeout
        self.final_timeout = min(timeout, 5)
        self.final_checks = final_checks
        self.max_pages = max_pages
        self.deadline = time.monotonic() + budget_seconds
        self.opener = build_opener(NoRedirect)
        self.public_remaining = 60

    def _remaining(self, *, final_check=False):
        # Each final probe gets its own time and quota slot.
        if final_check:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0 or self.final_checks <= 0:
                raise GitHubUnavailable(failure="budget")
            return min(self.final_timeout, remaining / self.final_checks)
        reserved = self.final_checks * self.final_timeout
        remaining = self.deadline - time.monotonic() - reserved
        if remaining <= 0:
            raise GitHubUnavailable(failure="budget")
        return min(self.timeout, remaining)

    def _observe_quota(self, response):
        headers = getattr(response, "headers", None)
        try:
            remaining = int(headers.get("X-RateLimit-Remaining")) if headers else None
        except (TypeError, ValueError):
            return
        if remaining is not None and remaining >= 0:
            self.public_remaining = min(self.public_remaining, remaining)

    @staticmethod
    def _endpoint(endpoint):
        parts = urlsplit(endpoint)
        if (parts.scheme or parts.netloc or parts.fragment
                or not parts.path.startswith("repos/")
                or ".." in parts.path.split("/")
                or re.search(r"[\x00-\x20\\]", endpoint)):
            raise ValueError("Expected a repository-scoped GitHub API endpoint")
        return endpoint

    @staticmethod
    def _parse_gh_status(stdout, stderr):
        for text, pattern in ((stdout, r"^HTTP/\S+\s+(\d{3})\b"), (stderr, r"\bHTTP\s+(\d{3})\b")):
            match = re.search(pattern, text or "", re.MULTILINE)
            if match:
                return int(match.group(1))
        return None

    def _gh(self, args, payload=None, *, include_status=False):
        cmd = ["gh", "api", "--hostname", "github.com"]
        if include_status:
            cmd.append("--include")
        cmd.extend(args)
        try:
            result = subprocess.run(
                cmd,
                input=json.dumps(payload) if payload is not None else None,
                capture_output=True, text=True, timeout=self._remaining(),
                check=False,
            )
            if result.returncode:
                status = self._parse_gh_status(result.stdout, result.stderr)
                raise GitHubUnavailable(status)
            body = result.stdout
            if include_status:
                for sep in ("\r\n\r\n", "\n\n"):
                    if sep in body:
                        body = body.split(sep, 1)[1]
                        break
            return json.loads(body)
        except subprocess.TimeoutExpired:
            raise GitHubUnavailable(failure="timeout") from None
        except OSError:
            raise GitHubUnavailable(failure="transport") from None
        except ValueError:
            raise GitHubUnavailable(failure="invalid_response") from None

    def _http_get(self, endpoint, *, timeout, token=None, observe_public_quota=False):
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "osac-storage-kanban-public-projection",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = Request("https://api.github.com/" + endpoint, headers=headers)
        try:
            with self.opener.open(request, timeout=timeout) as response:
                if observe_public_quota:
                    self._observe_quota(response)
                return json.load(response)
        except HTTPError as error:
            if observe_public_quota:
                self._observe_quota(error)
            rate_limited = error.code == 403 and error.headers and error.headers.get("X-RateLimit-Remaining") == "0"
            error.close()
            raise GitHubUnavailable(error.code, failure="rate_limited" if rate_limited else None) from None
        except (TimeoutError, URLError) as error:
            timed_out = isinstance(error, TimeoutError) or isinstance(error.reason, TimeoutError)
            raise GitHubUnavailable(failure="timeout" if timed_out else "transport") from None
        except (OSError, HTTPException):
            raise GitHubUnavailable(failure="transport") from None
        except ValueError:
            raise GitHubUnavailable(failure="invalid_response") from None

    def get(self, endpoint, *, public=False, final_check=False):
        endpoint = self._endpoint(endpoint)
        if final_check and (not public or not re.fullmatch(r"repos/[^/?]+/[^/?]+", endpoint)):
            raise ValueError("Only a public repository visibility check may use the reserve")
        if not public:
            token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
            if token:
                return self._http_get(endpoint, timeout=self._remaining(), token=token)
            return self._gh([endpoint], include_status=True)
        if final_check and self.final_checks <= 0:
            raise GitHubUnavailable(failure="budget")
        if self.public_remaining <= (0 if final_check else self.final_checks):
            raise GitHubUnavailable(failure="public_quota")
        timeout = self._remaining(final_check=final_check)
        if final_check:
            self.final_checks -= 1
        # No Authorization header, cookies, gh fallback, or redirects here.
        self.public_remaining -= 1
        return self._http_get(endpoint, timeout=timeout, observe_public_quota=True)

    def paginate(self, endpoint, *, public=False, updated_since=None):
        """Complete list or unavailable; cutoff requires updated-descending PRs."""
        endpoint = self._endpoint(endpoint)
        parts = urlsplit(endpoint)
        params = dict(parse_qsl(parts.query))
        if updated_since and (params.get("sort"), params.get("direction")) != ("updated", "desc"):
            raise ValueError("A cutoff requires descending updated order")
        result = []
        for page in range(1, self.max_pages + 1):
            params.update(per_page=100, page=page)
            items = self.get(parts.path + "?" + urlencode(params), public=public)
            if not isinstance(items, list):
                raise GitHubUnavailable(failure="invalid_response")
            for item in items:
                if not isinstance(item, dict):
                    raise GitHubUnavailable(failure="invalid_response")
                if updated_since:
                    updated = item.get("updated_at")
                    if not github_timestamp(updated):
                        raise GitHubUnavailable(failure="invalid_response")
                    if updated < updated_since:
                        return result
                result.append(item)
            if len(items) < 100:
                return result
        raise GitHubUnavailable(failure="page_limit")

    def graphql(self, query, variables):
        result = self._gh(["graphql", "--input", "-"], {
            "query": query, "variables": variables,
        })
        if not isinstance(result, dict) or result.get("errors") or not isinstance(result.get("data"), dict):
            raise GitHubUnavailable(failure="graphql_response")
        return result["data"]

"""Independent Storage scope collection; no legacy dashboard output writes."""

import argparse
import base64
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import re
import tomllib
from urllib.parse import quote

from github_client import GitHubClient, GitHubUnavailable, github_timestamp
from projection import (ROOT, LOGIN, REPOSITORY, USER_LOGIN, file_revision, graph_pr, mapping,
                        project_pull_request, public_repository, validate_snapshot)

DEFAULT_SCOPE = ROOT / "tools/pr-notify/config.storage.example.toml"
SPEC = importlib.util.spec_from_file_location("kanban_attribution", ROOT / "tools/pr-notify/attribution.py")
ATTRIBUTION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ATTRIBUTION)

QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    nameWithOwner visibility
    pullRequest(number: $number) {
      number baseRefName headRefOid reviewDecision isInMergeQueue
      mergeQueueEntry {
        position state
        pullRequest { number baseRefName repository { nameWithOwner } }
        mergeQueue { repository { nameWithOwner } }
      }
      reviewRequests(first: 100) {
        pageInfo { hasNextPage }
        nodes {
          asCodeOwner
          requestedReviewer {
            __typename
            ... on User { login }
            ... on Team { slug privacy organization { login } }
          }
        }
      }
      commits(last: 1) { nodes { commit { oid statusCheckRollup { state } } } }
    }
  }
}
"""


def utc(value):
    if value.tzinfo is None:
        raise ValueError("An explicit timezone is required")
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_time(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    utc(parsed)
    return parsed


def load_scope(path=DEFAULT_SCOPE, *, include_prs=()):
    with open(path, "rb") as stream:
        config = tomllib.load(stream)
    repos, authors = config.get("repos"), config.get("filter_authors")
    if (not isinstance(repos, list) or not repos or len(repos) != len(set(repos))
            or any(not isinstance(r, str) or not re.fullmatch(REPOSITORY, r) for r in repos)
            or not isinstance(authors, list) or not authors
            or any(not isinstance(a, str) or not re.fullmatch(LOGIN, a) for a in authors)):
        raise ValueError("An explicit repository and author scope is required")
    included = set()
    for value in include_prs:
        match = re.fullmatch(rf"({REPOSITORY})#([1-9][0-9]*)", value)
        if not match or match[1] not in repos:
            raise ValueError("PR allowlist entries must belong to the explicit repository scope")
        included.add((match[1], int(match[2])))
    return {"repos": repos, "authors": {a.lower() for a in authors}, "included": included}


def attempt(call, clock, failures):
    try:
        return call(), utc(clock())
    except GitHubUnavailable as error:
        failures[error.failure] += 1
        return None, None


def collect_files(client, endpoint, pr):
    # The files endpoint has no immutable revision parameter. Check both sides.
    revision = file_revision(pr)
    if revision is None or file_revision(client.get(endpoint)) != revision:
        raise GitHubUnavailable(failure="revision_unverified")
    files = client.paginate(endpoint + "/files")
    if file_revision(client.get(endpoint)) != revision:
        raise GitHubUnavailable(failure="revision_unverified")
    return files, revision


def collect_codeowners(client, prefix, base_sha):
    for path in (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS"):
        try:
            content = client.get(f"{prefix}/contents/{path}?ref={base_sha}")
        except GitHubUnavailable as error:
            if error.status == 404:
                continue
            raise
        if isinstance(content, list) or (isinstance(content, dict) and content.get("type") == "dir"):
            continue
        if (not isinstance(content, dict) or content.get("type", "file") != "file"
                or content.get("encoding") != "base64" or not isinstance(content.get("content"), str)):
            raise GitHubUnavailable(failure="invalid_response")
        try:
            text = base64.b64decode("".join(content["content"].split()), validate=True).decode("utf-8")
        except (ValueError, UnicodeError):
            raise GitHubUnavailable(failure="invalid_response") from None
        return {"text": text, "sha": base_sha, "path": path}
    # Absence is uncertain when visibility or permissions can mask 404s.
    raise GitHubUnavailable(404)


@dataclass
class RepositoryRead:
    repo: str
    failures: dict = field(default_factory=lambda: defaultdict(Counter))
    candidates: dict = field(default_factory=dict)
    primary: list = field(default_factory=list)
    cards: list = field(default_factory=list)

    @property
    def prefix(self):
        return f"repos/{self.repo}"


def check_visibility(client, read, clock, *, final=False):
    phase = "final_visibility" if final else "initial_visibility"
    failures = read.failures[phase]
    body, at = attempt(lambda: client.get(read.prefix, public=True, final_check=final), clock, failures)
    if at and not public_repository(read.repo, body, require_visibility=True):
        failures["public_unverified"] += 1
    return body if not failures else None


def primary_kind(pr, since, until):
    state, merged = pr.get("state"), pr.get("merged_at")
    if state == "open" and merged is None:
        return "open"
    if state == "closed" and "merged_at" in pr:
        if merged is None:
            return None
        if github_timestamp(merged):
            return "merged" if since <= merged <= until else None
    raise GitHubUnavailable(failure="invalid_response")


def in_scope(pr, authors):
    user = mapping(pr.get("user")).get("login")
    body = pr.get("body")
    if not isinstance(user, str) or not re.fullmatch(USER_LOGIN, user) or (body is not None and not isinstance(body, str)):
        raise GitHubUnavailable(failure="scope_unverified")
    return ATTRIBUTION.resolve_effective_author(user, body).lower() in authors


def collect_lists(client, read, scope, since, until, clock):
    for phase, state in (("open", "open"), ("merged", "closed")):
        failures = read.failures[phase]
        endpoint = f"{read.prefix}/pulls?state={state}"
        if phase == "merged":
            rows, at = attempt(lambda: client.paginate(endpoint + "&sort=updated&direction=desc",
                                                       updated_since=since), clock, failures)
        else:
            rows, at = attempt(lambda: client.paginate(endpoint), clock, failures)
        if not isinstance(rows, list):
            if at:
                failures["invalid_response"] += 1
            continue
        for row in rows:
            row = mapping(row)
            number = row.get("number")
            if type(number) is not int or number <= 0 or row.get("state") != state:
                failures["invalid_response"] += 1
                continue
            try:
                if primary_kind(row, since, until) and ((read.repo, number) in scope["included"]
                                                         or in_scope(row, scope["authors"])):
                    read.candidates.setdefault(number, set()).add(phase)
            except GitHubUnavailable as error:
                failures[error.failure] += 1
    for repo, number in scope["included"]:
        if repo == read.repo:
            read.candidates.setdefault(number, {"open", "merged"})


def primary_detail(client, read, number, scope, since, until):
    pr = mapping(client.get(f"{read.prefix}/pulls/{number}"))
    base, head = mapping(pr.get("base")), mapping(pr.get("head"))
    if not public_repository(read.repo, base.get("repo")):
        raise GitHubUnavailable(failure="public_unverified")
    if type(pr.get("number")) is not int or pr["number"] != number:
        raise GitHubUnavailable(failure="invalid_response")
    kind = primary_kind(pr, since, until)
    if not kind or ((read.repo, number) not in scope["included"] and not in_scope(pr, scope["authors"])):
        return None
    ref, sha, title = base.get("ref"), head.get("sha"), pr.get("title")
    if (not isinstance(ref, str) or not re.fullmatch(r"[^\s\x00-\x1f]{1,250}", ref)
            or ".." in ref.split("/")
            or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha)
            or not isinstance(title, str) or len(title) > 2000
            or not github_timestamp(pr.get("updated_at"))):
        raise GitHubUnavailable(failure="invalid_response")
    return pr


def collect_details(client, read, public, scope, since, until, clock):
    for number, phases in sorted(read.candidates.items()):
        failures = Counter()
        pr, pr_at = attempt(lambda: primary_detail(client, read, number, scope, since, until), clock, failures)
        for phase in phases:
            read.failures[phase].update(failures)
        if pr is not None:
            read.primary.append((pr, {"public_repository": public, "pr_at": pr_at}))


def enrich_cards(client, read, clock):
    if not read.primary:
        return
    failures = read.failures["enrichment"]
    cache = {}

    def cached(key, callback):
        if key not in cache:
            cache[key] = attempt(callback, clock, failures)
        return cache[key]

    for pr, proof in read.primary:
        endpoint = f"{read.prefix}/pulls/{pr['number']}"
        owner, name = read.repo.split("/")
        proof["graphql"], proof["graphql_at"] = attempt(
            lambda: client.graphql(QUERY, {"owner": owner, "name": name, "number": pr["number"]}), clock, failures)
        if proof["graphql_at"] and not graph_pr(read.repo, pr, proof["graphql"]):
            failures["graphql_unverified"] += 1
        proof["public_reviews"], proof["reviews_at"] = attempt(
            lambda: client.paginate(endpoint + "/reviews"), clock, failures)
        files, proof["owners_at"] = attempt(lambda: collect_files(client, endpoint, pr), clock, failures)
        proof["files"], proof["files_revision"] = files if files is not None else (None, None)
        base = pr["base"]["ref"]
        for kind, path in (("rules", f"rules/branches/{quote(base, safe='')}"),
                           ("classic", f"branches/{quote(base, safe='')}/protection")):
            proof[kind], proof[kind + "_at"] = cached((base, kind), lambda: client.get(f"{read.prefix}/{path}"))
        base_sha = pr["base"].get("sha")
        if isinstance(base_sha, str) and re.fullmatch(r"[0-9a-f]{40}", base_sha):
            proof["codeowners"], _ = cached((base_sha, "owners"),
                                           lambda: collect_codeowners(client, read.prefix, base_sha))


def coverage_label(failures):
    if failures is None:
        return "skipped"
    if failures:
        return ",".join(f"{reason}:{count}" for reason, count in sorted(failures.items()))
    return "ok"


def report_coverage(report, index, read, cards=None):
    # Scope ordinals are static. No observations from a withheld repo enter logs.
    phases = ["initial_visibility", "final_visibility"]
    if cards is not None:
        reviews = Counter(card["review_requests"]["status"] for card in cards if card["lane"] != "merged")
        phases += ["open", "merged", "pending_reviews", "enrichment"]
        review_counts = "/".join(str(reviews[status]) for status in ("known", "partial", "unavailable"))
        counts = f" open_cards={sum(card['lane'] != 'merged' for card in cards)} merged_cards={sum(card['lane'] == 'merged' for card in cards)}"
        counts += f" reviews_known/partial/unavailable={review_counts}"
    else:
        counts = ""
    status = " ".join(f"{phase}={coverage_label(read.failures.get(phase))}" for phase in phases)
    report(f"Storage kanban repo[{index}] {status}{counts}")


def collect_snapshot(client, scope, since, until, *, clock=lambda: datetime.now(timezone.utc), report=None):
    since, until = utc(since), utc(until)
    if since > until:
        raise ValueError("Merge window start must precede its end")
    reads = [RepositoryRead(repo) for repo in scope["repos"]]
    visible = []
    for read in reads:
        public = check_visibility(client, read, clock)
        if public is None and type(getattr(client, "final_checks", None)) is int:
            client.final_checks = max(0, client.final_checks - 1)
        visible.append((read, public))
    if type(getattr(client, "final_checks", None)) is int:
        client.final_checks = min(client.final_checks, sum(public is not None for _, public in visible))
    for read, public in visible:
        if public is not None:
            collect_lists(client, read, scope, since, until, clock)
    for read, public in visible:
        if public is not None:
            collect_details(client, read, public, scope, since, until, clock)

    # Give all open cards a chance to obtain anonymous pending reviews before
    # GraphQL, branch policy, review history and changed-file lookups.
    for read in reads:
        for pr, proof in read.primary:
            if pr["state"] == "open":
                failures = read.failures["pending_reviews"]
                endpoint = f"{read.prefix}/pulls/{pr['number']}/requested_reviewers"
                proof["requests"], proof["requests_at"] = attempt(
                    lambda: client.get(endpoint, public=True), clock, failures)

    for read in reads:
        enrich_cards(client, read, clock)
        for pr, proof in read.primary:
            card = project_pull_request(read.repo, pr, proof)
            if card is None:
                read.failures[primary_kind(pr, since, until)]["public_unverified"] += 1
                continue
            if proof.get("requests_at") and card["review_requests"]["status"] == "unavailable":
                read.failures["pending_reviews"]["invalid_response"] += 1
            read.cards.append(card)

    # Recheck every initially public repository after enrichment and projection.
    published = [public is not None and check_visibility(client, read, clock, final=True) is not None
                 for read, public in visible]
    public_repos, cards, included = [], [], []
    open_ok = merged_ok = all(published)
    for index, (read, public) in enumerate(zip(reads, published), 1):
        if not public:
            if report is not None:
                report_coverage(report, index, read)
            continue
        public_repos.append(read.repo)
        open_ok &= not read.failures["open"]
        merged_ok &= not read.failures["merged"]
        cards.extend(read.cards)
        included.extend(card["url"] for card in read.cards if (read.repo, card["number"]) in scope["included"])
        if report is not None:
            report_coverage(report, index, read, read.cards)
    statuses = [open_ok, merged_ok]
    snapshot = {
        "schema_version": 1, "mode": "live", "generated_at": utc(clock()),
        "availability": "known" if all(statuses) else "partial" if public_repos else "unavailable",
        "scope": {"repositories": public_repos, "included_prs": included,
                  "author_filter": "Configured effective authors; explicit PR allowlist additions"},
        "open_pull_requests": {"status": "known" if open_ok else "unavailable",
                               "count": sum(c["lane"] != "merged" for c in cards) if open_ok else None},
        "recent_merges": {"status": "known" if merged_ok else "unavailable",
                          "count": sum(c["lane"] == "merged" for c in cards) if merged_ok else None,
                          "since": since, "until": until},
        "cards": sorted(cards, key=lambda c: (c["repository"], c["number"])),
    }
    validate_snapshot(snapshot)
    return snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", type=Path, default=DEFAULT_SCOPE)
    parser.add_argument("--include-pr", action="append", default=[])
    parser.add_argument("--since", required=True, type=parse_time)
    parser.add_argument("--until", required=True, type=parse_time)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        scope = load_scope(args.scope, include_prs=args.include_pr)
        result = collect_snapshot(GitHubClient(final_checks=len(scope["repos"])), scope, args.since, args.until)
        args.output.write_text(json.dumps(result, indent=2) + "\n")
    except (ValueError, OSError, KeyError, TypeError):
        parser.exit(1, "Storage kanban collection unavailable; no raw API diagnostics exported.\n")


if __name__ == "__main__":
    main()

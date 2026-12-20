#!/usr/bin/env python3
"""Validate the author-readiness declaration on a pull request.

This gate checks one thing: that a human has put their name on the change and
marked the readiness declarations. It deliberately does not check code quality,
does not read the diff, and does not care whether the work was AI-assisted.

The failure it prevents is invisible in a green CI run: a change can compile,
pass every test, and still be one nobody has read. Draft PRs are skipped because
a draft is exactly where an incomplete declaration belongs.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request

READINESS_ITEMS = [
    "I reviewed the final diff and relevant existing code, understand the change and its edge cases, and take responsibility for the complete PR, including AI-assisted work.",
    "I checked the evidence above, confirmed it supports the current change, and recorded meaningful validation gaps.",
    "I declare this PR ready for initial maintainer review.",
]

OWNER_PATTERN = re.compile(r"^Human owner:[ \t]*(?P<owner>\S.*)$", re.MULTILINE)
OWNER_HANDLE_PATTERN = re.compile(r"^@[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
CONTEXT = "readiness/human-owner"
DOC_URL = "{server}/{repo}/blob/main/CONTRIBUTING.md#pull-request-ownership-and-readiness"


def api_request(method, url, token, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = resp.read().decode()
    return json.loads(body) if body else {}


def evaluate(body):
    normalized = (body or "").replace("\r\n", "\n")
    failures = []
    match = OWNER_PATTERN.search(normalized)
    owner = match.group("owner").strip() if match else None
    if not owner:
        failures.append("`Human owner:` is missing. Name the person accountable for this change.")
    elif not OWNER_HANDLE_PATTERN.match(owner):
        failures.append(
            f"`Human owner:` must be a GitHub handle such as `@octocat`; found `{owner}`."
        )
    for index, item in enumerate(READINESS_ITEMS, start=1):
        escaped = re.escape(item)
        pattern = re.compile(rf"^\s*[-*]\s*\[[xX]\]\s*{escaped}\s*$", re.MULTILINE)
        if not pattern.search(normalized):
            failures.append(f"Author readiness item {index} is unchecked.")
    return owner, failures


def main():
    token = os.environ.get("GH_TOKEN")
    repo = os.environ.get("REPOSITORY")
    number = os.environ.get("PR_NUMBER")
    if not token or not repo or not number:
        print("missing GH_TOKEN, REPOSITORY or PR_NUMBER", file=sys.stderr)
        return 2
    if not number.isdigit():
        print(f"invalid PR number: {number}", file=sys.stderr)
        return 2
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    try:
        pr = api_request("GET", f"{api}/repos/{repo}/pulls/{number}", token)
    except urllib.error.HTTPError as exc:
        print(f"failed to read PR #{number}: {exc}", file=sys.stderr)
        return 2
    head_sha = pr["head"]["sha"]
    doc_url = DOC_URL.format(server=server, repo=repo)

    if pr.get("draft") is True:
        payload = {
            "state": "success",
            "context": CONTEXT,
            "description": "Draft PR; the author readiness declaration is not required yet.",
            "target_url": doc_url,
        }
        api_request("POST", f"{api}/repos/{repo}/statuses/{head_sha}", token, payload)
        print("draft PR: readiness status left passing until ready for review")
        return 0

    owner, failures = evaluate(pr.get("body"))
    if not failures:
        payload = {
            "state": "success",
            "context": CONTEXT,
            "description": f"Owned by {owner}; author readiness declared.",
            "target_url": doc_url,
        }
        api_request("POST", f"{api}/repos/{repo}/statuses/{head_sha}", token, payload)
        print(f"author readiness declared by {owner}")
        return 0

    description = failures[0][:140]
    payload = {
        "state": "failure",
        "context": CONTEXT,
        "description": description,
        "target_url": doc_url,
    }
    api_request("POST", f"{api}/repos/{repo}/statuses/{head_sha}", token, payload)
    print("The author readiness declaration is incomplete:")
    for failure in failures:
        print(f"- {failure}")
    print(f"See {doc_url}")
    return 1


if __name__ == "__main__":
    sys.exit(main())

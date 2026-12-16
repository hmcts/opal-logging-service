#!/usr/bin/env python3
"""Publish the independent master-health-gate status from trusted master code."""

import argparse
import json
import os
import re
import subprocess
import sys
from urllib.parse import quote

CONTEXT = "master-health-gate"
FIXES_MASTER_LABEL = "fixes-master"
JENKINS_BRANCH = "continuous-integration/jenkins/branch"
EXPECTED_CODEQL = {"Analyze", "Analyze (java)"}
IGNORED_JOBS = {"master-status-commenter", "master-health-gate-publisher", "comment", "report"}
EXPECTED_SIGNALS = {
    ("check", "github-actions", "build"),
    ("check", "github-actions", "CodeQL"),
    ("status", JENKINS_BRANCH),
}


class ApiError(Exception):
    pass


def gh(*args):
    result = subprocess.run(["gh", *map(str, args)], capture_output=True, check=False)
    if result.returncode:
        raise ApiError(result.stderr.decode(errors="replace").strip() or f"gh {' '.join(args)} failed")
    return result.stdout.decode()


def api(path):
    return json.loads(gh("api", path))


def pages(path, key=None):
    items = []
    for page in range(1, 101):
        separator = "&" if "?" in path else "?"
        response = api(f"{path}{separator}per_page=100&page={page}")
        batch = response[key] if key else response
        if not isinstance(batch, list):
            raise ApiError(f"Unexpected paginated response for {path}")
        items.extend(batch)
        if len(batch) < 100:
            return items
    raise ApiError(f"Pagination limit reached for {path}")


def master_sha(repo):
    return api(f"repos/{repo}/git/ref/heads/master")["object"]["sha"]


def check_key(check):
    app = check.get("app") or {}
    slug = app.get("slug")
    name = check.get("name")
    if slug == "github-actions" and name in EXPECTED_CODEQL:
        return ("check", slug, "CodeQL")
    return ("check", slug, name)


def check_state(check):
    if check.get("status") != "completed" or check.get("conclusion") is None:
        return "pending"
    if check["conclusion"] in ("success", "neutral", "skipped"):
        return "success"
    return "failure"


def status_state(status):
    state = status.get("state")
    if state == "success":
        return "success"
    if state in ("failure", "error"):
        return "failure"
    return "pending"


def snapshot(repo, sha):
    """Return newest and last completed signal per context on one commit."""
    history = {}
    checks = pages(f"repos/{repo}/commits/{sha}/check-runs?filter=all", "check_runs")
    names = {check.get("name") for check in checks if (check.get("app") or {}).get("slug") == "github-actions"}
    missing = []
    if "build" not in names:
        missing.append("build")
    if not (EXPECTED_CODEQL & names):
        missing.extend(sorted(EXPECTED_CODEQL))
    for expected in missing:
        checks.extend(pages(f"repos/{repo}/commits/{sha}/check-runs?filter=all&check_name={quote(expected)}",
                            "check_runs"))
    checks = list({check.get("id"): check for check in checks}.values())
    statuses = pages(f"repos/{repo}/commits/{sha}/statuses")
    for check in checks:
        key = check_key(check)
        if key[1] == "github-actions" and check.get("name") in IGNORED_JOBS:
            continue
        state = check_state(check)
        entry = (check.get("started_at") or check.get("completed_at") or "", check.get("id") or 0,
                 state, f"check:{key[1]}:{check.get('name')}:{check.get('conclusion')}")
        history.setdefault(key, []).append(entry)
    for status in statuses:
        context = status.get("context")
        if context == CONTEXT:
            continue
        key = ("status", context)
        state = status_state(status)
        entry = (status.get("created_at") or "", status.get("id") or 0,
                 state, f"status:{context}:{status.get('state')}")
        history.setdefault(key, []).append(entry)
    latest = {}
    completed = {}
    for key, entries in history.items():
        entries.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
        latest[key] = entries[0]
        completed[key] = next((entry for entry in entries if entry[2] != "pending"), None)
    return latest, completed


def master_health(repo):
    try:
        sha = master_sha(repo)
        latest, completed = snapshot(repo, sha)
        pending = set()
        unresolved = set()
        failures = []
        for key in set(latest) | EXPECTED_SIGNALS:
            current = latest.get(key)
            if current and current[2] == "failure":
                failures.append(current[3])
            elif not current or current[2] == "pending":
                pending.add(key)
                previous = completed.get(key)
                if previous:
                    if previous[2] == "failure":
                        failures.append(f"last-completed:{previous[3]}")
                else:
                    unresolved.add(key)
        if unresolved and not failures:
            commits = api(f"repos/{repo}/commits?sha=master&per_page=20")
            if not isinstance(commits, list) or not commits or commits[0].get("sha") != sha:
                raise ApiError("master moved while reading commit history")
            for commit in commits[1:]:
                _, older_completed = snapshot(repo, commit["sha"])
                for key in list(unresolved):
                    previous = older_completed.get(key)
                    if previous:
                        if previous[2] == "failure":
                            failures.append(f"last-completed:{previous[3]}")
                        unresolved.remove(key)
                if not unresolved:
                    break
        if master_sha(repo) != sha:
            raise ApiError("master moved while reading its checks")
        state = "failing" if failures else "building" if pending else "passing"
        return {"state": state, "sha": sha, "failures": sorted(failures)}
    except (ApiError, KeyError, ValueError, TypeError) as exc:
        print(f"Master health unknown: {exc}", file=sys.stderr)
        return {"state": "unknown", "sha": None, "failures": []}


def pr(repo, number):
    result = api(f"repos/{repo}/pulls/{number}")
    if result.get("state") != "open" or result.get("base", {}).get("ref") != "master":
        raise ApiError(f"PR #{number} must be open and target master")
    return result


def publish(repo, sha, state, description, run_url):
    existing = api(f"repos/{repo}/commits/{sha}/status").get("statuses", [])
    previous = next((item for item in existing if item.get("context") == CONTEXT), None)
    if previous and previous.get("state") == state and previous.get("description") == description:
        return
    payload = {"state": state, "context": CONTEXT, "description": description[:140], "target_url": run_url}
    result = subprocess.run(["gh", "api", f"repos/{repo}/statuses/{sha}", "-X", "POST", "--input", "-"],
                            input=json.dumps(payload).encode(), capture_output=True)
    if result.returncode:
        raise ApiError(result.stderr.decode(errors="replace"))


def publish_for_pr(repo, pull, state, description, run_url):
    head_sha = pull["head"]["sha"]
    publish(repo, head_sha, state, description, run_url)
    merge_sha = pull.get("merge_commit_sha")
    if merge_sha and merge_sha != head_sha:
        publish(repo, merge_sha, state, description, run_url)


def refresh_one(repo, number, health, run_url):
    pull = pr(repo, number)
    head_sha = pull["head"]["sha"]
    if health["state"] == "passing":
        state, description = "success", f"master {health['sha'][:12]} is passing"
    elif health["state"] == "failing":
        labels = {label.get("name") for label in pull.get("labels", [])}
        state = "success" if FIXES_MASTER_LABEL in labels else "failure"
        description = (f"fixes-master label bypasses failing master {health['sha'][:12]}" if state == "success"
                       else f"master {health['sha'][:12]} is failing")
    else:
        state, description = "pending", f"master health {health['state']}"
    if state == "success":
        current = pr(repo, number)
        if current["head"]["sha"] != head_sha or master_sha(repo) != health["sha"]:
            state, description = "pending", "PR or master changed during validation"
        elif health["state"] == "failing" and FIXES_MASTER_LABEL not in {
                label.get("name") for label in current.get("labels", [])}:
            state, description = "failure", f"master {health['sha'][:12]} is failing"
    publish_for_pr(repo, pull, state, description, run_url)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("health", "refresh"))
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--pr", type=int)
    args = parser.parse_args()
    if not args.repo or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("valid --repo is required")
    try:
        if args.command == "health":
            print(json.dumps(master_health(args.repo)))
        else:
            health = master_health(args.repo)
            numbers = [args.pr] if args.pr else [p["number"] for p in pages(f"repos/{args.repo}/pulls?state=open&base=master")]
            run_url = f"https://github.com/{args.repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '0')}"
            for number in numbers:
                refresh_one(args.repo, number, health, run_url)
            if health["state"] == "unknown":
                raise ApiError("Master health could not be determined; pending statuses published")
    except (ApiError, KeyError, ValueError, TypeError) as exc:
        print(f"master-health-gate: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

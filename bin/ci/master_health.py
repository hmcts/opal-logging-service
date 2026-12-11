#!/usr/bin/env python3
"""Publish the independent master-health-gate commit status.

Only run this file from a workflow checked out from the protected default branch.
"""
import argparse
import datetime as dt
import io
import json
import os
import re
import subprocess
import sys
import zipfile

CONTEXT = "master-health-gate"
MARKER = "<!-- master-health-bypass -->"
BOT = "github-actions[bot]"
BYPASS_WORKFLOW = ".github/workflows/bypass-master-health-gate.yml"
APPROVER_ORG = "hmcts"
APPROVER_TEAM = "opal-admins"
IGNORED_JOBS = {"master-status-commenter", "master-health-gate-publisher", "master-health-bypass", "comment", "report"}
EXPECTED_BUILD = "build"
EXPECTED_CODEQL = {"Analyze", "Analyze (java)"}


class ApiError(Exception):
    pass


def gh(*args, binary=False, allow_failure=False):
    result = subprocess.run(["gh", *map(str, args)], capture_output=True, check=False)
    if result.returncode and not allow_failure:
        raise ApiError(result.stderr.decode(errors="replace").strip() or f"gh {' '.join(args)} failed")
    return result if allow_failure else (result.stdout if binary else result.stdout.decode())


def api(path, *args):
    return json.loads(gh("api", path, *args))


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


def master_health(repo):
    try:
        sha = master_sha(repo)
        statuses = api(f"repos/{repo}/commits/{sha}/status")["statuses"]
        checks = pages(f"repos/{repo}/commits/{sha}/check-runs?filter=latest", "check_runs")
        if master_sha(repo) != sha:
            raise ApiError("master moved while reading its checks")
        latest = {}
        for check in checks:
            if check.get("name") in IGNORED_JOBS and check.get("app", {}).get("slug") == "github-actions":
                continue
            key = (check.get("app", {}).get("slug"), check.get("name"))
            if key not in latest or check.get("started_at", "") > latest[key].get("started_at", ""):
                latest[key] = check
        states = []
        failures = []
        for check in latest.values():
            conclusion = check.get("conclusion") if check.get("status") == "completed" else None
            state = "success" if conclusion in ("success", "neutral", "skipped") else (
                "pending" if conclusion is None else "failure")
            states.append(state)
            if state == "failure":
                failures.append(f"check:{check.get('app', {}).get('slug')}:{check.get('name')}:{conclusion}")
        for status in statuses:
            if status.get("context") == CONTEXT:
                continue
            state = status.get("state")
            states.append("success" if state == "success" else "pending" if state == "pending" else "failure")
            if state in ("failure", "error"):
                failures.append(f"status:{status.get('context')}:{state}")
        names = {check.get("name") for check in latest.values() if check.get("app", {}).get("slug") == "github-actions"}
        if any(state == "failure" for state in states):
            health = "failing"
        elif EXPECTED_BUILD not in names or not (EXPECTED_CODEQL & names) or not states or "pending" in states:
            health = "building"
        else:
            health = "passing"
        return {"state": health, "sha": sha, "failures": sorted(failures)}
    except (ApiError, KeyError, ValueError, TypeError) as exc:
        print(f"Master health unknown: {exc}", file=sys.stderr)
        return {"state": "unknown", "sha": None, "failures": []}


def pr(repo, number):
    result = api(f"repos/{repo}/pulls/{number}")
    if result.get("state") != "open" or result.get("base", {}).get("ref") != "master":
        raise ApiError(f"PR #{number} must be open and target master")
    return result


def comments(repo, number):
    return pages(f"repos/{repo}/issues/{number}/comments")


def approval_comment(repo, number):
    matches = [c for c in comments(repo, number) if c.get("user", {}).get("login") == BOT and MARKER in (c.get("body") or "")]
    if len(matches) > 1:
        raise ApiError(f"Duplicate bypass records on PR #{number}")
    return matches[0] if matches else None


def set_comment(repo, number, body):
    current = approval_comment(repo, number)
    if current and current.get("body") == body:
        return
    payload = json.dumps({"body": body})
    path = f"repos/{repo}/issues/comments/{current['id']}" if current else f"repos/{repo}/issues/{number}/comments"
    result = subprocess.run(["gh", "api", path, "-X", "PATCH" if current else "POST", "--input", "-"],
                            input=payload.encode(), capture_output=True)
    if result.returncode:
        raise ApiError(result.stderr.decode(errors="replace"))


def revoke(repo, number, reason):
    current = approval_comment(repo, number)
    if current and "artifact:" in (current.get("body") or ""):
        set_comment(repo, number, f"{MARKER}\nMaster health bypass revoked: {reason}\n")


def artifact_record(repo, number):
    comment = approval_comment(repo, number)
    if not comment:
        return None
    match = re.match(re.escape(MARKER) + r"\nartifact: ([0-9]+)$", comment.get("body") or "", re.MULTILINE)
    if not match:
        return None
    artifact_id = int(match.group(1))
    artifact = api(f"repos/{repo}/actions/artifacts/{artifact_id}")
    if artifact.get("expired") or artifact.get("name") != f"master-health-bypass-{number}":
        raise ApiError("Bypass artifact is expired or has the wrong name")
    run_id = artifact.get("workflow_run", {}).get("id")
    if not run_id:
        raise ApiError("Bypass artifact has no workflow run")
    run = api(f"repos/{repo}/actions/runs/{run_id}")
    if (run.get("path") != BYPASS_WORKFLOW or run.get("event") != "workflow_dispatch"
            or run.get("head_branch") != "master" or run.get("conclusion") != "success"):
        raise ApiError("Bypass artifact is not from a successful master dispatch")
    data = gh("api", f"repos/{repo}/actions/artifacts/{artifact_id}/zip", binary=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if archive.namelist() != ["approval.json"]:
            raise ApiError("Unexpected bypass artifact contents")
        record = json.loads(archive.read("approval.json"))
    if record.get("run_id") != run_id or record.get("approver") != run.get("actor", {}).get("login"):
        raise ApiError("Bypass record and workflow run do not match")
    return record


def valid_approval(repo, number, head_sha, health):
    try:
        record = artifact_record(repo, number)
        if not record:
            return None
        authorised(repo, record.get("approver"))
        if (record.get("pr") != number or record.get("head_sha") != head_sha
                or record.get("master_sha") != health["sha"] or record.get("failures") != health["failures"]
                or health["state"] != "failing" or not record.get("reason")):
            revoke(repo, number, "approval conditions changed")
            return None
        return record
    except (ApiError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        print(f"Bypass verification failed for PR #{number}: {exc}", file=sys.stderr)
        revoke(repo, number, "approval could not be verified")
        return None


def publish(repo, sha, state, description, run_url):
    existing = api(f"repos/{repo}/commits/{sha}/status").get("statuses", [])
    previous = next((s for s in existing if s.get("context") == CONTEXT), None)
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
        revoke(repo, number, "master recovered")
        state, description = "success", f"master {health['sha'][:12]} is passing"
    elif health["state"] == "failing":
        approval = valid_approval(repo, number, head_sha, health)
        state = "success" if approval else "failure"
        description = (f"Bypass by {approval['approver']} for master {health['sha'][:12]}" if approval
                       else f"master {health['sha'][:12]} is failing")
    else:
        if health["state"] == "unknown":
            revoke(repo, number, "master health is unknown")
        state, description = "pending", f"master health {health['state']}"
    # Detect movement before publishing a success. The next event or poll will handle a changed head.
    if state == "success" and (pr(repo, number)["head"]["sha"] != head_sha or master_sha(repo) != health["sha"]):
        state, description = "pending", "PR or master changed during validation"
    publish_for_pr(repo, pull, state, description, run_url)


def required_pr_checks(repo, number):
    rules = pages(f"repos/{repo}/rules/branches/master")
    required = {item["context"] for rule in rules if rule.get("type") == "required_status_checks"
                for item in rule.get("parameters", {}).get("required_status_checks", [])}
    required.discard(CONTEXT)
    if not required:
        raise ApiError("Could not establish the PR's own required check inventory")
    result = gh("pr", "checks", number, "-R", repo, "--required", "--json", "name,bucket,state", allow_failure=True)
    try:
        checks = json.loads(result.stdout)
    except ValueError as exc:
        raise ApiError(f"Could not read required PR checks: {result.stderr.decode(errors='replace')}") from exc
    own = {c.get("name"): c.get("bucket") for c in checks if c.get("name") != CONTEXT}
    if not required.issubset(own) or any(bucket not in ("pass", "skipping") for bucket in own.values()):
        raise ApiError("The PR's own required checks have not all passed")


def authorised(repo, actor):
    team_member(repo, actor)


def team_member(repo, actor):
    if repo.split("/", 1)[0].lower() != APPROVER_ORG or not actor or not re.fullmatch(r"[A-Za-z0-9-]+", actor):
        raise ApiError("Invalid organisation or approver identity")
    token = os.environ.get("OPAL_ADMIN_MEMBERSHIP_TOKEN")
    if not token:
        raise ApiError("OPAL_ADMIN_MEMBERSHIP_TOKEN is required to verify opal-admins membership")
    environment = {**os.environ, "GH_TOKEN": token}
    result = subprocess.run(
        ["gh", "api", f"orgs/{APPROVER_ORG}/teams/{APPROVER_TEAM}/memberships/{actor}"],
        capture_output=True, env=environment, check=False)
    if result.returncode:
        raise ApiError(f"Could not verify active {APPROVER_ORG}/{APPROVER_TEAM} membership for {actor}")
    try:
        membership = json.loads(result.stdout)
    except ValueError as exc:
        raise ApiError("Invalid team membership response") from exc
    if membership.get("state") != "active":
        raise ApiError(f"{actor} is not an active {APPROVER_ORG}/{APPROVER_TEAM} member")


def initial_dispatch():
    if os.environ.get("GITHUB_RUN_ATTEMPT", "1") != "1":
        raise ApiError("Bypass workflow re-runs are not allowed; start a new manual dispatch")


def validate(repo, number, reason, actor, run_id, output):
    initial_dispatch()
    if not reason.strip():
        raise ApiError("A bypass reason is required")
    authorised(repo, actor)
    if os.environ.get("GITHUB_REF") != "refs/heads/master":
        raise ApiError("Bypass must run from master")
    pull = pr(repo, number)
    required_pr_checks(repo, number)
    health = master_health(repo)
    if health["state"] != "failing" or not health["failures"]:
        raise ApiError("master must have an identified failing check or status")
    record = {"pr": number, "head_sha": pull["head"]["sha"], "master_sha": health["sha"],
              "failures": health["failures"], "approver": actor, "reason": reason.strip(),
              "approved_at": dt.datetime.now(dt.timezone.utc).isoformat(), "run_id": run_id}
    with open(output, "w", encoding="utf-8") as file:
        json.dump(record, file, indent=2)
    print(f"Validated bypass for PR #{number}, head {record['head_sha']}, master {health['sha']}")


def grant(repo, number, artifact_id, record_file, run_url):
    initial_dispatch()
    with open(record_file, encoding="utf-8") as file:
        record = json.load(file)
    if record["approver"] != os.environ.get("GITHUB_TRIGGERING_ACTOR", os.environ.get("GITHUB_ACTOR", record["approver"])):
        raise ApiError("Approval actor changed during the run")
    authorised(repo, record["approver"])
    pull = pr(repo, number)
    health = master_health(repo)
    required_pr_checks(repo, number)
    if (health["state"] != "failing" or health["sha"] != record["master_sha"]
            or health["failures"] != record["failures"] or pull["head"]["sha"] != record["head_sha"]):
        raise ApiError("Approval conditions changed before grant")
    body = (f"{MARKER}\nartifact: {artifact_id}\nMaster health bypass approved by @{record['approver']} at {record['approved_at']}.\n\n"
            f"Reason: {record['reason']}\n\nPR head: `{record['head_sha']}`; master: `{record['master_sha']}`.\n"
            f"Failures: `{', '.join(record['failures'])}`.\n")
    set_comment(repo, number, body)
    publish_for_pr(repo, pull, "success", f"Bypass by {record['approver']} for master {health['sha'][:12]}", run_url)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("health", "refresh", "validate", "grant", "revoke"))
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--pr", type=int)
    parser.add_argument("--reason")
    parser.add_argument("--actor", default=os.environ.get("GITHUB_TRIGGERING_ACTOR", os.environ.get("GITHUB_ACTOR")))
    parser.add_argument("--run-id", type=int, default=int(os.environ.get("GITHUB_RUN_ID", "0")))
    parser.add_argument("--artifact-id", type=int)
    parser.add_argument("--record", default="approval.json")
    args = parser.parse_args()
    if not args.repo or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("valid --repo is required")
    run_url = f"https://github.com/{args.repo}/actions/runs/{args.run_id}"
    try:
        if args.command == "health":
            print(json.dumps(master_health(args.repo)))
        elif args.command == "refresh":
            health = master_health(args.repo)
            numbers = [args.pr] if args.pr else [p["number"] for p in pages(f"repos/{args.repo}/pulls?state=open&base=master")]
            for number in numbers:
                refresh_one(args.repo, number, health, run_url)
            if health["state"] == "unknown":
                raise ApiError("Master health could not be determined; pending statuses published")
        elif args.command == "validate":
            validate(args.repo, args.pr, args.reason or "", args.actor, args.run_id, args.record)
        elif args.command == "grant":
            grant(args.repo, args.pr, args.artifact_id, args.record, run_url)
        else:
            initial_dispatch()
            authorised(args.repo, args.actor)
            revoke(args.repo, args.pr, args.reason or "revoked by opal-admins member")
            refresh_one(args.repo, args.pr, master_health(args.repo), run_url)
    except (ApiError, KeyError, ValueError, TypeError) as exc:
        print(f"master-health-gate: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

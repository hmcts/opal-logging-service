# Logging service master health gate

## What it does

The existing logging service runs `Template CI` (`build`) and CodeQL (`Analyze (java)`) on `master`. Jenkins also publishes branch and test results. On 30 November 2026, all four kinds of signal appeared on the latest master commit. The existing master ruleset (ID `19910521`) required `build` and `continuous-integration/jenkins/pr-head`, with strict up-to-date checks. Recheck these live settings before enforcement.

`Comment on master pipeline status` refreshes one bot warning per open PR targeting master when master is failing or building, and removes it after recovery. It runs after relevant check events, hourly at minute 7, and on manual dispatch. It scans all open PRs, including inactive ones, and paginates their comments. Unknown health fails visibly without claiming success.

`Master health gate` reads the latest master SHA, all pages of its check runs, and the combined commit statuses, then checks that master has not moved. It includes Jenkins, CodeQL, CI, and other non-notification checks. A failure wins over pending work. Missing `build` or CodeQL remains pending. The monitoring jobs and Teams notification `report` job are excluded to avoid self-reference. It publishes `master-health-gate` on each master PR's head and test merge SHA, independently of the PR's own checks. It refreshes on master check events, new and updated PRs, the hourly schedule, and manual dispatch. The privileged gate job fetches only `master_health.py` from an exact commit SHA on protected master through the GitHub API. It never checks out or runs PR code, and a failed fetch stops before publishing a status.

## Manual bypass

`Bypass master health gate` accepts an open master PR number, a nonempty reason, and an `approve` or `revoke` operation. Approval requires active membership in `hmcts/opal-admins`, confirmed with the GitHub team membership API. GitHub requires repository write access to dispatch a workflow. Re-runs are rejected. Approval also requires all other required PR checks to pass and an identified failing master signal. The workflow records the exact PR head, master SHA, failing checks, approver, time, and reason in a workflow artifact. Its bot comment is an audit pointer, not an authority record. Each gate refresh verifies the artifact's successful manual workflow run and team membership. Changed PR head, changed master SHA or failure identity, master recovery, revocation, and unverifiable or expired records invalidate approval. The gate and bypass share one serial concurrency group.

The artifact has the repository's normal retention period. Expiry invalidates a bypass on refresh. GitHub does not offer an atomic merge-time hook for this status workflow: a prior success can remain visible between a master failure or API outage and the next successful refresh. Any repository writer or integration with status-write access can publish a commit status unless the ruleset pins an expected source. Keep workflow editing restricted and select the GitHub Actions source for this context if the ruleset UI offers it. Do not treat this as a guarantee against that timing window.

## Permissions and secret

The commenter uses `contents: read`, `checks: read`, `statuses: read`, and `pull-requests: write` for comments. The gate and bypass use `contents: read`, `actions: read` for artifacts/runs, `checks: read`, `pull-requests: read`, `issues: write` for the audit comment, and `statuses: write`. No workflow edits branch protection or the ruleset.

For bypass, add an Actions repository secret `OPAL_ADMIN_MEMBERSHIP_TOKEN`: a fine-grained token owned by an HMCTS organisation member who can see `opal-admins`, with organisation **Members: read** and no repository write permission. The gate uses it only when verifying an existing approval. Missing or expired token prevents a bypass from being granted or retained. All status writes use the workflow `GITHUB_TOKEN`. Rotate the secret before expiry.

## Rollout and manual tests

1. Merge through normal review, leaving ruleset `19910521` unchanged. Confirm the commenter and gate workflows appear in Actions. Dispatch each once on master. Confirm their hourly runs around minute 7 and a status on an open PR. No merge behaviour changes yet.
2. On an open PR with passing required PR checks, confirm healthy master gives a green `master-health-gate`. Run the commenter twice to confirm one warning at most, and confirm a recovered master removes it. Check an inactive PR after an hourly run. Confirm a PR targeting another branch receives no gate.
3. When master genuinely fails, confirm the gate is red and the warning names the failing state. During a build or unknown API result, confirm it never reports green. Confirm CodeQL and Jenkins failures count. Confirm a failed PR check remains failed independently of the master gate. Use a fork PR to confirm the privileged workflows do not execute fork code.
4. Add `OPAL_ADMIN_MEMBERSHIP_TOKEN`. With red master and a clean PR, run **Bypass master health gate** as an active `opal-admins` member with a reason. Inspect its artifact, audit comment and green gate. Confirm a repository writer outside the team, an empty reason, and a PR with failed required checks are rejected. Run the gate again and confirm approval persists. Change the PR head, master SHA, or master failure; recover master; revoke; and test an unavailable membership token or artifact. Each must invalidate approval on refresh.
5. **Only after explicit approval**, edit the existing master ruleset and add `master-health-gate` as a required check, with the GitHub Actions source if available. Preserve `build`, `continuous-integration/jenkins/pr-head`, strict up-to-date checks, reviews, and all other rules. Verify the merge box blocks a healthy PR when master is red and still blocks a failing PR after a valid master bypass. Check the head/test merge SHA shown by GitHub.

## Rollback

Remove only `master-health-gate` from the existing ruleset's required checks, leaving every other rule intact. Revert these new workflows and scripts if needed. The commenter schedule can be kept or reverted separately. Historical statuses and audit comments remain visible.

## GitHub references

- [Required checks, strict mode, and status source](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets)
- [Commit statuses and workflow token permissions](https://docs.github.com/en/rest/commits/statuses)
- [Required check head versus test merge SHA](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks)
- [Workflow events and default-branch behaviour](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)
- [Workflow artifacts](https://docs.github.com/en/rest/actions/artifacts)
- [Team membership API](https://docs.github.com/en/rest/teams/members)

# Logging service master health gate

## Behaviour

The logging service has `Template CI` (`build`), CodeQL (`Analyze (java)`), Jenkins check runs, and the `continuous-integration/jenkins/branch` commit status on master. The gate reads those signals from the latest master SHA. Missing `build`, CodeQL, or Jenkins branch status is pending. Other non-notification checks and external statuses on that commit also count. Monitoring and Teams notification jobs are excluded to avoid self-reference.

If a new run is pending, the gate checks the last completed result for that signal on the same SHA, then recent master commits (up to 20) if needed. A last completed failure keeps master **failing** while the newer run is in progress. A last completed success does not make a pending current run green. A completed success for the current run supersedes an older failure. API errors and a moving master never produce a success. The commenter uses the same classification, so it keeps the master-failure warning while the last completed build is red.

`Master health gate` publishes the independent `master-health-gate` status on each open PR targeting master, on both the PR head and GitHub's test merge SHA when available. It refreshes on relevant master events, hourly at minute 7, and manual dispatch. A small `pull_request` workflow with no token permissions signals PR open/head/label changes; its `workflow_run` event asks the privileged gate to refresh all open master PRs. The privileged job ignores the signal run's artifacts and PR code. It fetches only `master_health.py` from an exact SHA on protected master through the GitHub API.

The existing PR checks remain separately required. The bot commenter creates or updates one master warning per PR while master is failing or building and removes it after recovery. It scans inactive PRs hourly and paginates comments.

## `fixes-master` exception

Create a repository label named exactly `fixes-master`. When master is failing, a PR with that label gets a successful **master-health-gate** status so a fix for master can be merged. Removing the label restores a failing gate on the next refresh. The label has no effect while master health is building or unknown, and it never changes the PR's own checks or review requirements.

This is a deliberate change from the previous `opal-admins` approval workflow. GitHub permits anyone with repository **triage** access or higher to apply and remove labels. The gate does not verify who applied `fixes-master`, record a reason, or bind the exception to a particular PR head or master SHA. The label remains effective for later master failures until removed. Use it only for a PR that fixes the failing master check, and remove it after recovery. Do not treat it as a restricted maintainer approval.

## Permissions and setup

The commenter needs `contents: read`, `checks: read`, `statuses: read`, and `pull-requests: write` for comments. The gate needs `contents: read` to fetch its trusted script, `checks: read`, `pull-requests: read`, and `statuses: write`. The `OPAL_ADMIN_MEMBERSHIP_TOKEN` secret and manual bypass workflow are no longer used. No workflow edits the ruleset.

The master ruleset observed on 30 November 2026 (ID `19910521`) required `build` and `continuous-integration/jenkins/pr-head` with strict up-to-date checks. Verify the current rules before enforcement. Adding `master-health-gate` as a required check must preserve all existing required PR checks and reviews.

## Rollout and manual tests

1. Merge through normal review and leave the ruleset unchanged. Create the `fixes-master` label. Dispatch the commenter and gate workflows on master, then check their event and minute-7 hourly runs. Confirm `PR master gate refresh signal` starts on PR and label changes and the gate follows its completion. Confirm an inactive open master PR receives a status and at most one warning comment. If fork PR workflows need approval, the hourly refresh remains the fallback.
2. Confirm a healthy master gives a green gate. Make a master build fail and verify a red gate and warning. Start a new run while that failed result is still the last completed one: the gate must stay red. After the new run succeeds, the gate must turn green and the warning must disappear. A pending run after a last completed success must stay pending.
3. With master red, add `fixes-master` to a PR with passing required PR checks. Verify only `master-health-gate` turns green. Remove the label and verify it turns red again. Confirm a failed required PR check still blocks merging despite the label. Confirm the label does not turn an unknown or building master green. Test a fork PR without executing fork code.
4. **Only after explicit approval**, add `master-health-gate` to the existing master ruleset's required checks, with GitHub Actions as the expected source if available. Preserve all existing checks, strict up-to-date behaviour, reviews, and other rules. Verify the merge box blocks a healthy PR when master is red unless `fixes-master` is applied; a failing PR check must always block.

## Limitations and rollback

A previously published successful status can remain visible between a master failure or API outage and the next successful refresh. GitHub does not provide an atomic merge-time hook for this status workflow. A repository writer or integration with status-write access can publish a status unless the ruleset pins an expected source. The `fixes-master` label is a broad exception, not an authorisation record.

This public repository uses a `pull_request` signal followed by `workflow_run` because GitHub's default policy may block `pull_request_target` in public repositories. Check the Actions runs after rollout. If the signal workflow is delayed for fork PR approval, status updates rely on the hourly run until it completes.

To roll back enforcement, remove only `master-health-gate` from the ruleset's required checks. Leave the existing PR checks and reviews intact. Then revert the gate workflow and script if needed; the commenter schedule can remain independent. Historical statuses and comments remain visible.

## GitHub references

- [Commit status history and combined status](https://docs.github.com/en/rest/commits/statuses)
- [Check-run history](https://docs.github.com/en/rest/checks/runs)
- [Label permissions](https://docs.github.com/en/issues/using-labels-and-milestones-to-track-work/managing-labels)
- [Required status checks](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets)
- [Required check head versus test merge SHA](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks)

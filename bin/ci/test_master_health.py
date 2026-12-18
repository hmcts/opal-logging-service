import importlib.util
import json
import pathlib
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("master_health", pathlib.Path(__file__).with_name("master_health.py"))
health = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(health)
REPO = "hmcts/opal-logging-service"
SHA = "a" * 40
PR_HEAD = "b" * 40
PREVIOUS = "c" * 40
BUILD = ("check", "github-actions", "build")
CODEQL = ("check", "github-actions", "CodeQL")
JENKINS = ("status", health.JENKINS_BRANCH)


def entry(state, identity="signal:failure"):
    return ("2026-12-15T10:00:00Z", 1, state, identity)


def snapshot(states, completed=None):
    latest = {key: entry(state) for key, state in states.items()}
    terminal = {key: entry(state) for key, state in (completed or states).items() if state != "pending"}
    return latest, terminal


GREEN = snapshot({BUILD: "success", CODEQL: "success", JENKINS: "success"})
BUILDING = snapshot({BUILD: "pending", CODEQL: "success", JENKINS: "success"},
                    {CODEQL: "success", JENKINS: "success"})


class MasterHealthTests(unittest.TestCase):
    def evaluate(self, current, earlier=None, history=None, end_sha=SHA):
        snapshots = [current] + ([earlier] if earlier else [])
        with patch.object(health, "master_sha", side_effect=[SHA, end_sha]), \
             patch.object(health, "snapshot", side_effect=snapshots), \
             patch.object(health, "api", return_value=history or [{"sha": SHA}, {"sha": PREVIOUS}]):
            return health.master_health(REPO)

    def test_passing_and_current_failure(self):
        self.assertEqual("passing", self.evaluate(GREEN)["state"])
        red = snapshot({BUILD: "failure", CODEQL: "success", JENKINS: "success"})
        self.assertEqual("failing", self.evaluate(red)["state"])

    def test_last_completed_red_on_same_commit_remains_failing(self):
        pending_with_red_history = snapshot(
            {BUILD: "pending", CODEQL: "success", JENKINS: "success"},
            {BUILD: "failure", CODEQL: "success", JENKINS: "success"})
        result = self.evaluate(pending_with_red_history)
        self.assertEqual("failing", result["state"])
        self.assertIn("last-completed:signal:failure", result["failures"])

    def test_last_completed_red_on_previous_commit_remains_failing(self):
        previous_red = snapshot({BUILD: "failure", CODEQL: "success", JENKINS: "success"})
        self.assertEqual("failing", self.evaluate(BUILDING, previous_red)["state"])

    def test_previous_green_does_not_make_pending_current_build_green(self):
        self.assertEqual("building", self.evaluate(BUILDING, GREEN)["state"])

    def test_new_completed_success_supersedes_older_failure(self):
        self.assertEqual("passing", self.evaluate(GREEN)["state"])

    def test_missing_expected_security_check_stays_pending_or_red(self):
        no_codeql = snapshot({BUILD: "success", JENKINS: "success"})
        self.assertEqual("building", self.evaluate(no_codeql, GREEN)["state"])
        previous_red_codeql = snapshot({BUILD: "success", CODEQL: "failure", JENKINS: "success"})
        self.assertEqual("failing", self.evaluate(no_codeql, previous_red_codeql)["state"])

    def test_missing_jenkins_status_is_not_passing(self):
        no_jenkins = snapshot({BUILD: "success", CODEQL: "success"})
        self.assertEqual("building", self.evaluate(no_jenkins, GREEN)["state"])

    def test_unknown_on_api_failure_or_master_movement(self):
        with patch.object(health, "master_sha", side_effect=health.ApiError("rate limit")):
            self.assertEqual("unknown", health.master_health(REPO)["state"])
        self.assertEqual("unknown", self.evaluate(GREEN, end_sha=PR_HEAD)["state"])

    def test_unknown_if_master_moves_during_history_lookup(self):
        result = self.evaluate(BUILDING, GREEN, history=[{"sha": PR_HEAD}])
        self.assertEqual("unknown", result["state"])

    def test_snapshot_uses_latest_pending_and_last_completed_failure(self):
        checks = [
            {"id": 2, "name": "build", "app": {"slug": "github-actions"},
             "started_at": "2026-12-15T11:00:00Z", "status": "in_progress", "conclusion": None},
            {"id": 1, "name": "build", "app": {"slug": "github-actions"},
             "started_at": "2026-12-15T10:00:00Z", "status": "completed", "conclusion": "failure"},
            {"id": 3, "name": "Analyze (java)", "app": {"slug": "github-actions"},
             "started_at": "2026-12-15T10:00:00Z", "status": "completed", "conclusion": "success"},
            {"id": 4, "name": "report", "app": {"slug": "github-actions"},
             "started_at": "2026-12-15T10:00:00Z", "status": "completed", "conclusion": "failure"},
        ]
        statuses = [
            {"id": 6, "context": health.JENKINS_BRANCH, "state": "pending", "created_at": "2026-12-15T11:00:00Z"},
            {"id": 5, "context": health.JENKINS_BRANCH, "state": "failure", "created_at": "2026-12-15T10:00:00Z"},
            {"id": 7, "context": health.CONTEXT, "state": "failure", "created_at": "2026-12-15T10:00:00Z"},
        ]
        with patch.object(health, "pages", side_effect=[checks, statuses]):
            latest, completed = health.snapshot(REPO, SHA)
        self.assertEqual("pending", latest[BUILD][2])
        self.assertEqual("failure", completed[BUILD][2])
        self.assertEqual("pending", latest[JENKINS][2])
        self.assertEqual("failure", completed[JENKINS][2])
        self.assertEqual("success", latest[CODEQL][2])
        self.assertNotIn(("check", "github-actions", "report"), latest)
        self.assertNotIn(("status", health.CONTEXT), latest)

    def test_expected_checks_are_fetched_by_name_if_general_list_omits_them(self):
        build = {"id": 1, "name": "build", "app": {"slug": "github-actions"},
                 "started_at": "2026-12-15T10:00:00Z", "status": "completed", "conclusion": "success"}
        codeql = {"id": 2, "name": "Analyze (java)", "app": {"slug": "github-actions"},
                  "started_at": "2026-12-15T10:00:00Z", "status": "completed", "conclusion": "success"}
        status = {"context": health.JENKINS_BRANCH, "state": "success", "created_at": "2026-12-15T10:00:00Z"}
        with patch.object(health, "pages", side_effect=[[], [build], [], [codeql], [status]]) as called:
            latest, _ = health.snapshot(REPO, SHA)
        self.assertEqual("success", latest[BUILD][2])
        self.assertEqual("success", latest[CODEQL][2])
        self.assertIn("check_name=build", called.call_args_list[1].args[0])

    def test_paginates_open_prs_and_comments(self):
        with patch.object(health, "api", side_effect=[[{"number": i} for i in range(100)], [{"number": 101}]]) as called:
            self.assertEqual(101, len(health.pages(f"repos/{REPO}/pulls?state=open&base=master")))
            self.assertIn("base=master", called.call_args_list[0].args[0])


class GateTests(unittest.TestCase):
    def setUp(self):
        self.red = {"state": "failing", "sha": SHA, "failures": ["last-completed:check:github-actions:build:failure"]}
        self.green = {"state": "passing", "sha": SHA, "failures": []}
        self.pull = {"state": "open", "base": {"ref": "master"}, "head": {"sha": PR_HEAD}, "labels": []}

    def test_other_base_branch_rejected(self):
        with patch.object(health, "api", return_value={"state": "open", "base": {"ref": "develop"}}):
            with self.assertRaises(health.ApiError):
                health.pr(REPO, 12)

    def test_red_master_blocks_without_label(self):
        with patch.object(health, "pr", return_value=self.pull), patch.object(health, "publish") as published:
            health.refresh_one(REPO, 12, self.red, "run")
            self.assertEqual("failure", published.call_args.args[2])

    def test_fixes_master_label_bypasses_only_master_gate(self):
        labeled = {**self.pull, "labels": [{"name": "fixes-master"}]}
        with patch.object(health, "pr", return_value=labeled), \
             patch.object(health, "master_sha", return_value=SHA), \
             patch.object(health, "publish") as published:
            health.refresh_one(REPO, 12, self.red, "run")
            self.assertEqual("success", published.call_args.args[2])
            self.assertIn("fixes-master", published.call_args.args[3])

    def test_label_removal_and_repeated_polling_restore_failure(self):
        labeled = {**self.pull, "labels": [{"name": "fixes-master"}]}
        with patch.object(health, "pr", side_effect=[labeled, labeled, self.pull, self.pull]), \
             patch.object(health, "master_sha", return_value=SHA), \
             patch.object(health, "publish") as published:
            health.refresh_one(REPO, 12, self.red, "run")
            health.refresh_one(REPO, 12, self.red, "run")
            self.assertEqual(["success", "failure"], [call.args[2] for call in published.call_args_list])

    def test_label_removed_during_refresh_cannot_publish_success(self):
        labeled = {**self.pull, "labels": [{"name": "fixes-master"}]}
        with patch.object(health, "pr", side_effect=[labeled, self.pull]), \
             patch.object(health, "master_sha", return_value=SHA), \
             patch.object(health, "publish") as published:
            health.refresh_one(REPO, 12, self.red, "run")
            self.assertEqual("failure", published.call_args.args[2])

    def test_building_and_unknown_cannot_be_bypassed_by_label(self):
        labeled = {**self.pull, "labels": [{"name": "fixes-master"}]}
        for state in ("building", "unknown"):
            with patch.object(health, "pr", return_value=labeled), patch.object(health, "publish") as published:
                health.refresh_one(REPO, 12, {"state": state, "sha": None, "failures": []}, "run")
                self.assertEqual("pending", published.call_args.args[2])

    def test_master_green_is_independent_of_pr_checks(self):
        with patch.object(health, "pr", return_value=self.pull), \
             patch.object(health, "master_sha", return_value=SHA), \
             patch.object(health, "publish") as published:
            health.refresh_one(REPO, 12, self.green, "run")
            self.assertEqual("success", published.call_args.args[2])

    def test_concurrent_master_change_prevents_success(self):
        with patch.object(health, "pr", return_value=self.pull), \
             patch.object(health, "master_sha", return_value="d" * 40), \
             patch.object(health, "publish") as published:
            health.refresh_one(REPO, 12, self.green, "run")
            self.assertEqual("pending", published.call_args.args[2])

    def test_status_publication_is_idempotent(self):
        with patch.object(health, "api", return_value={"statuses": [{"context": health.CONTEXT,
                                                                         "state": "failure", "description": "master red"}]}), \
             patch.object(health.subprocess, "run") as post:
            health.publish(REPO, PR_HEAD, "failure", "master red", "run")
            post.assert_not_called()


if __name__ == "__main__":
    unittest.main()

import importlib.util
import io
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SPEC = importlib.util.spec_from_file_location("master_health", pathlib.Path(__file__).with_name("master_health.py"))
health = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(health)
REPO = "hmcts/opal-logging-service"
SHA = "a" * 40
HEAD = "b" * 40


def check(name, conclusion="success", status="completed"):
    return {"name": name, "status": status, "conclusion": conclusion,
            "app": {"slug": "github-actions"}, "started_at": "2026-11-20T10:00:00Z"}


class MasterHealthTests(unittest.TestCase):
    def evaluate(self, checks, statuses=None, second_sha=SHA):
        with patch.object(health, "master_sha", side_effect=[SHA, second_sha]), \
             patch.object(health, "api", return_value={"statuses": statuses or []}), \
             patch.object(health, "pages", return_value=checks):
            return health.master_health(REPO)

    def test_passing_and_monitoring_check_exclusion(self):
        result = self.evaluate([check("build"), check("Analyze"), check("master-health-gate-publisher", "failure")])
        self.assertEqual("passing", result["state"])
        self.assertEqual("passing", self.evaluate([check("build"), check("Analyze (java)")])["state"])

    def test_failing_building_and_missing_checks(self):
        self.assertEqual("failing", self.evaluate([check("build", "failure"), check("Analyze")])["state"])
        self.assertEqual("building", self.evaluate([check("build"), check("Analyze", status="in_progress")])["state"])
        self.assertEqual("building", self.evaluate([check("build")])["state"])

    def test_security_and_external_status_failures(self):
        self.assertEqual("failing", self.evaluate([check("build"), check("Analyze", "failure")])["state"])
        result = self.evaluate([check("build"), check("Analyze")], [{"context": "jenkins/master", "state": "failure"}])
        self.assertEqual("failing", result["state"])
        self.assertIn("status:jenkins/master:failure", result["failures"])

    def test_unknown_on_api_failure_or_master_movement(self):
        with patch.object(health, "master_sha", side_effect=health.ApiError("rate limit")):
            self.assertEqual("unknown", health.master_health(REPO)["state"])
        self.assertEqual("unknown", self.evaluate([check("build"), check("Analyze")], second_sha=HEAD)["state"])

    def test_open_pr_pagination_and_unrelated_base_filter(self):
        with patch.object(health, "api", side_effect=[[{"number": i} for i in range(100)], [{"number": 101}]]) as mocked:
            self.assertEqual(101, len(health.pages(f"repos/{REPO}/pulls?state=open&base=master")))
            self.assertIn("base=master", mocked.call_args_list[0].args[0])


class GateTests(unittest.TestCase):
    def setUp(self):
        self.red = {"state": "failing", "sha": SHA, "failures": ["check:github-actions:Analyze:failure"]}
        self.green = {"state": "passing", "sha": SHA, "failures": []}
        self.pull = {"state": "open", "base": {"ref": "master"}, "head": {"sha": HEAD}}

    def test_pr_on_other_branch_is_rejected(self):
        with patch.object(health, "api", return_value={"state": "open", "base": {"ref": "develop"}}):
            with self.assertRaises(health.ApiError):
                health.pr(REPO, 12)

    def test_gate_independent_of_pr_pipeline(self):
        with patch.object(health, "pr", return_value=self.pull), \
             patch.object(health, "valid_approval", return_value=None), \
             patch.object(health, "publish") as published:
            health.refresh_one(REPO, 12, self.red, "run")
            self.assertEqual("failure", published.call_args.args[2])
        with patch.object(health, "pr", return_value=self.pull), \
             patch.object(health, "revoke"), patch.object(health, "master_sha", return_value=SHA), \
             patch.object(health, "publish") as published:
            health.refresh_one(REPO, 12, self.green, "run")
            self.assertEqual("success", published.call_args.args[2])

    def test_pending_on_building_or_unknown(self):
        for state in ("building", "unknown"):
            with patch.object(health, "pr", return_value=self.pull), patch.object(health, "revoke"), \
                 patch.object(health, "publish") as published:
                health.refresh_one(REPO, 12, {"state": state, "sha": None, "failures": []}, "run")
                self.assertEqual("pending", published.call_args.args[2])

    def test_head_or_master_change_invalidates_approval(self):
        record = {"pr": 12, "head_sha": HEAD, "master_sha": SHA, "failures": self.red["failures"],
                  "reason": "incident", "approver": "maintainer"}
        with patch.object(health, "artifact_record", return_value=record), patch.object(health, "authorised"), \
             patch.object(health, "revoke") as revoke:
            self.assertIsNone(health.valid_approval(REPO, 12, "c" * 40, self.red))
            self.assertEqual(1, revoke.call_count)
        with patch.object(health, "artifact_record", return_value=record), patch.object(health, "authorised"), \
             patch.object(health, "revoke") as revoke:
            self.assertIsNone(health.valid_approval(REPO, 12, HEAD, {**self.red, "sha": "c" * 40}))
            self.assertEqual(1, revoke.call_count)

    def test_valid_approval_survives_repeated_polling(self):
        record = {"pr": 12, "head_sha": HEAD, "master_sha": SHA, "failures": self.red["failures"],
                  "reason": "incident", "approver": "maintainer"}
        with patch.object(health, "artifact_record", return_value=record), patch.object(health, "authorised"), \
             patch.object(health, "revoke") as revoke:
            self.assertEqual(record, health.valid_approval(REPO, 12, HEAD, self.red))
            self.assertEqual(record, health.valid_approval(REPO, 12, HEAD, self.red))
            revoke.assert_not_called()

    def test_invalid_artifact_fails_closed(self):
        with patch.object(health, "artifact_record", side_effect=health.ApiError("gone")), \
             patch.object(health, "revoke") as revoke:
            self.assertIsNone(health.valid_approval(REPO, 12, HEAD, self.red))
            revoke.assert_called_once()

    def test_missing_reason(self):
        with self.assertRaisesRegex(health.ApiError, "reason"):
            health.validate(REPO, 12, " ", "maintainer", 10, "approval.json")

    def test_only_active_opal_admins_can_authorise(self):
        process = type("Result", (), {"returncode": 0, "stdout": b'{"state":"active","role":"member"}'})()
        with patch.dict("os.environ", {"OPAL_ADMIN_MEMBERSHIP_TOKEN": "test-read-token"}), \
             patch.object(health, "api") as api, \
             patch.object(health.subprocess, "run", return_value=process) as called:
            health.authorised(REPO, "team-member")
            api.assert_not_called()
            self.assertIn("orgs/hmcts/teams/opal-admins/memberships/team-member", called.call_args.args[0])
            self.assertEqual("test-read-token", called.call_args.kwargs["env"]["GH_TOKEN"])
        with patch.dict("os.environ", {"OPAL_ADMIN_MEMBERSHIP_TOKEN": "test-read-token"}), \
             patch.object(health.subprocess, "run", return_value=type("Result", (), {
                 "returncode": 0, "stdout": b'{"state":"pending"}'})()):
            with self.assertRaisesRegex(health.ApiError, "not an active"):
                health.authorised(REPO, "outsider")

    def test_missing_or_failed_team_verification_fails_closed(self):
        with patch.dict("os.environ", {"OPAL_ADMIN_MEMBERSHIP_TOKEN": ""}):
            with self.assertRaisesRegex(health.ApiError, "OPAL_ADMIN_MEMBERSHIP_TOKEN"):
                health.authorised(REPO, "admin-user")
        with patch.dict("os.environ", {"OPAL_ADMIN_MEMBERSHIP_TOKEN": "test-read-token"}), \
             patch.object(health.subprocess, "run", return_value=type("Result", (), {
                 "returncode": 1, "stdout": b""})()):
            with self.assertRaisesRegex(health.ApiError, "Could not verify"):
                health.authorised(REPO, "admin-user")

    def test_rerun_cannot_reuse_original_approver_identity(self):
        with patch.dict("os.environ", {"GITHUB_RUN_ATTEMPT": "2", "GITHUB_ACTOR": "opal-admin",
                                            "GITHUB_TRIGGERING_ACTOR": "outsider"}):
            with self.assertRaisesRegex(health.ApiError, "re-runs are not allowed"):
                health.validate(REPO, 12, "reason", "opal-admin", 55, "approval.json")

    def test_membership_loss_invalidates_existing_approval(self):
        record = {"pr": 12, "head_sha": HEAD, "master_sha": SHA, "failures": self.red["failures"],
                  "reason": "incident", "approver": "former-admin"}
        with patch.object(health, "artifact_record", return_value=record), \
             patch.object(health, "authorised", side_effect=health.ApiError("team membership removed")), \
             patch.object(health, "revoke") as revoke:
            self.assertIsNone(health.valid_approval(REPO, 12, HEAD, self.red))
            revoke.assert_called_once()

    def test_failed_pr_checks_reject_bypass(self):
        process = type("Result", (), {"stdout": b'[{"name":"build","bucket":"fail"}]', "stderr": b""})()
        rules = [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "build"}]}}]
        with patch.object(health, "gh", return_value=process), patch.object(health, "pages", return_value=rules):
            with self.assertRaises(health.ApiError):
                health.required_pr_checks(REPO, 12)

    def test_missing_required_pr_check_rejects_bypass(self):
        process = type("Result", (), {"stdout": b'[{"name":"build","bucket":"pass"}]', "stderr": b""})()
        rules = [{"type": "required_status_checks", "parameters": {"required_status_checks": [
            {"context": "build"}, {"context": "continuous-integration/jenkins/pr-head"}]}}]
        with patch.object(health, "gh", return_value=process), patch.object(health, "pages", return_value=rules):
            with self.assertRaises(health.ApiError):
                health.required_pr_checks(REPO, 12)

    def test_authorised_approval_record_and_grant(self):
        with tempfile.TemporaryDirectory() as directory:
            record_path = pathlib.Path(directory, "approval.json")
            good_checks = type("Result", (), {"stdout": b'[{"name":"build","bucket":"pass"},{"name":"master-health-gate","bucket":"fail"}]', "stderr": b""})()
            rules = [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "build"}]}}]
            with patch.dict("os.environ", {"GITHUB_REF": "refs/heads/master"}), \
                 patch.object(health, "authorised"), \
                 patch.object(health, "pr", return_value=self.pull), \
                 patch.object(health, "gh", return_value=good_checks), \
                 patch.object(health, "pages", return_value=rules), \
                 patch.object(health, "master_health", return_value=self.red):
                health.validate(REPO, 12, "Known unrelated failure", "maintainer", 55, record_path)
            record = json.loads(record_path.read_text())
            self.assertEqual(HEAD, record["head_sha"])
            self.assertEqual(SHA, record["master_sha"])
            with patch.object(health, "pr", return_value=self.pull), \
                 patch.object(health, "authorised"), \
                 patch.object(health, "master_health", return_value=self.red), \
                 patch.object(health, "required_pr_checks"), \
                 patch.object(health, "set_comment") as comment, \
                 patch.object(health, "publish") as publish:
                health.grant(REPO, 12, 123, record_path, "run")
                self.assertIn("artifact: 123", comment.call_args.args[2])
                self.assertEqual("success", publish.call_args.args[2])

    def test_artifact_must_belong_to_successful_manual_run(self):
        with patch.object(health, "approval_comment", return_value={"body": health.MARKER + "\nartifact: 123"}), \
             patch.object(health, "api", side_effect=[
                 {"name": "master-health-bypass-12", "expired": False, "workflow_run": {"id": 55}},
                 {"path": health.BYPASS_WORKFLOW, "event": "workflow_dispatch", "head_branch": "master",
                  "conclusion": "failure", "actor": {"login": "maintainer"}}]):
            with self.assertRaises(health.ApiError):
                health.artifact_record(REPO, 12)

    def test_verified_artifact_recovers_approval(self):
        record = {"pr": 12, "head_sha": HEAD, "master_sha": SHA, "failures": self.red["failures"],
                  "reason": "incident", "approver": "maintainer", "run_id": 55}
        zipped = io.BytesIO()
        with zipfile.ZipFile(zipped, "w") as archive:
            archive.writestr("approval.json", json.dumps(record))
        with patch.object(health, "approval_comment", return_value={"body": health.MARKER + "\nartifact: 123\n"}), \
             patch.object(health, "api", side_effect=[
                 {"name": "master-health-bypass-12", "expired": False, "workflow_run": {"id": 55}},
                 {"path": health.BYPASS_WORKFLOW, "event": "workflow_dispatch", "head_branch": "master",
                  "conclusion": "success", "actor": {"login": "maintainer"}}]), \
             patch.object(health, "gh", return_value=zipped.getvalue()):
            self.assertEqual(record, health.artifact_record(REPO, 12))

    def test_no_duplicate_comment_and_idempotent_status(self):
        with patch.object(health, "comments", return_value=[{"id": 1, "user": {"login": health.BOT}, "body": health.MARKER},
                                                         {"id": 2, "user": {"login": health.BOT}, "body": health.MARKER}]):
            with self.assertRaises(health.ApiError):
                health.approval_comment(REPO, 12)
        with patch.object(health, "api", return_value={"statuses": [{"context": health.CONTEXT,
                                                                       "state": "failure", "description": "master red"}]}), \
             patch.object(health.subprocess, "run") as post:
            health.publish(REPO, HEAD, "failure", "master red", "run")
            post.assert_not_called()

    def test_stale_success_prevented_on_concurrent_master_change(self):
        with patch.object(health, "pr", return_value=self.pull), patch.object(health, "revoke"), \
             patch.object(health, "master_sha", return_value="c" * 40), \
             patch.object(health, "publish") as publish:
            health.refresh_one(REPO, 12, self.green, "run")
            self.assertEqual("pending", publish.call_args.args[2])


if __name__ == "__main__":
    unittest.main()

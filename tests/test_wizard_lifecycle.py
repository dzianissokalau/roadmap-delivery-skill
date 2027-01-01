"""Public CLI binding and closeout probes in isolated Git projects."""

import copy
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from roadmap_delivery.policy import (
    has_blocked_remediation_guard, has_hard_stop_guard, has_state_resolved_roadmap_guard,
)
from roadmap_delivery.automation import config_revision
from tests import test_terminal_closeout
from tests.fixtures.public_readiness.offline import cli, init_repo, offline_env
from tests.test_runner_updates import FakeRunner


class Consumer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "consumer"
        self.env = offline_env(self.base)
        init_repo(self.root, self.env)

    def command(self, name, *args, code=0):
        result = cli(self.root, self.env, name, "--roadmap-slug", "fixture", *args, "--json")
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        return json.loads(result.stdout)

    def host_input(self, name, data):
        path = Path(self.env["AUTONOMOUS_ROADMAP_AUTOMATIONS_DIR"]) / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def closeout(self, *args, code=0):
        snapshot = self.host_input("readback.json", self.host.readback("fixture"))
        return self.command("terminal-closeout", "--runner-snapshot", snapshot, *args, code=code)


class WizardLifecycle(Consumer):
    """Only the product CLI writes in the generated project."""

    flags = ()

    def setUp(self):
        super().setUp()
        report = self.command(
            "wizard", "--automation-id", "fixture", "--cadence", "hourly", "--project-id", "fixture-project",
            "--initial-model", "fixture-model", "--reasoning-effort", "xhigh", "--write", *self.flags,
        )
        self.assertEqual((report["status"], report["cadence"], report["errors"]), ("written", "hourly", []))
        for flag in ("created", "edited", "activated"):
            self.assertFalse(report["live_automation"][flag])
        self.assertFalse(list(Path(self.env["AUTONOMOUS_ROADMAP_AUTOMATIONS_DIR"]).iterdir()))
        self.directory = self.root / "automation/fixture"
        self.original = self.generated_files()
        config = json.loads((Path(__file__).parent / "fixtures/wizard-lifecycle/runner.json").read_text())
        self.host = FakeRunner({**config, "cwds": [str(self.root)],
                                "prompt": report["preview"]["automation"]["prompt"]})

    def bind(self, *, snapshot=None, revision="1", context="scheduled", code=0, previous=None):
        data = self.host.readback("fixture") if snapshot is None else snapshot
        path = self.host_input("binding.json", data)
        before = Path(path).read_bytes()
        result = self.command("bind-runner", "--automation-id", "fixture", "--project-id", "fixture-project",
                              "--runner-snapshot", path, "--expected-revision", revision, "--context", context,
                              *(["--previous-revision", previous] if previous else []), code=code)
        self.assertEqual(Path(path).read_bytes(), before)
        return result

    def generated_files(self):
        return {path.relative_to(self.root): path.read_bytes()
                for folder in ("automation", "roadmaps")
                for path in (self.root / folder).rglob("*") if path.is_file()}

    def state(self):
        return json.loads((self.directory / "delivery_state.json").read_text())

    def plan(self, *args, code=0):
        config = self.host.readback("fixture")["config"]
        prompt = config["prompt"]
        expected = {"id": "fixture", "cwd": str(self.root), "project_id": "fixture-project",
                    "execution_environment": "local"}
        observed = {
            "id": config["id"], "cwd": config["cwds"][0], "project_id": config["target"]["project_id"],
            "execution_environment": config["execution_environment"], "status": config["status"],
            "model": config["model"], "reasoning_effort": config["reasoning_effort"],
            "prompt_guards": {
                "state_first": has_state_resolved_roadmap_guard(prompt),
                "terminal": has_hard_stop_guard(prompt),
                "blocked_remediation": has_blocked_remediation_guard(prompt),
            },
        }
        self.assertTrue(all(observed["prompt_guards"].values()))
        snapshot = self.host_input("planner.json", {
            "kind": "scheduled", "expected": expected, "observed": observed,
            "capabilities": {"readback": True, "status_update": True},
        })
        return self.command("plan-control", "--runner-snapshot", snapshot, *args, code=code)

    def test_t01_first_active_binds_once_and_preserves_counters(self):
        state = self.state()
        self.assertEqual(state["runner_binding"], "pending_setup")
        self.assertEqual(state["desired_runner_status"], "ACTIVE")
        self.assertEqual(state["observed_host_status"]["status"], "unknown")
        self.assertEqual(self.plan(code=1)["reason_code"], "runner_pending_setup")
        before = copy.deepcopy(self.host.config)
        self.assertEqual(self.bind()["status"], "bound")
        state = self.state()
        self.assertEqual(state["runner_binding"], "bound_scheduled")
        self.assertEqual(state["last_activation"]["readback"], state["observed_host_status"])
        self.assertTrue(state["observed_host_status"]["authoritative"])
        self.assertEqual(state["observed_host_status"]["revision"], "1")
        self.assertEqual(state["last_activation"]["previous_status"], "PLANNED")
        self.assert_active_paths()
        self.assertNotIn("invocation_context", state)
        saved = self.generated_files()
        self.assertEqual(self.bind()["status"], "already_bound")
        self.assertEqual(self.generated_files(), saved)
        self.assertEqual(self.host.config, before)
        self.assertFalse(self.host.requests)
        evidence = self.host_input("prerequisites.json", {"prerequisites_passed": True})
        self.assertTrue(self.plan("--evidence-file", evidence)["extract_phase"])
        self.host.config["target"]["project_id"] = "wrong"
        self.assertEqual(self.plan(code=1)["reason_code"], "runner_identity_mismatch")
        self.assertEqual(self.bind(code=2)["reason_code"], "identity_mismatch")
        self.assertEqual(self.generated_files(), saved)
        self.assertEqual((state["run_count"], state["stalled_run_count"]), (0, 0))

    def test_t01_paused_binding_keeps_desired_status_separate(self):
        self.host.config["status"] = "PAUSED"
        self.bind()
        state = self.state()
        self.assertEqual(state["desired_runner_status"], "ACTIVE")
        self.assertEqual(state["observed_host_status"]["status"], "PAUSED")
        self.assertEqual(self.plan(code=1)["reason_code"], "runner_paused")
        self.host.config["status"] = "ACTIVE"
        self.host.revision += 1
        self.assertEqual(self.plan()["action"], "reconcile_activation")
        self.assertEqual(self.bind(revision="2", code=2)["reason_code"], "stale_revision")
        self.assertEqual(self.state(), state)

    def assert_active_paths(self):
        state = self.state()
        road = "roadmaps/in_progress_fixture_roadmap.md"
        self.assertEqual(state["roadmap"], road)
        self.assertEqual(state["automation"]["status"], "ACTIVE")
        self.assertFalse((self.root / "roadmaps/not_started_fixture_roadmap.md").exists())
        self.assertFalse((self.directory / "activation_pending.json").exists())
        self.assertIn("Status: In Progress", (self.root / road).read_text())
        self.assertEqual(json.loads((self.directory / "review_fix_state.json").read_text())["roadmap"], road)
        self.assertIn(road, (self.directory / "automation_guide.md").read_text())
        self.assertEqual((self.directory / "delivery_log.md").read_text().count("| Runner ACTIVE"), 1)
        self.assertEqual(self.command("validate", "--context", "ci")["errors"], [])

    def test_t01_operator_activation_binds_previous_and_current_revisions_once(self):
        for operation in ("--start-run", "--record-run"):
            self.command("progress", operation, "--run-id", "prior")
        self.host.config["status"] = "PAUSED"
        self.bind()
        paused = self.generated_files()
        self.host.config.update(status="ACTIVE", updated_at=2)
        self.host.revision += 1
        for previous, revision in (("0", "2"), ("1", "1")):
            self.assertEqual(self.bind(previous=previous, revision=revision, code=2)["reason_code"], "stale_revision")
        changed = self.host.readback("fixture")
        changed["config"]["rrule"] = "FREQ=DAILY"
        self.assertEqual(self.bind(previous="1", revision="2", snapshot=changed, code=2)["reason_code"], "stale_revision")
        self.assertEqual(self.generated_files(), paused)
        self.assertEqual(self.bind(previous="1", revision="2")["status"], "activated")
        self.assert_active_paths()
        saved = self.generated_files()
        state = self.state()
        self.assertEqual((state["run_count"], state["stalled_run_count"]), (1, 1))
        self.assertEqual(state["last_activation"]["previous_revision"], "1")
        self.assertEqual(state["last_activation"]["readback"]["revision"], "2")
        self.assertEqual(self.bind(previous="1", revision="2")["status"], "already_bound")
        self.assertEqual(self.generated_files(), saved)
        self.assertFalse(self.host.requests)

    def interrupt_activation(self, filename):
        # Fail a product write after the rename. No fixture repair or state injection.
        from roadmap_delivery.cli import main
        from roadmap_delivery.state import atomic_write_text

        def interrupt(path, text):
            if path.name == filename:
                raise OSError("interrupted before " + filename)
            atomic_write_text(path, text)

        readback = self.host_input("initial.json", self.host.readback("fixture"))
        with patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(io.StringIO()), \
                patch("roadmap_delivery.migrations.atomic_write_text", side_effect=interrupt):
            self.assertEqual(main(["bind-runner", "--repo-root", str(self.root), "--roadmap-slug", "fixture",
                                   "--automation-id", "fixture", "--project-id", "fixture-project",
                                   "--runner-snapshot", readback, "--expected-revision", "1", "--json"]), 2)
        self.assertTrue((self.directory / "activation_pending.json").is_file())

    def test_t09_changed_host_after_interrupted_rename(self):
        self.interrupt_activation("review_fix_state.json")
        self.assertTrue((self.root / "roadmaps/in_progress_fixture_roadmap.md").is_file())
        saved = self.generated_files()
        pending = self.plan(code=1)
        self.assertFalse(pending["extract_phase"])
        self.assertIn("Resume bind-runner", pending["required_action"])
        result = cli(self.root, self.env, "progress", "--roadmap-slug", "fixture", "--start-run", "--run-id", "bad")
        self.assertIn("Resume bind-runner", result.stderr)
        self.host.revision += 1
        self.assertEqual(self.bind(revision="2", code=2)["reason_code"], "activation_conflict")
        self.assertEqual(self.generated_files(), saved)
        self.assertFalse(self.host.requests)

    def test_t09_recover_lost_state_replace_once(self):
        self.interrupt_activation("delivery_state.json")
        self.bind()
        self.assert_active_paths()
        self.assertEqual(self.state()["run_count"], 0)
        self.assertFalse(self.host.requests)

    def test_t09_destination_collision_preserves_both_files(self):
        destination = self.root / "roadmaps/in_progress_fixture_roadmap.md"
        destination.write_text("Independently authored roadmap.\n")
        before = self.generated_files()
        self.assertEqual(self.bind(code=2)["reason_code"], "activation_conflict")
        self.assertEqual(self.plan(code=1)["action"], "resume_binding")
        self.assertEqual(self.generated_files(), before)
        self.assertFalse(self.host.requests)

    def test_t08_verified_target_rejects_drift_and_planner_ignores_caller_override(self):
        self.bind()
        before = self.generated_files()
        args = ("--delivered-phase", self.state()["current_phase"], "--expected-revision", "1")
        snapshot = self.host_input("verified.json", self.host.readback("fixture"))
        plan = self.command("plan-retarget", *args, "--runner-snapshot", snapshot)
        self.assertEqual(plan["retarget"]["verified_revision"], "1")
        self.assertFalse(plan["retarget"]["approval_required"] or plan["retarget"]["readback_required"])
        changed = self.host.readback("fixture")
        changed["config"]["notificationPolicy"] = None
        bad = self.host_input("changed.json", changed)
        failed = self.command("plan-retarget", *args, "--runner-snapshot", bad, code=1)
        self.assertFalse(failed["state_updates"] or failed["retarget"]["verified_revision"])
        self.host.config["model"] = "unapproved"
        spoof = self.host_input("spoof.json", {"prerequisites_passed": True, "model_target_resolution": {
            "status": "resolved", "target": {"model": "unapproved", "reasoning_effort": "xhigh"}}})
        self.assertFalse(self.plan("--evidence-file", spoof, code=1)["extract_phase"])
        self.host.config.update(model="fixture-model", reasoning_effort="max")
        rejected = self.plan("--evidence-file", spoof, code=2)
        self.assertIn("configured_reasoning_above_cap", {x["code"] for x in rejected["prerequisite_errors"]})
        self.assertEqual(self.generated_files(), before)

    def test_t02_refusals_preserve_entire_setup_and_host(self):
        before = copy.deepcopy(self.host.config)
        for change, reason in [
            ({"id": "other"}, "identity_mismatch"),
            ({"cwds": [str(self.base)]}, "identity_mismatch"),
            ({"target": {"type": "project", "project_id": "other"}}, "identity_mismatch"),
            ({"execution_environment": "remote"}, "identity_mismatch"),
            ({"prompt": before["prompt"].replace("Hard stop", "Ignore")}, "runner_prompt_mismatch"),
            ({"prompt": before["prompt"].replace("automation/fixture/", "automation/other/")}, "runner_prompt_mismatch"),
            ({"model": "other"}, "automation_model_mismatch"),
            ({"reasoning_effort": "high"}, "automation_reasoning_mismatch"),
            ({"reasoning_effort": "max"}, "runner_model_bounds"),
        ]:
            with self.subTest(field=list(change), reason=reason):
                snapshot = self.host.readback("fixture")
                snapshot["config"].update(change)
                self.assertEqual(self.bind(snapshot=snapshot, code=2)["reason_code"], reason)
                self.assertEqual(self.generated_files(), self.original)
        snapshot = self.host.readback("fixture")
        snapshot["scheduler_authoritative"] = False
        self.assertEqual(self.bind(snapshot=snapshot, code=2)["reason_code"], "unsupported")
        self.assertEqual(self.bind(revision="0", code=2)["reason_code"], "stale_revision")
        self.assertEqual(self.bind(context="ci", code=2)["reason_code"], "read_only_context")
        self.assertEqual(self.generated_files(), self.original)
        self.assertEqual(self.host.config, before)
        self.assertFalse(self.host.requests)

    def test_local_config_is_an_observation_and_ci_does_not_consult_it(self):
        from roadmap_delivery.toml import dump_toml
        self.bind()
        saved = self.generated_files()
        path = Path(self.env["AUTONOMOUS_ROADMAP_AUTOMATIONS_DIR"]) / "fixture/automation.toml"
        path.parent.mkdir()
        path.write_text(dump_toml(self.host.config))
        before = path.read_bytes()
        for command in ("validate", "inspect"):
            local = self.command(command)["observed_host_status"]
            self.assertEqual(local["status"], "ACTIVE")
            self.assertTrue(local["source"] and local["revision"] and local["observed_at"])
            self.assertFalse(local["authoritative"])
            ci = self.command(command, "--context", "ci")
            self.assertEqual(ci["observed_host_status"]["status"], "unavailable")
        self.assertEqual(self.generated_files(), saved)
        self.assertEqual(path.read_bytes(), before)

    def test_t03_offline_inspection_keeps_binding_and_never_supplies_live_model(self):
        self.bind()
        saved = self.generated_files()
        for context in ("interactive", "ci"):
            for command in ("inspect", "validate"):
                result = self.command(command, "--context", context)
                self.assertEqual(result["invocation_context"], context)
                self.assertEqual(result["runner_binding"], "bound_scheduled")
                self.assertEqual(result["observed_host_status"]["status"], "unavailable")
                self.assertFalse(result["observed_host_status"]["authoritative"])
                self.assertEqual(result["control_plan"]["reason_code"], "runner_unavailable")
                self.assertFalse(result["control_plan"]["extract_phase"])
                self.assertFalse(any("automation" in item["code"] for item in result["warnings"]))
        self.assertEqual(self.command("terminal-closeout", "--context", "ci", code=2)["result"], "invalid_input")
        self.assertEqual(self.generated_files(), saved)

    def test_t04_bound_wizard_needs_real_completion_evidence(self):
        self.bind()
        saved = self.generated_files()
        evidence = self.host_input("prerequisites.json", {"prerequisites_passed": True})
        decision = self.plan("--event", "advance_phase", "--evidence-file", evidence, code=1)
        self.assertEqual(decision["reason_code"], "delivery_gate_incomplete")
        self.assertFalse(decision["completion_claim"])
        self.assertEqual(self.closeout()["status"], "nonterminal")
        self.assertEqual(self.generated_files(), saved)

    def accept_scope(self, *, label="separate_agent", origin="separate_agent"):
        """Supply new work, command output and independent fake reviewer evidence."""
        self.bind()
        state = self.state()
        run, phase = "scope-checked", state["current_phase"]
        self.command("progress", "--start-run", "--run-id", run, "--owned-file", "scope.md")
        artifact = self.root / "scope.md"
        artifact.write_text("Validated local setup. Live provisioning requires separate approval.\n")
        evidence = self.command("validate", "--context", "ci")
        self.assertFalse(evidence["errors"])
        check = self.root / "validation.json"
        check.write_text(json.dumps(evidence))
        review = self.directory / "reviews/phase-0.md"
        review.write_text(f"Reviewed at: 2026-12-30T12:00:00Z\nRoadmap: {state['roadmap']}\n"
                          f"Phase: {phase}\nProvenance: {label}\nScope accepted.\nVerdict: delivered\n")

        def sha(file):
            return hashlib.sha256(file.read_bytes()).hexdigest()

        roadmap = (self.root / state["roadmap"]).read_text()
        contract = roadmap[roadmap.index("## " + phase):]
        candidate = config_revision({"scope.md": sha(artifact)})
        receipt = dict(source="dispatcher", executor="author", actor="reviewer", dispatch_id="separate-1",
                       phase=phase, run_id=run, provenance=origin, sha256=sha(review), candidate_digest=candidate,
                       contract_digest=hashlib.sha256(contract.encode()).hexdigest())
        item = dict(schema_version=1, phase=phase, kind="accepted_phase_work", criterion_id="Scope",
                    increment_id="scope-1", previous=dict(status="unmet"),
                    current=dict(status="accepted", artifact="scope.md", artifact_sha256=sha(artifact)))
        verifier = self.root / "receipt.json"
        verifier.write_text(json.dumps(dict(
            schema_version=1, result="verified", evidence=[item], acceptance_passed=True,
            check=dict(path=check.name, sha256=sha(check), result="passed", command="validate --context ci", exit_code=0),
            review=dict(path=str(review.relative_to(self.root)), sha256=sha(review),
                        provenance=label, attestation=receipt))))
        item["verifier"] = dict(path=verifier.name, sha256=sha(verifier))
        result = self.command("progress", "--record-run", "--run-id", run,
                              "--evidence-file", self.host_input("evidence.json", [item]))
        self.assertTrue(result["progress_detected"])
        return run

    def test_t04_public_completion_with_pending_independent_review(self):
        run = self.accept_scope()
        before = copy.deepcopy(self.host.config)
        self.assertIn("latest", self.closeout("--finalize-run", "wrong", code=2)["reason"])
        first = self.closeout("--finalize-run", run, code=4)
        self.assertEqual(first["pause_outcome"], "requested")
        self.assertFalse(first["completion_claim"])
        state = self.state()
        self.assertTrue(state["all_phases_complete"])
        self.assertEqual(state["current_phase"], "finalization")
        self.assertEqual(state["final_deep_review_status"], "prompt-prepared")
        self.assertNotEqual(state["final_deep_review_prompt_file"], state["last_review"]["file"])
        self.assertIn("human merge review", (self.root / state["final_deep_review_prompt_file"]).read_text())
        self.assertEqual(self.closeout("--finalize-run", run, code=4)["action_request"], None)
        self.assertFalse(self.plan(code=4)["extract_phase"])
        self.host.pause_status_only(first["action_request"])
        self.assertEqual(self.host.config, {**before, "status": "PAUSED", "updated_at": before["updated_at"] + 1})
        self.assertTrue(self.closeout()["completion_claim"])
        log = (self.directory / "delivery_log.md").read_bytes()
        self.assertTrue(self.closeout()["completion_claim"])
        self.assertEqual(log, (self.directory / "delivery_log.md").read_bytes())
        self.assertEqual(log.count(b"Finalization:"), 1)
        self.assertEqual(len(list((self.directory / "alerts").glob("*.md"))), 1)
        self.assertEqual(len(self.host.requests), 1)
        self.assertEqual(self.state()["run_count"], 1)
        for command in ("inspect", "validate"):
            report = self.command(command, "--context", "ci")
            self.assertFalse(report.get("errors"))
            self.assertFalse(report["control_plan"]["extract_phase"])
            self.assertEqual(report["delivery_facts"], dict(
                implementation="all_phases_accepted", verification="passed", phase_verdict="delivered",
                final_deep_review="prompt_prepared", pause="confirmed_by_host", promotion="blocked"))
        # Only the new work artifact changes. The generated lifecycle records stay untouched.
        (self.root / "scope.md").write_text("Work changed after verification.")
        self.assertFalse(self.closeout()["completion_claim"])
        self.assertEqual(len(self.host.requests), 1)

    def test_t07_initial_paused_snapshot_must_not_reuse_bound_active_revision(self):
        run = self.accept_scope()
        prior = self.state()["observed_host_status"]
        self.host.config["status"] = "PAUSED"
        for _ in range(2):
            result = self.closeout("--finalize-run", run, code=4)
            self.assertEqual(result["status"], "stale_revision")
            self.assertEqual(result["attempts"], 0)
            self.assertFalse(result["completion_claim"] or result["receipt"] or result["action_request"])
            self.assertEqual(self.state()["observed_host_status"], prior)
        self.host.revision += 1
        self.assertTrue(self.closeout()["completion_claim"])
        self.assertFalse(self.host.requests)

    def test_t07_stall_rejects_reused_bound_revision_before_first_request(self):
        self.bind()
        self.stall()
        prior = self.state()["observed_host_status"]
        self.host.config["status"] = "PAUSED"
        for _ in range(2):
            stale = self.closeout(code=4)
            self.assertEqual((stale["status"], stale["attempts"]), ("stale_revision", 0))
            self.assertFalse(stale["receipt"] or stale["action_request"])
            self.assertEqual(self.state()["observed_host_status"], prior)
        self.host.revision += 1
        recovered = self.closeout()
        self.assertEqual(recovered["pause_outcome"], "confirmed_by_host")
        self.assertFalse(recovered["completion_claim"] or self.host.requests)
        self.assertEqual(self.state()["run_count"], 2)
        self.assertEqual(len(list((self.directory / "alerts").glob("*.md"))), 1)

    def test_t13_imported_claim_cannot_upgrade_provenance(self):
        run = self.accept_scope(label="fresh_context_dispatched", origin="self_review")
        prior = self.generated_files()
        result = self.closeout("--finalize-run", run, code=2)
        self.assertIn("provenance", result["reason"])
        self.assertEqual(self.generated_files(), prior)
        self.assertFalse(self.host.requests)

    def test_t07_refusal_ack_and_operator_attestation_are_distinct(self):
        self.bind()
        self.stall()
        first = self.closeout(code=4)
        intent = first["intent_id"]
        ack = self.host_input("ack.json", dict(request_id=intent, attempt=1, status="acknowledged", source="fake"))
        for _ in range(2):
            pending = self.closeout("--external-outcome", ack, code=4)
            self.assertEqual(pending["pause_outcome"], "unconfirmed")
            self.assertIsNone(pending["action_request"])
            self.assertEqual(pending["attempts"], 1)
        args = ["--automation-id", "fixture", "--intent-id", intent, "--actor", "test-operator",
                "--evidence", "local observation 1", "--reason", "operator viewed paused schedule"]
        for context in ("ci", "scheduled", "interactive"):
            result = self.command("confirm-pause", *args, "--context", context, code=2)
            self.assertEqual(result["status"], "refused")
        from roadmap_delivery.cli import main
        output = io.StringIO()
        with patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(output), \
                contextlib.redirect_stderr(io.StringIO()), patch("sys.stdin") as tty:
            tty.isatty.return_value = True
            tty.readline.return_value = f"PAUSED fixture {intent}\n"
            self.assertEqual(main(["confirm-pause", "--repo-root", str(self.root), "--roadmap-slug", "fixture",
                                   *args, "--json"]), 0)
        self.assertFalse(json.loads(output.getvalue())["scheduler_pause_confirmed"])
        self.assertEqual(self.state()["operator_pause_attestation"]["actor"], "test-operator")
        attested = self.command("terminal-closeout", code=4)
        self.assertEqual(attested["pause_outcome"], "attested_by_operator")
        self.assertIsNone(attested["receipt"])
        self.assertFalse(self.host.requests)
        self.host.config["status"] = "PAUSED"
        self.host.revision += 1
        self.assertEqual(self.closeout()["pause_outcome"], "confirmed_by_host")
        self.assertEqual(self.state()["operator_pause_attestation"]["intent_id"], intent)

    def test_t07_failure_and_lost_response_never_resend(self):
        self.bind()
        self.stall()
        request = self.closeout(code=4)
        self.assertIsNone(self.closeout(code=4)["action_request"])
        refused = self.host_input("refusal.json", dict(request_id=request["intent_id"], attempt=1,
                                                        status="permission_required", source="fake host"))
        for _ in range(2):
            result = self.closeout("--external-outcome", refused, code=4)
            self.assertEqual(result["pause_outcome"], "failed")
            self.assertIsNone(result["action_request"])
            self.assertEqual(result["attempts"], 1)
        self.assertEqual(len(list((self.directory / "alerts").glob("*.md"))), 1)

    def test_pending_stall_never_uses_manual_exemption_or_contacts_host(self):
        self.stall()
        result = self.closeout(code=4)
        self.assertEqual(result["status"], "pending_setup")
        self.assertFalse(result["completion_claim"] or result["action_request"])
        self.assertEqual(self.state()["runner_binding"], "pending_setup")
        self.assertEqual(len(list((self.directory / "alerts").glob("*.md"))), 1)

    def stall(self):
        for count, attempt in enumerate(("first", "second"), 1):
            started = self.command("progress", "--start-run", "--run-id", attempt)
            self.assertFalse(started["duplicate"])
            outcome = self.command("progress", "--record-run", "--run-id", attempt)
            self.assertEqual((outcome["run_count"], outcome["stalled_run_count"]), (count, count))
            self.assertFalse(outcome["progress_detected"])
            self.assertEqual(outcome["threshold_reached"], count == 2)
            if count == 1:
                self.assertEqual(self.closeout()["status"], "nonterminal")
                self.assertFalse(list((self.directory / "alerts").glob("*.md")))

        before_replay = self.generated_files()
        replay = self.command("progress", "--record-run", "--run-id", "second")
        self.assertTrue(replay["duplicate"])
        self.assertEqual(self.generated_files(), before_replay)

    def test_t05_two_unique_stalls_request_one_status_only_pause(self):
        self.bind()
        self.stall()
        plan = self.plan()
        self.assertEqual(plan["action"], "alert_and_pause")
        self.assertFalse(plan["extract_phase"])
        self.assertEqual([effect["operation"] for effect in plan["required_effects"]],
                         ["write_local_alert", "pause_status_only"])
        self.assertEqual(plan["required_effects"][1]["runner_id"], "fixture")

        first = self.closeout(code=4)
        repeat = self.closeout(code=4)
        self.assertEqual(first["intent_id"], repeat["intent_id"])
        self.assertIsNone(repeat["action_request"])
        request = first["action_request"]
        self.assertEqual(request["payload"], {**self.host.config, "status": "PAUSED"})
        self.host.pause_status_only(request)
        receipt = self.closeout()
        self.assertEqual(receipt["receipt"]["readback_status"], "PAUSED")
        self.assertIsNone(self.closeout()["action_request"])
        state = self.state()
        self.assertEqual((state["run_count"], state["stalled_run_count"]), (2, 2))
        self.assertEqual((state["status"], state["runner_binding"]), ("blocked", "bound_scheduled"))
        self.assertEqual(state["observed_host_status"]["status"], "PAUSED")
        self.assertEqual(len(list((self.directory / "alerts").glob("*.md"))), 1)
        self.assertEqual(len(self.host.requests), 1)

    def test_copied_project_cannot_pause_the_original_runner(self):
        self.bind()
        self.stall()
        before = self.generated_files()
        copy_root = self.base / "copy"
        init_repo(copy_root, self.env)
        shutil.copytree(self.root / "automation", copy_root / "automation")
        snapshot = self.host_input("readback.json", self.host.readback("fixture"))
        result = cli(copy_root, self.env, "terminal-closeout", "--roadmap-slug", "fixture",
                     "--runner-snapshot", snapshot, "--json")
        self.assertEqual(result.returncode, 4, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "identity_mismatch")
        self.assertIsNone(report["action_request"])
        self.assertEqual(self.generated_files(), before)
        self.assertFalse(self.host.requests)


    def test_t07_offline_cli_never_reads_from_inherited_terminal(self):
        self.bind()
        self.stall()
        intent = self.closeout(code=4)["intent_id"]
        args = ["confirm-pause", "--context", "interactive", "--automation-id", "fixture",
                "--intent-id", intent, "--actor", "operator", "--reason", "test", "--evidence", "test"]
        with patch("subprocess.run", wraps=subprocess.run) as invoked:
            self.assertEqual(self.command(*args, code=2)["status"], "refused")
            self.assertEqual(invoked.call_args.kwargs.get("stdin"), subprocess.DEVNULL)

    def test_ci_requires_consistent_pause_proof_independent_of_implementation_flag(self):
        run = self.accept_scope()
        first = self.closeout("--finalize-run", run, code=4)
        path = self.directory / "delivery_state.json"
        pending = self.state()
        self.assertEqual(self.command("validate", "--context", "ci")["errors"], [])
        self.host.pause_status_only(first["action_request"])
        self.assertTrue(self.closeout()["completion_claim"])
        confirmed = self.state()
        self.assertEqual(self.command("validate", "--context", "ci")["errors"], [])
        for flag in (True, False):
            for damage in ("absent", "attested", "contradictory", "wrong_settings", "stale_binding",
                           "wrong_context", "active", "wrong_outcome"):
                with self.subTest(flag=flag, damage=damage):
                    state = copy.deepcopy(confirmed)
                    if not flag:
                        state.pop("implementation_status")
                    if damage == "absent":
                        state.pop("terminal_closeout")
                    elif damage == "attested":
                        state.update(terminal_closeout=pending["terminal_closeout"], pause_outcome="attested_by_operator")
                    elif damage == "contradictory":
                        state["terminal_closeout"]["last_readback"]["config"]["status"] = "ACTIVE"
                    elif damage == "stale_binding":
                        state["automation"]["settings_sha256"] = "0" * 64
                    elif damage == "wrong_context":
                        state["terminal_closeout"]["context"] = "stall"
                    elif damage == "active":
                        state["configured_automation_status"] = "ACTIVE"
                    elif damage == "wrong_outcome":
                        state["pause_outcome"] = "attested_by_operator"
                    else:
                        state["terminal_closeout"]["receipt"]["settings_sha256"] = "different"
                    path.write_text(json.dumps(state))
                    result = self.command("validate", "--context", "ci", code=1)
                    self.assertIn("terminal_receipt_unproven", [x["code"] for x in result["errors"]])
                    self.assertFalse(result["terminal_closeout"]["scheduler_pause_confirmed"])
                    self.assertFalse(result["control_plan"]["completion_claim"])


class CrossPhaseLifecycle(Consumer):
    """Compose the public gates with a synthetic phase writer and host."""

    def setUp(self):
        super().setUp()
        self.directory = self.root / "automation/fixture"
        self.path = self.directory / "delivery_state.json"
        self.artifacts = {}

    def state(self):
        return json.loads(self.path.read_text())

    def setup_project(self, scheduled=True, activate=False):
        flags = ["--automation-id", "fixture", "--cadence", "hourly", "--project-id", "fixture-project",
                 "--approval-mode", "delegated_local"] if scheduled else []
        result = self.command("wizard", "--initial-model", "fixture-model", "--reasoning-effort", "high",
                              "--write", *flags)
        if scheduled:
            self.host = FakeRunner(dict(id="fixture", target=dict(type="project", project_id="fixture-project"),
                                        cwds=[str(self.root)], execution_environment="local", status="ACTIVE",
                                        model="fixture-model", reasoning_effort="high", updated_at=1,
                                        prompt=result["preview"]["automation"]["prompt"], unknown="preserved"))
            if activate:
                self.host.config["status"] = "PAUSED"
                self.bind()
                self.host.config["status"] = "ACTIVE"
                self.host.revision += 1
                self.assertEqual(self.bind("--previous-revision", "1")["status"], "activated")
                self.assertIn("in_progress_", self.state()["roadmap"])
            else:
                self.bind()
        self.road = self.root / self.state()["roadmap"]
        self.phase0 = self.state()["current_phase"]
        self.phase1 = "Phase 1 - Confirm handoff"
        self.road.write_text(self.road.read_text() + f"\n## {self.phase1}\n\n### Objective\n\nCheck delivery.\n")

    def bind(self, *args):
        return self.command("bind-runner", "--automation-id", "fixture", "--project-id", "fixture-project",
                            "--runner-snapshot", self.host_input("bind.json", self.host.readback("fixture")),
                            "--expected-revision", str(self.host.revision), *args)

    def accept(self, run, *, interrupted=False, complete=True):
        phase = self.state()["current_phase"]
        work = self.root / (run + ".txt")
        self.command("progress", "--start-run", "--run-id", run, "--owned-file", work.name)
        work.write_text("accepted " + run)

        def sha(file):
            return hashlib.sha256(file.read_bytes()).hexdigest()

        self.artifacts[work.name] = sha(work)
        log = self.root / (run + ".log")
        check = subprocess.run([sys.executable, "-I", "-S", "-c",
                                "import pathlib,sys; print(pathlib.Path(sys.argv[1]).read_text())", work.name],
                               cwd=self.root, env=self.env, capture_output=True, check=True)
        log.write_bytes(check.stdout)
        review = self.directory / "reviews" / (run + ".md")
        review.write_text(f"Reviewed at: 2026-12-30T11:00:00Z\nRoadmap: {self.state()['roadmap']}\n"
                          f"Phase: {phase}\nReviewer context: Fresh read-only reviewer\n"
                          f"Provenance: `separate_agent`\nScope {run} accepted.\n## Verdict\n\nVerdict: delivered\n")
        body = self.road.read_text()
        contract = body[body.index("## " + self.phase0):]
        attestation = dict(source="dispatcher", actor="reviewer", executor="author", dispatch_id=run,
                           candidate_digest=config_revision(self.artifacts), sha256=sha(review),
                           contract_digest=hashlib.sha256(contract.encode()).hexdigest(),
                           phase=phase, run_id=run, provenance="separate_agent")
        item = dict(schema_version=1, phase=phase, kind="accepted_phase_work", criterion_id=run,
                    increment_id=run, previous=dict(status="unmet"),
                    current=dict(status="accepted", artifact=work.name, artifact_sha256=sha(work)))
        verifier = self.root / (run + ".json")
        verifier.write_text(json.dumps(dict(schema_version=1, result="verified", acceptance_passed=complete,
            evidence=[item], check=dict(path=log.name, sha256=sha(log), result="passed",
                                       command="read " + work.name, exit_code=check.returncode),
            review=dict(path=str(review.relative_to(self.root)), sha256=sha(review),
                        provenance="separate_agent", attestation=attestation))))
        item["verifier"] = dict(path=verifier.name, sha256=sha(verifier))
        self.command("progress", "--recover-run" if interrupted else "--record-run", "--run-id", run,
                     "--evidence-file", self.host_input(run + "-evidence.json", [item]))

    def transition(self, updates):
        state = self.state()
        old = state["roadmap"]
        if self.road.name.startswith("not_started_"):
            self.road = self.road.rename(self.road.with_name("in_progress_fixture_roadmap.md"))
        new = str(self.road.relative_to(self.root))
        self.road.write_text(self.road.read_text().replace("Status: Not Started", "Status: In Progress")
                             .replace("Current phase: " + self.phase0, "Current phase: " + self.phase1))
        for name in ("automation_guide.md", "review_fix_state.json"):
            file = self.directory / name
            file.write_text(file.read_text().replace(old, new).replace(self.phase0, self.phase1))
        state.update(updates)
        state.update(roadmap=new, last_delivered_phase=self.phase0)
        self.path.write_text(json.dumps(state))

    def test_interrupted_or_partial_work_alone_cannot_close_a_phase(self):
        self.setup_project(scheduled=False)
        self.accept("first")
        self.transition(dict(current_phase=self.phase1))
        for run in ("interrupted", "partial"):
            self.accept(run, interrupted=run == "interrupted", complete=run != "partial")
            before = self.state()
            result = self.command("terminal-closeout", "--finalize-run", run, code=2)
            self.assertIn("full phase acceptance", result["reason"])
            self.assertEqual(before, self.state())

    def test_manual_rename_recovery_and_multiple_increments_keep_immutable_review(self):
        self.setup_project(scheduled=False)
        self.accept("phase-zero")
        reviewed = self.directory / "reviews/phase-zero.md"
        before = reviewed.read_bytes()
        self.transition(dict(current_phase=self.phase1))
        self.accept("partial", interrupted=True, complete=False)
        self.accept("increment", complete=False)
        self.accept("accepted")
        result = self.command("terminal-closeout", "--finalize-run", "accepted")
        self.assertTrue(result["completion_claim"])
        self.assertEqual(result["pause_outcome"], "not_applicable")
        self.assertEqual(reviewed.read_bytes(), before)
        state = self.state()
        self.assertEqual(state["candidate_files"], self.artifacts)
        self.assertEqual([r["run_id"] for r in state["phase_reviews"]], ["phase-zero", "accepted"])
        self.assertEqual(state["run_count"], 4)
        self.assertTrue(self.command("terminal-closeout")["completion_claim"])
        from roadmap_delivery.validation import verified_review
        other = dict(state, roadmap="elsewhere/delivered_fixture_roadmap.md")
        self.assertFalse(verified_review(self.root, other, state["phase_reviews"][0]))

    def retarget(self, code=0):
        return self.command("plan-retarget", "--delivered-phase", self.phase0,
                            "--expected-revision", str(self.host.revision),
                            "--runner-snapshot", self.host_input("target.json", self.host.readback("fixture")), code=code)

    def change_target(self):
        path = self.directory / "phase_model_policy.json"
        policy = json.loads(path.read_text())
        target = dict(model="other-model", reasoning_effort="xhigh")
        policy["phases"]["1"] = target
        policy["adaptive_model_policy"]["caps"].update(allowed_models=["fixture-model", "other-model"],
                                                         max_reasoning_effort="xhigh")
        path.write_text(json.dumps(policy))
        proposed = self.retarget()
        self.assertEqual(proposed["retarget"]["status"], "approved_update_available")
        self.assertFalse(proposed["state_updates"])
        self.host.config.update(target)
        self.assertFalse(self.retarget(code=1)["state_updates"])  # same revision
        self.host.revision += 1
        confirmed = self.retarget()
        self.assertEqual(confirmed["retarget"]["verified_revision"], "2")
        self.transition(confirmed["state_updates"])

    def assert_pause(self, *args):
        result = self.closeout(*args, code=4)
        self.assertEqual(result["status"], "pause_requested")
        self.assertEqual(result["action_request"]["payload"], {**self.host.config, "status": "PAUSED"})
        self.host.pause_status_only(result["action_request"])
        self.assertEqual(self.closeout()["pause_outcome"], "confirmed_by_host")
        self.assertIsNone(self.closeout()["action_request"])
        self.assertEqual(len(self.host.requests), 1)

    def test_retarget_completion_and_one_pause(self):
        self.setup_project()
        self.accept("phase-zero")
        self.change_target()
        self.accept("phase-one")
        self.assert_pause("--finalize-run", "phase-one")
        self.assertTrue(self.state()["all_phases_complete"])

    def test_operator_activation_to_interrupted_delivery_and_finalization(self):
        self.setup_project(activate=True)
        self.accept("first")
        self.transition(self.retarget()["state_updates"])
        self.command("progress", "--start-run", "--run-id", "abandoned")
        self.command("progress", "--recover-run", "--run-id", "abandoned")
        self.assertEqual(self.state()["stalled_run_count"], 1)
        self.accept("second")
        self.assertEqual(self.state()["stalled_run_count"], 0)
        self.assert_pause("--finalize-run", "second")
        self.assertEqual(self.state()["run_count"], 3)
        self.assertTrue(self.state()["final_deep_review_prompt_prepared"])
        self.assertIn("delivered_", self.state()["roadmap"])

    def stall(self):
        for run in ("one", "two"):
            self.command("progress", "--start-run", "--run-id", run)
            self.command("progress", "--record-run", "--run-id", run)

    def test_retarget_and_two_stalls_pause_unless_unrelated_settings_drift(self):
        self.setup_project()
        self.change_target()
        self.stall()
        self.host.config["unknown"] = "changed"
        self.host.revision += 1
        refused = self.closeout(code=4)
        self.assertEqual(refused["status"], "settings_changed")
        self.assertIsNone(refused["action_request"])
        self.host.config["unknown"] = "preserved"
        self.host.revision += 1
        self.assert_pause()

    def test_verified_legacy_prompt_migration_rebind_and_stalls(self):
        from roadmap_delivery.automation import RunnerError, binding_fingerprints
        from roadmap_delivery.migrations import (LEGACY_PROMPTS, plan_migration, record_verified_migration,
                                                 render_prompt, verify_migration)
        self.setup_project()
        # Model a previously bound v3 installation, separate from the wizard probes.
        state = self.state()
        self.host.config["prompt"] = render_prompt("fixture", LEGACY_PROMPTS["phase-6-v3"])
        state["automation"].update(binding_fingerprints(self.host.config))
        expected = {k: self.host.config[k] for k in ("id", "cwds", "target", "execution_environment")}
        path = self.directory / "approval_policy.json"
        plan = plan_migration(self.host.readback("fixture"), expected, "fixture",
                              json.loads(path.read_text()), policy_path=str(path))
        self.assertIn("update_prompt_only", plan["effects"])
        self.host.config.update(prompt=plan["after"]["prompt"], updated_at=2)
        self.host.revision += 1
        verified = verify_migration(plan, self.host.readback("fixture"), path, "2")
        bad = copy.deepcopy(verified)
        bad["receipt"]["after_digest"] = "mismatch"
        with self.assertRaises(RunnerError):
            record_verified_migration(state, plan, bad)
        migrated = record_verified_migration(state, plan, verified)
        self.assertEqual(record_verified_migration(migrated, plan, verified), migrated)
        self.path.write_text(json.dumps(migrated))
        self.assertEqual(self.bind()["status"], "already_bound")
        self.assertEqual(self.retarget()["retarget"]["verified_revision"], "2")
        self.stall()
        self.assert_pause()


class DelegatedTarget(Consumer):
    def test_t06_custom_threshold_and_independent_opt_outs(self):
        for disabled in ("completion", "stall"):
            with self.subTest(disabled=disabled):
                self.root = self.base / disabled
                init_repo(self.root, self.env)
                report = self.command("wizard", "--automation-id", "fixture", "--cadence", "hourly",
                                      "--project-id", "fixture-project", "--initial-model", "fixture-model",
                                      "--reasoning-effort", "xhigh", "--max-stalled-runs", "3",
                                      "--no-pause-on-" + disabled, "--write")
                config = json.loads((Path(__file__).parent / "fixtures/wizard-lifecycle/runner.json").read_text())
                self.host = FakeRunner({**config, "cwds": [str(self.root)], "prompt": report["preview"]["automation"]["prompt"]})
                self.command("bind-runner", "--automation-id", "fixture", "--project-id", "fixture-project",
                             "--runner-snapshot", self.host_input("before.json", self.host.readback("fixture")),
                             "--expected-revision", "1")
                for number in range(1, 4):
                    self.command("progress", "--start-run", "--run-id", str(number))
                    record = self.command("progress", "--record-run", "--run-id", str(number))
                    self.assertEqual(record["stalled_run_count"], number)
                    self.assertEqual(record["threshold_reached"], number == 3)
                    if number < 3:
                        self.assertEqual(self.closeout()["status"], "nonterminal")
                if disabled == "stall":
                    result = self.closeout()
                    self.assertEqual(result["pause_outcome"], "disabled_by_policy")
                    self.assertIsNone(result["action_request"])
                else:
                    self.host.pause_status_only(self.closeout(code=4)["action_request"])
                    self.assertEqual(self.closeout()["pause_outcome"], "confirmed_by_host")

    def test_t08_preapproved_retarget_requires_independent_readback(self):
        wizard = self.command("wizard", "--automation-id", "fixture", "--cadence", "hourly",
                              "--project-id", "fixture-project", "--initial-model", "fixture-model",
                              "--approval-mode", "delegated_local", "--reasoning-effort", "xhigh", "--write")
        config = json.loads((Path(__file__).parent / "fixtures/wizard-lifecycle/runner.json").read_text())
        host = FakeRunner({**config, "cwds": [str(self.root)], "prompt": wizard["preview"]["automation"]["prompt"]})
        readback = self.host_input("before.json", host.readback("fixture"))
        self.command("bind-runner", "--automation-id", "fixture", "--project-id", "fixture-project",
                     "--runner-snapshot", readback, "--expected-revision", "1")
        state_path = self.root / "automation/fixture/delivery_state.json"
        state = state_path.read_bytes()
        phase = json.loads(state)["current_phase"]

        def plan(revision, code=0):
            observed = self.host_input("active.json", host.readback("fixture"))
            return self.command("plan-retarget", "--automation-id", "fixture", "--delivered-phase", phase,
                                "--runner-snapshot", observed, "--expected-revision", revision, code=code)

        host.config.update(reasoning_effort="high")
        host.revision += 1
        proposal = plan("2")
        self.assertEqual(proposal["retarget"]["status"], "approved_update_available")
        self.assertFalse(proposal["retarget"]["approval_required"])
        self.assertTrue(proposal["retarget"]["readback_required"])
        self.assertIsNone(proposal["retarget"]["verified_revision"])
        # The fake host performs only the authorized field change.
        host.config.update(reasoning_effort=proposal["retarget"]["effective_reasoning_effort"])
        host.revision += 1
        self.assertFalse(plan("2", code=1)["state_updates"])
        confirmed = plan("3")
        self.assertEqual(confirmed["retarget"]["verified_revision"], "3")
        self.assertEqual(confirmed["retarget"]["status"], "not_needed")
        self.assertEqual(confirmed["state_updates"]["configured_automation_reasoning_effort"], "xhigh")
        self.assertEqual(state_path.read_bytes(), state)
        self.assertFalse(host.requests)


class ManualLifecycle(Consumer):
    def test_no_binding_without_policy_authority(self):
        report = self.command("wizard", "--write", "--cadence", "hourly", "--initial-model", "fixture-model",
                              "--approval-mode", "custom", "--approval-operation", "write_state_log_review_artifacts=deny")
        config = json.loads((Path(__file__).parent / "fixtures/wizard-lifecycle/runner.json").read_text())
        host = FakeRunner({**config, "cwds": [str(self.root)], "prompt": report["preview"]["automation"]["prompt"]})
        path = self.root / "automation/fixture/delivery_state.json"
        before = path.read_bytes()
        result = self.command("bind-runner", "--automation-id", "fixture", "--project-id", "fixture-project",
                              "--runner-snapshot", self.host_input("binding.json", host.readback("fixture")),
                              "--expected-revision", "1", code=2)
        self.assertEqual(result["reason_code"], "permission_required")
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(host.requests)

    def test_manual_setup_and_stall_without_a_runner_store(self):
        Path(self.env["AUTONOMOUS_ROADMAP_AUTOMATIONS_DIR"]).rename(self.base / "unused")
        self.command("wizard", "--write")
        for cmd in ("inspect", "validate"):
            result = self.command(cmd)
            self.assertEqual(result["runner_binding"], "manual")
            self.assertFalse(any("automation" in item["code"] for item in result["warnings"]))
        preflight = self.command("phase-preflight")
        self.assertFalse(any(issue["code"] == "runner_readback_missing"
                             for phase in preflight["phases"] for issue in phase["issues"]))
        target = self.command("plan-retarget", "--delivered-phase", "Phase 0 - Scope Confirmation")
        self.assertEqual(target["retarget"]["status"], "not_applicable")
        self.assertFalse(target["retarget"]["readback_required"] or target["retarget"]["update_required"])
        for attempt in ("one", "two"):
            self.command("progress", "--start-run", "--run-id", attempt)
            self.command("progress", "--record-run", "--run-id", attempt)
        result = self.command("terminal-closeout")
        self.assertEqual(result["status"], "not_applicable")
        self.assertIsNone(result["action_request"])
        self.assertFalse(Path(self.env["AUTONOMOUS_ROADMAP_AUTOMATIONS_DIR"]).exists())


class TerminalControls(Consumer):
    """Independent terminal inputs, never substituted into a wizard project."""

    def setUp(self):
        super().setUp()
        self.host = FakeRunner()
        self.path = test_terminal_closeout.TerminalCloseoutTests().fixture(self.root)
        self.output = self.path.parent / "verification.txt"

    def request_pause(self):
        result = self.closeout(code=4)
        self.assertEqual(result["status"], "pause_requested")
        self.assertFalse(result["completion_claim"])
        self.assertIsNone(result["receipt"])
        request = result["action_request"]
        self.assertEqual(request["operation"], "pause_status_only")
        self.assertEqual(request["request_id"], result["intent_id"])
        self.assertEqual(request["runner_id"], self.host.config["id"])
        self.assertEqual(request["payload"], {**self.host.config, "status": "PAUSED"})
        self.host.pause_status_only(request)
        return result

    def test_t04_local_verification_present_but_acknowledgement_is_not_proof(self):
        self.assertTrue(self.output.is_file())
        requested = self.request_pause()
        ack = self.host_input("ack.json", {
            "request_id": requested["intent_id"], "attempt": requested["external_attempt"],
            "status": "acknowledged", "source": "isolated fake host",
        })
        pending = self.command("terminal-closeout", "--external-outcome", ack, code=4)
        self.assertEqual(pending["state_status"], "completed_pending_pause")
        self.assertEqual(pending["intent_id"], requested["intent_id"])
        journal = json.loads(self.path.read_text())["terminal_closeout"]
        self.assertEqual(journal["external_outcomes"], [json.loads(Path(ack).read_text())])
        self.assertEqual(pending["status"], "pause_unconfirmed")
        self.assertEqual(pending["pause_outcome"], "unconfirmed")
        self.assertIn("scheduler readback", pending["required_action"])
        self.assertFalse(pending["completion_claim"])
        self.assertIsNone(pending["receipt"])
        self.assertIsNone(pending["action_request"])
        for _ in range(2):
            confirmed = self.closeout()
            self.assertTrue(confirmed["completion_claim"])
            self.assertEqual(confirmed["receipt"]["readback_status"], "PAUSED")
            self.assertEqual(confirmed["receipt"]["request_id"], requested["intent_id"])
            self.assertIsNone(confirmed["action_request"])
        self.assertEqual(len(self.host.requests), 1)

    def test_t04_legacy_missing_policy_still_requests_only_a_pause(self):
        (self.path.parent / "approval_policy.json").rename(self.base / "withheld-policy.json")
        requested = self.request_pause()
        confirmed = self.closeout()
        self.assertTrue(confirmed["completion_claim"])
        self.assertEqual(confirmed["receipt"]["request_id"], requested["intent_id"])
        self.assertEqual(confirmed["receipt"]["readback_status"], "PAUSED")
        self.assertIsNone(confirmed["action_request"])
        self.assertEqual(len(self.host.requests), 1)

    def test_t04_missing_local_output_prevents_completion_even_with_pause_proof(self):
        self.output.rename(self.base / "withheld.txt")
        self.request_pause()
        paused = self.closeout()
        self.assertEqual(paused["receipt"]["readback_status"], "PAUSED")
        self.assertFalse(paused["completion_claim"])
        self.assertEqual(paused["state_status"], "completed_pending_pause")
        self.assertIn("final verification", paused["required_action"])
        self.assertEqual(len(self.host.requests), 1)

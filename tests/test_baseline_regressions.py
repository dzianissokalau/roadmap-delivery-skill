"""Offline controls from e532ee9, reconciled on 0.3.1.

R05, R07 and R10 are enforced. R06 is measured per
surface by the scanner and test_privacy_sanitization, never from a personal
checkout here. B2 retires the R02, R03, R08 and R09 expected failures.
"""

import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest

from roadmap_delivery.automation import _terminal_evidence
from roadmap_delivery.control import decide_control
from roadmap_delivery.state import review_verdict
from tests.fixtures.public_readiness.offline import (
    DEMO_ARGS, DEMO_ID, ROOT, cli, demo_consumer, init_repo, offline_env,
)


def active_runner(root):
    identity = {"id": "probe", "cwd": str(root), "project_id": "offline", "execution_environment": "local"}
    return {
        "kind": "scheduled", "expected": identity,
        "observed": {
            **identity, "status": "ACTIVE", "model": "fixture-model", "reasoning_effort": "xhigh",
            "prompt_guards": {"state_first": True, "terminal": True, "blocked_remediation": True},
        },
        "capabilities": {"readback": True, "status_update": True},
    }


class OfflineCase(unittest.TestCase):
    @staticmethod
    def run_json(root, env, command, *args, code=0):
        result = cli(root, env, command, *args, "--json")
        if result.returncode != code:
            raise AssertionError(f"{command} returned {result.returncode}, expected {code}")
        return json.loads(result.stdout)


class SharedObservations(OfflineCase):
    """Collect read-only results once, before any expected-failure assertion."""

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.base = Path(temporary.name).resolve()


class WizardControls(SharedObservations):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = offline_env(cls.base)
        repo = cls.base / "hourly"
        init_repo(repo, env)
        slug = ("--roadmap-slug", "probe")
        args = (*slug, "--automation-id", "probe", "--cadence", "hourly", "--initial-model", "fixture-model", "--write")
        report = cls.run_json(repo, env, "wizard", *args, "--reasoning-effort", "xhigh")
        cls.wizard_status = report["status"]
        path = Path("automation/probe/delivery_state.json")
        cls.state = json.loads((repo / path).read_text())
        cls.runner = active_runner(repo)
        from tests.test_runner_updates import CONFIG, FakeRunner
        host = FakeRunner({**CONFIG, "id": "probe", "cwds": [str(repo)], "reasoning_effort": "xhigh",
                           "prompt": report["preview"]["automation"]["prompt"]})
        snapshot = cls.base / "readback.json"
        snapshot.write_text(json.dumps(host.readback("probe")))
        cls.activation = cls.run_json(repo, env, "bind-runner", *slug, "--automation-id", "probe",
                                      "--project-id", "fixture-project", "--expected-revision", "1",
                                      "--runner-snapshot", str(snapshot))

        # Drive both attempts without ever replacing generated status or kind.
        for attempt in ("first", "second"):
            for mode in ("--start-run", "--record-run"):
                progress = cls.run_json(repo, env, "progress", *slug, mode, "--run-id", attempt)
        cls.progress = progress
        cls.closeout = cls.run_json(repo, env, "terminal-closeout", *slug, "--runner-snapshot", str(snapshot), code=4)

        invalid = cls.base / "maximum"
        init_repo(invalid, env)
        cls.maximum = cls.run_json(invalid, env, "wizard", *args, "--reasoning-effort", "max", code=1)
        cls.partial = (invalid / path).exists()

    def test_r01_hourly_baseline_and_scheduled_control(self):
        self.assertEqual(self.wizard_status, "written")
        self.assertEqual((self.progress["run_count"], self.progress["stalled_run_count"]), (2, 2))
        self.assertTrue(self.progress["threshold_reached"])
        self.assertIsNone(self.state["configured_automation_status"])
        self.assertEqual(self.state["runner_binding"], "pending_setup")
        self.assertEqual(self.closeout["status"], "pause_requested")
        # Independent decision control only. Never write this into the wizard project.
        bound = {"status": "not_started", "configured_automation_status": "PAUSED",
                 "required_model": "fixture-model", "required_reasoning_effort": "xhigh"}
        activation = decide_control(bound, runner=self.runner)
        self.assertEqual(activation["action"], "reconcile_activation")
        self.assertFalse(activation["extract_phase"])
        self.assertEqual(activation["proposed_state_changes"]["configured_automation_status"], "ACTIVE")
        stalled = dict(bound, stalled_run_count=2, max_stalled_runs=2)
        self.assertEqual(decide_control(stalled, runner=self.runner)["action"], "alert_and_pause")

    def test_r08_b2_unknown_maximum_rejected_before_write(self):
        self.assertEqual([e["code"] for e in self.maximum["errors"]], ["host_support_unverified"])
        self.assertFalse(self.maximum["readback"]["ran"])

    def test_r01_b1_matching_first_activation_reconciles(self):
        self.assertEqual(self.activation["runner_binding"], "bound_scheduled")
        self.assertEqual(self.activation["observed_host_status"]["status"], "ACTIVE")

    def test_r01_b1_hourly_stalls_request_pause(self):
        self.assertEqual(self.closeout["action_request"]["runner_id"], "probe")

    def test_r08_b2_rejected_effort_leaves_no_partial_state(self):
        self.assertFalse(self.partial)


class ValidatorControls(SharedObservations):
    EXPECTED = {
        "missing_review_artifact": ["review_artifact_missing"],
        "stale_lifecycle_filename": ["roadmap_lifecycle_filename_mismatch"],
        "mismatched_automation_status": ["automation_status_mismatch"],
        "insufficient_verification_evidence": ["verification_evidence_missing"],
    }

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.observed = {}
        for case in ("clean_delivery", *cls.EXPECTED):
            base = cls.base / case
            base.mkdir()
            root, env = demo_consumer(base)
            path = root / "automation/demo_roadmap/delivery_state.json"
            state = json.loads(path.read_text())
            review = root / state["last_review"]["file"]
            if case == "clean_delivery":
                cls.verdict = review_verdict(review.read_text())
            elif case == "missing_review_artifact":
                review.rename(base / "withheld.md")
            elif case == "stale_lifecycle_filename":
                stale = "roadmaps/not_started_demo_roadmap.md"
                (root / state["roadmap"]).rename(root / stale)
                state["roadmap"] = stale
                path.write_text(json.dumps(state))
            elif case == "mismatched_automation_status":
                config = base / "runners" / DEMO_ID / "automation.toml"
                config.write_text(config.read_text().replace('status = "ACTIVE"', 'status = "PAUSED"'))
            else:
                state["last_verification"]["checks"] = []
                path.write_text(json.dumps(state))
            result = cli(root, env, "validate", *DEMO_ARGS, "--json")
            report = json.loads(result.stdout)
            errors = [item["code"] for item in report["errors"]]
            if result.returncode != int(bool(errors)):
                raise AssertionError(f"Invalid CLI status for {case}")
            if case == "clean_delivery":
                cls.clean_errors = errors
                cls.clean_warnings = [item["code"] for item in report["warnings"]]
            else:
                cls.observed[case] = errors

    def test_r02_r03_public_validator_and_single_verdict_control(self):
        self.assertEqual(self.clean_errors, [])
        self.assertEqual(self.clean_warnings, ["worktree_dirty"])
        self.assertEqual(review_verdict("Verdict: delivered\n"), "delivered")

    def test_r02_b2_public_validator_rejects_all_four_by_exact_code(self):
        self.assertEqual(self.observed, self.EXPECTED)

    def test_r03_b2_runtime_accepts_equivalent_demo_declarations(self):
        self.assertEqual(self.verdict, "delivered")


class PreflightControls(SharedObservations):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        root, env = demo_consumer(cls.base)
        plan = root / "roadmaps/in_progress_demo_roadmap.md"
        original = plan.read_text()

        def approvals(section):
            plan.write_text(original + "\n## Phase 3 - Offline example\n\n" + section + "\n")
            report = cls.run_json(root, env, "phase-preflight", *DEMO_ARGS)
            phase = report["phases"][-1]
            if phase["key"] != "3":
                raise AssertionError("Preflight did not inspect the appended fixture")
            return {item["operation"]: item["decision"] for item in phase["approvals"]}

        cls.requested = approvals("### Required Verification\n\n```bash\ngit push\n```")
        cls.forbidden = approvals("### Non-Goals\n\nDo not execute git push. Do not edit files outside phase scope.")
        cls.example = approvals("### Examples\n\nExample only: git push")

    def test_r09_t10_real_request_and_prose_observations(self):
        self.assertEqual(self.requested, {"push_current_phase_branch": "ask"})

    def test_r09_b2_t10_non_goals_and_examples_are_not_requests(self):
        self.assertEqual((self.forbidden, self.example), ({}, {}))


class ReadinessObservations(OfflineCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()

    def test_r04_output_dependency_is_separate_from_pause_confirmation(self):
        state = {"status": "completed_pending_pause", "last_verification": {"status": "passed", "output_file": "run.json"},
                 "last_review": {"verdict": "delivered", "file": "review.md"},
                 "final_deep_review_prompt_prepared": True, "final_deep_review_prompt_file": "prompt.md"}
        (self.base / "review.md").write_text("Verdict: delivered\n")
        (self.base / "prompt.md").write_text("Independent review requested.\n")
        self.assertFalse(_terminal_evidence(self.base, state)["final_verification_passed"])
        (self.base / "run.json").write_text("{}")
        evidence = _terminal_evidence(self.base, state)
        for gate in ("final_verification_passed", "delivered_review", "final_deep_review_prompt_present"):
            self.assertTrue(evidence[gate])
        evidence["pause_request_accepted"] = True
        pending = decide_control(state, evidence=evidence, runner=active_runner(self.base))
        self.assertEqual(pending["reason_code"], "pause_unconfirmed")
        self.assertFalse(pending["completion_claim"])

    def test_r05_a2_consumer_defaults_and_required_review(self):
        root, env = demo_consumer(self.base)
        args = (*DEMO_ARGS, "--report-file", str(self.base / "action.json"))
        good = self.run_json(root, env, "github-action", *args)
        self.assertEqual(good["outputs"]["review-evidence-status"], "present")
        for key in ("adapter-status", "privacy-status"):
            self.assertEqual(good["outputs"][key], "not-requested")
        forced = self.run_json(root, env, "github-action", *args, "--adapter-check", code=1)
        self.assertEqual(forced["outputs"]["adapter-status"], "failed")
        self.assertEqual(forced["errors"][0]["code"], "framework_check_unavailable")
        state = json.loads((root / "automation/demo_roadmap/delivery_state.json").read_text())
        (root / state["last_review"]["file"]).rename(self.base / "withheld.md")
        bad = self.run_json(root, env, "github-action", *args, code=1)
        self.assertEqual(bad["outputs"]["review-evidence-status"], "missing")
        self.assertEqual(bad["outputs"]["validation-status"], "failed")

    def test_r07_a3_exact_archive_and_direct_license_inventory(self):
        output = self.base / "bundles"
        build = subprocess.run([sys.executable, "scripts/build_release.py", "--output-dir", str(output), "--json"],
                               cwd=ROOT, env=offline_env(self.base), capture_output=True, text=True)
        self.assertEqual(build.returncode, 0, build.stderr or build.stdout)
        expected = (ROOT / "LICENSE").read_bytes()
        licensed = {}
        for item in json.loads(build.stdout)["artifacts"]:
            if not item["filename"].endswith(".tar.gz"):
                continue
            with tarfile.open(output / item["filename"]) as archive:
                prefix = archive.getnames()[0].split("/")[0]
                name = prefix + "/LICENSE"
                licensed[item["kind"]] = name in archive.getnames()
                self.assertEqual(archive.getnames().count(name), 1)
                self.assertEqual(archive.extractfile(name).read(), expected)
                self.assertEqual(archive.getmember(name).mode, 0o644)
                self.assertFalse(any("/references/LICENSE" in n or n.endswith("/NOTICE") for n in archive.getnames()))
        self.assertEqual(licensed, {
            "source_archive": True, "cli_source_package": True, "codex_skill_package": True,
            "claude_plugin_package": True, "generic_markdown_pack": True, "schema_bundle": True,
        })
        for folder in ("skill/roadmap-delivery-skill", "dist/claude"):
            self.assertTrue((ROOT / folder).is_dir())
            self.assertEqual((ROOT / folder / "LICENSE").read_bytes(), expected)

    def test_r08_a4_quickstart_strict_warnings(self):
        root = self.base / "quickstart"
        env = offline_env(self.base)
        init_repo(root, env)
        args = ("--roadmap-slug", "example-roadmap", "--automation-id", "example-roadmap-delivery")
        self.run_json(root, env, "scaffold", *args, "--approval-mode", "conservative")
        allowed = {"missing_automation_config", "current_branch_name_mismatch", "worktree_dirty"}
        flags = [part for code in sorted(allowed) for part in ("--allow-warning", code)]
        result = self.run_json(root, env, "validate", *args, "--strict", *flags, code=1)
        self.assertEqual(result["errors"], [])
        self.assertEqual({w["code"] for w in result["warnings"]} - allowed,
                         {"empty_review_dir", "automation_model_unknown", "automation_reasoning_unknown"})
        guide = (ROOT / "docs/quickstart.md").read_text()
        version = (ROOT / "VERSION").read_text().strip()
        for package in ("codex-skill", "claude-plugin"):
            self.assertIn(f"roadmap-delivery-{package}-{version}.tar.gz", guide)
        setup = guide.split("## Path 2:", 1)[1].split("## First Run", 1)[0]
        codes = re.findall(r"--allow-warning (\w+)", setup)
        self.assertCountEqual(codes, allowed | {"empty_review_dir", "automation_model_unknown", "automation_reasoning_unknown"})
        flags = [part for code in codes for part in ("--allow-warning", code)]
        self.run_json(root, env, "validate", *args, "--strict", *flags)

    def test_r10_a2_manual_dispatch_without_shell_interpolation(self):
        workflow = (ROOT / ".github/workflows/host-smoke-nightly.yml").read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("permissions:\n  contents: read", workflow)
        blocks = re.findall(r"(?m)^        run: \|\n((?:          .*\n)+)", workflow)
        self.assertTrue(blocks)
        self.assertNotIn("${{ inputs.", "\n".join(blocks))
        for host in ("codex", "claude"):
            self.assertIn(host.upper() + "_BINARY: ${{ inputs." + host + "_binary }}", workflow)
            self.assertIn(f'--{host}-binary "${host.upper()}_BINARY"', workflow)


if __name__ == "__main__":
    unittest.main()

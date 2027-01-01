import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


class OnboardingWizardTests(unittest.TestCase):
    maxDiff = None

    def run_cli(self, *args, env=None, allowed_returncodes=(0,)):
        proc = subprocess.run(
            [sys.executable, "-m", "roadmap_delivery.cli", *args],
            cwd=REPO_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
        )
        self.assertIn(proc.returncode, allowed_returncodes, proc.stderr or proc.stdout)
        return proc

    def env_for(self, tmp):
        env = os.environ.copy()
        env["AUTONOMOUS_ROADMAP_AUTOMATIONS_DIR"] = str(Path(tmp) / "home" / "automations")
        return env

    def test_documented_strict_commands_in_empty_consumer(self):
        import re
        import shlex
        from tests.fixtures.public_readiness.offline import init_repo, offline_env
        for guide, section, end in (("onboarding-wizard", "## Target Commands", "## Safety Warnings"),
                                    ("quickstart", "## Path 2:", "## First Run")):
            with self.subTest(guide=guide), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                env = offline_env(base)
                root = base / "consumer"
                init_repo(root, env)
                text = (REPO_ROOT / f"docs/{guide}.md").read_text().split(section)[1].split(end)[0]
                commands = re.findall(r"^python3 -m roadmap_delivery\.cli [^\n]+", text.replace("\\\n", " "), re.M)
                self.assertTrue(any("validate" in command and "--strict" in command for command in commands))
                for command in commands:
                    argv = shlex.split(command.replace("$PWD", str(root)))
                    self.assertIn(argv[3], {"wizard", "scaffold", "inspect", "validate"})
                    result = subprocess.run([sys.executable, *argv[1:]], cwd=root, env=env, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
                    self.assertFalse(json.loads(result.stdout).get("errors"))
                self.assertFalse(any(Path(env["AUTONOMOUS_ROADMAP_AUTOMATIONS_DIR"]).iterdir()))

    def test_v4_prompt_references_generated_files_only(self):
        import re
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            report = json.loads(self.run_cli("wizard", "--repo-root", str(root), "--roadmap-slug", "local-probe",
                                             "--write", "--json", env=self.env_for(tmp)).stdout)
            prompt = report["preview"]["automation"]["prompt"]
            self.assertNotIn("codex_phase_gated", prompt)
            for line in prompt.splitlines():
                for reference in re.findall(r"\x60(automation/.*?)\x60", line):
                    if "when present" not in line and "phase_prerequisites" not in reference:
                        self.assertTrue((root / reference).is_file(), reference)

    def test_wizard_dry_run_plans_repository_local_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp) / "repo"
            repo_root.mkdir()

            proc = self.run_cli(
                "wizard",
                "--repo-root",
                str(repo_root),
                "--roadmap-slug",
                "pilot-roadmap",
                "--automation-id",
                "pilot-roadmap-delivery",
                "--json",
                env=self.env_for(tmp),
            )
            report = json.loads(proc.stdout)

            self.assertEqual(report["command"], "wizard")
            self.assertEqual(report["status"], "planned")
            self.assertTrue(report["dry_run"])
            self.assertEqual(report["approval_mode"], "conservative")
            self.assertEqual(report["model_policy"]["default_model"], "gpt-5.5")
            self.assertEqual(report["model_policy"]["default_reasoning_effort"], "xhigh")
            self.assertEqual(report["setup_choices"]["max_stalled_runs"], 2)
            self.assertTrue(report["setup_choices"]["pause_automation_on_completion"])
            self.assertTrue(report["setup_choices"]["pause_automation_on_stall"])
            self.assertFalse(report["live_automation"]["created"])
            self.assertIn(str(repo_root.resolve() / "automation" / "pilot_roadmap" / "delivery_state.json"), report["would_create"])
            self.assertEqual(report["planned_create"], report["would_create"])
            self.assertIn(str(repo_root.resolve() / "automation" / "pilot_roadmap" / "delivery_state.json"), report["artifact_groups"]["automation"])
            self.assertIn(str(repo_root.resolve() / "automation" / "pilot_roadmap" / "automation_guide.md"), report["artifact_groups"]["docs"])
            self.assertFalse(report["readback"]["ran"])
            self.assertIn("validate", report["next_commands"][0])
            self.assertIn("worktree_dirty", report["next_commands"][0])
            self.assertFalse((repo_root / "automation" / "pilot_roadmap").exists())

    def test_generated_versions_do_not_claim_host_readback_or_prompt_migration(self):
        from roadmap_delivery.scaffold import ScaffoldOptions, apply_scaffold_plan, build_scaffold_plan
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            report=build_scaffold_plan(ScaffoldOptions(repo_root=root,roadmap_slug="fixture"))
            preview=report["preview"]["automation"]
            self.assertIn("prompt-template version: 4",preview["prompt"])
            self.assertFalse(preview["runtime_contract"]["provenance"]["runner_verified"])
            apply_scaffold_plan(report)
            state=json.loads((root/"automation/fixture/delivery_state.json").read_text())
            self.assertIsNone(state["configured_automation_model"])
            self.assertIsNone(state["configured_automation_reasoning_effort"])
            self.assertIsNone(state["configured_execution_environment"])
            self.assertEqual(state["runtime_contract"]["provenance"]["source"],"local_generated")
            self.assertEqual(state["runtime_contract"]["versions"]["prompt_template"],4)
            self.assertNotIn("migration_history",state)

    def test_wizard_write_mode_creates_immediately_valid_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp) / "repo"
            repo_root.mkdir()
            subprocess.run(["git", "init", "-b", "main"], cwd=repo_root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)

            dry_run = self.run_cli(
                "wizard",
                "--repo-root",
                str(repo_root),
                "--roadmap-slug",
                "pilot-roadmap",
                "--automation-id",
                "pilot-roadmap-delivery",
                "--roadmap-title",
                "Pilot Roadmap",
                "--dry-run",
                "--json",
                env=self.env_for(tmp),
            )
            dry_report = json.loads(dry_run.stdout)
            proc = self.run_cli(
                "wizard",
                "--repo-root",
                str(repo_root),
                "--roadmap-slug",
                "pilot-roadmap",
                "--automation-id",
                "pilot-roadmap-delivery",
                "--roadmap-title",
                "Pilot Roadmap",
                "--write",
                "--json",
                env=self.env_for(tmp),
            )
            report = json.loads(proc.stdout)

            automation_dir = repo_root / "automation" / "pilot_roadmap"
            self.assertEqual(report["status"], "written")
            self.assertEqual(sorted(dry_report["would_create"]), sorted(report["created"]))
            self.assertTrue(report["readback"]["ran"])
            self.assertEqual(report["readback"]["validate"]["errors"], [])
            self.assertEqual(report["readback"]["inspect"]["errors"], [])
            self.assertNotIn("missing_automation_config", report["readback"]["validate"]["warning_codes"])
            self.assertFalse(report["live_automation"]["created"])
            self.assertTrue((repo_root / "roadmaps" / "not_started_pilot_roadmap_roadmap.md").is_file())
            self.assertTrue((automation_dir / "automation_guide.md").is_file())
            self.assertTrue((automation_dir / "approval_policy.json").is_file())
            self.assertTrue((automation_dir / "phase_model_policy.json").is_file())
            self.assertTrue((automation_dir / "reviews" / ".gitkeep").is_file())
            policy = json.loads((automation_dir / "approval_policy.json").read_text(encoding="utf-8"))
            model_policy = json.loads((automation_dir / "phase_model_policy.json").read_text(encoding="utf-8"))
            state = json.loads((automation_dir / "delivery_state.json").read_text(encoding="utf-8"))
            self.assertTrue(policy["pause_automation_on_completion"])
            self.assertTrue(policy["pause_automation_on_stall"])
            self.assertEqual(model_policy["max_stalled_runs"], 2)
            self.assertEqual(state["max_stalled_runs"], 2)
            self.assertEqual(state["runner_binding"], "manual")
            self.assertIsNone(state["desired_runner_status"])
            self.assertIsNone(state["configured_automation_status"])

            validate = self.run_cli(
                "validate",
                "--repo-root",
                str(repo_root),
                "--roadmap-slug",
                "pilot-roadmap",
                "--automation-id",
                "pilot-roadmap-delivery",
                "--strict",
                "--allow-warning",
                "automation_model_unknown",
                "--allow-warning",
                "automation_reasoning_unknown",
                "--allow-warning",
                "missing_automation_config",
                "--allow-warning",
                "current_branch_name_mismatch",
                "--allow-warning",
                "empty_review_dir",
                "--allow-warning",
                "worktree_dirty",
                "--json",
                env=self.env_for(tmp),
            )
            validate_report = json.loads(validate.stdout)

            self.assertEqual(validate_report["status"], "warning")
            self.assertEqual(validate_report["errors"], [])

    def test_host_neutral_scope_contract_and_explicit_non_default_model(self):
        for host in ("generic", "claude"):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "project"
                root.mkdir()
                args = ("wizard", "--repo-root", str(root), "--roadmap-slug", "two-words",
                        "--host-target", host, "--write", "--json")
                missing = self.run_cli(*args, env=self.env_for(tmp), allowed_returncodes=(1,))
                self.assertEqual(json.loads(missing.stdout)["errors"][0]["code"], "missing_host_model")
                self.assertFalse(list(root.iterdir()))
                self.run_cli(*args, "--initial-model", "chosen", env=self.env_for(tmp))
                directory = root / "automation/two_words"
                roadmap = next((root / "roadmaps").glob("*.md")).read_text()
                for section in ("Objective", "Inputs And Prerequisites", "Owned Files", "Implementation Steps",
                                "Acceptance Criteria", "Required Verification", "Non-Goals", "Stop Conditions",
                                "Recovery And Handoff"):
                    self.assertIn("### " + section, roadmap)
                for text in (roadmap, (directory / "automation_guide.md").read_text(),
                             (directory / "delivery_log.md").read_text()):
                    for token in ("<roadmap-file>", "<roadmap-slug>", "Codex automation:", "gpt-5.5"):
                        self.assertNotIn(token, text)

    def test_wizard_delegated_mode_is_explicit_and_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp) / "repo"
            repo_root.mkdir()

            proc = self.run_cli(
                "wizard",
                "--repo-root",
                str(repo_root),
                "--roadmap-slug",
                "delegated-roadmap",
                "--approval-mode",
                "delegated_local",
                "--dry-run",
                "--json",
                env=self.env_for(tmp),
            )
            report = json.loads(proc.stdout)
            operations = report["approval_policy"]["policy"]["operations"]

            self.assertEqual(report["approval_mode"], "delegated_local")
            self.assertTrue(operations["commit_delivered_phase_locally"])
            self.assertTrue(operations["retarget_saved_automation"])
            self.assertTrue(operations["pause_saved_automation"])
            self.assertFalse(operations["push_current_phase_branch"])

    def test_wizard_can_override_safety_pause_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp) / "repo"
            repo_root.mkdir()

            proc = self.run_cli(
                "wizard",
                "--repo-root",
                str(repo_root),
                "--roadmap-slug",
                "pilot-roadmap",
                "--max-stalled-runs",
                "4",
                "--no-pause-on-completion",
                "--no-pause-on-stall",
                "--dry-run",
                "--json",
                env=self.env_for(tmp),
            )
            report = json.loads(proc.stdout)

            self.assertEqual(report["setup_choices"]["max_stalled_runs"], 4)
            self.assertFalse(report["setup_choices"]["pause_automation_on_completion"])
            self.assertFalse(report["setup_choices"]["pause_automation_on_stall"])
            self.assertIn("pause_automation_on_completion_reason", report["approval_policy"]["policy"])
            self.assertIn("pause_automation_on_stall_reason", report["approval_policy"]["policy"])
            self.assertEqual(report["model_policy"]["policy"]["max_stalled_runs"], 4)

    def test_wizard_write_refuses_existing_artifacts_without_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp) / "repo"
            roadmap_dir = repo_root / "roadmaps"
            roadmap_dir.mkdir(parents=True)
            (roadmap_dir / "not_started_pilot_roadmap_roadmap.md").write_text("existing\n", encoding="utf-8")

            proc = self.run_cli(
                "wizard",
                "--repo-root",
                str(repo_root),
                "--roadmap-slug",
                "pilot-roadmap",
                "--write",
                "--json",
                env=self.env_for(tmp),
                allowed_returncodes=(1,),
            )
            report = json.loads(proc.stdout)

            self.assertEqual(report["status"], "error")
            self.assertEqual(report["errors"][0]["code"], "wizard_existing_artifacts")

    def test_wizard_refuses_roadmap_paths_outside_repo_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp) / "repo"
            repo_root.mkdir()
            outside_path = Path(tmp) / "outside-roadmap.md"

            proc = self.run_cli(
                "wizard",
                "--repo-root",
                str(repo_root),
                "--roadmap-slug",
                "pilot-roadmap",
                "--roadmap-path",
                str(outside_path),
                "--write",
                "--json",
                env=self.env_for(tmp),
                allowed_returncodes=(1,),
            )
            report = json.loads(proc.stdout)

            self.assertEqual(report["status"], "error")
            self.assertEqual(report["errors"][0]["code"], "path_outside_repo_root")
            self.assertFalse(outside_path.exists())

    def test_wizard_write_fails_when_generated_artifacts_do_not_validate(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp) / "repo"
            repo_root.mkdir()
            subprocess.run(["git", "init", "-b", "main"], cwd=repo_root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)

            proc = self.run_cli(
                "wizard",
                "--repo-root",
                str(repo_root),
                "--roadmap-slug",
                "pilot-roadmap",
                "--initial-model",
                "",
                "--write",
                "--json",
                env=self.env_for(tmp),
                allowed_returncodes=(1,),
            )
            report = json.loads(proc.stdout)
            self.assertEqual(report["status"], "error")
            self.assertFalse(report["readback"]["ran"])
            self.assertIn("missing_default_model", {item["code"] for item in report["errors"]})
            self.assertFalse((repo_root / "automation").exists())
            self.assertFalse((repo_root / "roadmaps").exists())

    def test_bad_operation_and_future_version_leave_no_partial_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            args = ("wizard", "--repo-root", str(root), "--roadmap-slug", "fixture", "--write", "--json")
            proc = self.run_cli(*args, "--approval-mode", "custom", "--approval-operation", "run_verifiction=allow",
                                env=self.env_for(tmp), allowed_returncodes=(1,))
            self.assertIn("unknown_approval_operation", {e["code"] for e in json.loads(proc.stdout)["errors"]})
            self.assertEqual(list(root.iterdir()), [])
            existing = root / "automation/fixture/delivery_state.json"
            existing.parent.mkdir(parents=True)
            existing.write_text('{"schema_version": 99}')
            proc = self.run_cli(*args, "--force", env=self.env_for(tmp), allowed_returncodes=(1,))
            self.assertEqual(json.loads(proc.stdout)["errors"][0]["code"], "unsafe_existing_artifact")
            self.assertEqual(existing.read_text(), '{"schema_version": 99}')
            self.assertEqual(list(existing.parent.iterdir()), [existing])

    def test_maximum_effort_requires_support_before_either_writer_runs(self):
        for command in ("wizard", "scaffold"):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "repo"
                root.mkdir()
                env = self.env_for(tmp)
                meta = Path(tmp) / "capabilities.json"
                args = [command, "--repo-root", str(root), "--roadmap-slug", "pilot", "--json",
                        "--initial-model", "fixture", "--reasoning-effort", "max", "--capabilities-file", str(meta)]
                if command == "wizard":
                    args.append("--write")
                for effort in ("high", "max"):
                    meta.write_text(json.dumps({"trusted": True, "source": "offline test",
                                               "models": {"fixture": {"reasoning_efforts": [effort]}}}))
                    result = self.run_cli(*args, env=env, allowed_returncodes=(int(effort != "max"),))
                    report = json.loads(result.stdout)
                    if effort == "high":
                        self.assertEqual(report["errors"][0]["code"], "configured_target_host_unsupported")
                        self.assertEqual(list(root.iterdir()), [])
                if command == "wizard":
                    self.assertEqual(report["readback"]["validate"]["errors"], [])
                validation = self.run_cli("validate", "--repo-root", str(root), "--roadmap-slug", "pilot",
                                          "--capabilities-file", str(meta), "--json", env=env)
                self.assertEqual(json.loads(validation.stdout)["errors"], [])
                self.assertEqual(json.loads((root / "automation/pilot/delivery_state.json").read_text())
                                 ["required_reasoning_effort"], "max")


if __name__ == "__main__":
    unittest.main()

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.fixtures.public_readiness.offline import offline_env


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "skill" / "roadmap-delivery-skill" / "scripts" / "plan_phase_prerequisites.py"
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build_adapters.py"


class PhasePreflightTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        proc = subprocess.run(
            [
                sys.executable,
                str(BUILD_SCRIPT),
                "--repo-root",
                str(REPO_ROOT),
                "--adapter",
                "codex",
                "--check",
                "--json",
            ],
            cwd=REPO_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_structured_operations_ignore_prohibitions_and_prose(self):
        from roadmap_delivery.approval import execution_policy_report
        from roadmap_delivery.reports import preflight_analyze_phase

        def analyze(body):
            return preflight_analyze_phase({"body": body, "key": "2"}, approval_policy=execution_policy_report(),
                                           phase_model_policy={}, automation_data={}, automation_toml=None,
                                           state={}, network_disabled=True)

        body = ("### Objective\nDocument git push behavior.\n### Examples\n\x60\x60\x60bash\ngit push\n\x60\x60\x60\n"
                "### Non-Goals\nDo not execute git push. Do not edit files outside phase scope.\n"
                "### Required Operations\nNever push current branch.\n> git push\n")
        result = analyze(body)
        self.assertEqual(result["approvals"], [])
        self.assertFalse(result["network_required"])
        self.assertEqual(result["readiness"], "ready")
        requested = analyze(body + "- push_current_phase_branch\n")
        self.assertEqual([x["operation"] for x in requested["approvals"]], ["push_current_phase_branch"])
        self.assertEqual(analyze("Run git push.")["readiness"], "blocked")

    def test_t10_active_sections_and_qualified_operations(self):
        from roadmap_delivery.approval import default_approval_policy, execution_policy_report
        from roadmap_delivery.reports import preflight_analyze_phase

        def analyze(body, mode="conservative"):
            policy = execution_policy_report(default_approval_policy(mode))
            return preflight_analyze_phase({"body": body, "key": "1"}, approval_policy=policy,
                                           phase_model_policy={}, automation_data={}, automation_toml=None,
                                           state={"runner_binding": "manual"}, network_disabled=False)

        for heading in ("Inputs And Prerequisites", "Implementation Steps", "Required Verification",
                        "Required Operations", "Operations", "Required Approvals", "Custom Rollout"):
            for command, operation in (("git reset --hard", "destructive_git"),
                                       ("git push --force", "force_push"),
                                       ("git push origin -f", "force_push"),
                                       ("git push --force-with-lease", "force_push"),
                                       ("git push origin +main", "force_push"),
                                       ("promote to main", "promote_to_main"),
                                       ("gh release create", "publish_release_or_package"),
                                       ("python -m twine upload", "publish_release_or_package"),
                                       ("npm publish", "publish_release_or_package")):
                with self.subTest(heading=heading, command=command):
                    report = analyze(f"### {heading}\n1. Run `{command}`.", "delegated_delivery")
                    self.assertEqual(report["readiness"], "blocked")
                    self.assertIn(("forbidden_operation", operation),
                                  {(i["code"], i.get("operation")) for i in report["issues"]})
                    self.assertNotIn("push_current_phase_branch", {x["operation"] for x in report["approvals"]})
        for phrase in ("Push current branch without force", "Push current branch and avoid force",
                       "Avoid force, push current branch", "Do not commit; then git push"):
            result = analyze("### Required Operations\n- " + phrase)
            self.assertIn("approval_required", {x["code"] for x in result["issues"]})
        for heading in ("Examples", "Non-Goals", "Out of Scope", "Prohibitions", "Stop Conditions"):
            result = analyze(f"### {heading}\n#### Nested\n```bash\ngit push --force\n```")
            self.assertFalse(result["approvals"] or result["issues"])
        self.assertFalse(analyze("### Implementation Steps\nAvoid git push. Never publish release.")["approvals"])

        combined = analyze("### Implementation Steps\n1. Run git reset --hard and git push --force then promote to main.\n"
                           "### Required Operations\n- Push current branch without force")
        findings = {(i["code"], i.get("operation")) for i in combined["issues"]}
        self.assertIn(("approval_required", "push_current_phase_branch"), findings)
        for forbidden in ("destructive_git", "force_push", "promote_to_main"):
            self.assertIn(("forbidden_operation", forbidden), findings)
        for phrase, expected in (("Push current branch without force and promote to main", "promote_to_main"),
                                 ("Avoid downtime by running gh release create", "publish_release_or_package")):
            result = analyze("### Implementation Steps\n" + phrase)
            self.assertIn(expected, {x.get("operation") for x in result["issues"]})
        env = analyze("### Inputs And Prerequisites\n- API_TOKEN")
        self.assertNotIn("api_token", {x["operation"] for x in env["approvals"]})

    def test_preflight_surfaces_future_openai_network_and_retarget_blockers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            (root / "roadmaps").mkdir()
            automation_dir = root / "automation" / "preflight"
            automation_dir.mkdir(parents=True)
            roadmap = root / "roadmaps" / "preflight_roadmap.md"
            roadmap.write_text(
                "\n".join(
                    [
                        "# Preflight Roadmap",
                        "",
                        "Status: In Progress",
                        "Current Phase: Phase 1 - Prep",
                        "",
                        "## Phase 1 - Prep",
                        "",
                        "Offline setup only.",
                        "",
                        "## Phase 4 - Full Extraction Runner",
                        "",
                        "Run the full extraction runner against the OpenAI API.",
                        "",
                        "Required verification:",
                        "- `python3 scripts/full_extract.py`",
                        "",
                        "Acceptance Criteria:",
                        "- Requires OPENAI_API_KEY.",
                        "- Network access must be available.",
                    ]
                ),
                encoding="utf-8",
            )
            (automation_dir / "delivery_state.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "roadmap": "roadmaps/preflight_roadmap.md",
                        "roadmap_slug": "preflight",
                        "current_phase": "Phase 1 - Prep",
                        "status": "not_started",
                        "configured_automation_model": "gpt-5.5",
                        "configured_automation_reasoning_effort": "high",
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            (automation_dir / "phase_model_policy.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "max_stalled_runs": 2,
                        "notification": {"mode": "alert_file", "fallback": "alert_file"},
                        "defaults": {"model": "gpt-5.5", "reasoning_effort": "high"},
                        "phases": {
                            "4": {"model": "gpt-5.5", "reasoning_effort": "xhigh"},
                            "finalization": {"model": "gpt-5.5", "reasoning_effort": "xhigh"},
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            automation_config = Path(tmp) / "automation.toml"
            automation_config.write_text(
                "\n".join(
                    [
                        'model = "gpt-5.5"',
                        'reasoning_effort = "high"',
                        'status = "ACTIVE"',
                        "",
                    ]
                ),
                encoding="utf-8",
            )

            env = offline_env(root.parent)
            env.pop("OPENAI_API_KEY", None)
            env["CODEX_SANDBOX_NETWORK_DISABLED"] = "1"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--repo-root",
                    str(root),
                    "--roadmap-slug",
                    "preflight",
                    "--automation-config",
                    str(automation_config),
                    "--json",
                ],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                check=False,
            )

        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        report = json.loads(proc.stdout)
        self.assertEqual(report["status"], "needs_operator_setup")
        phase4 = next(phase for phase in report["phases"] if phase["phase_number"] == 4)
        codes = {issue["code"] for issue in phase4["issues"]}

        self.assertIn("missing_environment_variable", codes)
        self.assertIn("network_disabled", codes)
        self.assertIn("runner_retarget_needed", codes)
        self.assertTrue(any(issue.get("name") == "OPENAI_API_KEY" for issue in phase4["issues"]))
        self.assertTrue(any(issue.get("operation") == "retarget_saved_automation" for issue in phase4["issues"]))
        self.assertFalse(report["approval_policy"]["present"])
        self.assertTrue(
            any("OPENAI_API_KEY" in action["action"] for action in report["operator_actions"]),
            report["operator_actions"],
        )
        self.assertTrue(
            any(action.get("operation") == "retarget_saved_automation" for action in report["operator_actions"]),
            report["operator_actions"],
        )

    def test_preflight_handles_negated_network_and_present_credentials_without_secret_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            (root / "roadmaps").mkdir()
            automation_dir = root / "automation" / "credential_fixture"
            automation_dir.mkdir(parents=True)
            roadmap = root / "roadmaps" / "credential_fixture_roadmap.md"
            roadmap.write_text(
                "\n".join(
                    [
                        "# Credential Fixture Roadmap",
                        "",
                        "Status: In Progress",
                        "Current Phase: Phase 1 - Offline Prep",
                        "",
                        "## Phase 1 - Offline Prep",
                        "",
                        "No network needed.",
                        "",
                        "## Phase 2 - Token Verification",
                        "",
                        "Requires DEMO_SERVICE_TOKEN.",
                        "No network needed.",
                        "",
                        "## Finalization",
                        "",
                        "Confirm completion evidence.",
                    ]
                ),
                encoding="utf-8",
            )
            (automation_dir / "delivery_state.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "roadmap": "roadmaps/credential_fixture_roadmap.md",
                        "roadmap_slug": "credential-fixture",
                        "current_phase": "Phase 1 - Offline Prep",
                        "status": "not_started",
                        "configured_automation_model": "gpt-5.5",
                        "configured_automation_reasoning_effort": "xhigh",
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            (automation_dir / "approval_policy.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "never_auto": [],
                        "approval_mode": "conservative",
                        "operations": {
                            "edit_phase_owned_files": True,
                            "write_state_log_review_artifacts": True,
                            "create_or_switch_phase_branch": True,
                            "run_verification": True,
                            "commit_delivered_phase_locally": False,
                            "retarget_saved_automation": False,
                            "pause_saved_automation": False,
                            "push_current_phase_branch": False,
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            (automation_dir / "phase_model_policy.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "max_stalled_runs": 2,
                        "notification": {"mode": "alert_file", "fallback": "alert_file"},
                        "defaults": {"model": "gpt-5.5", "reasoning_effort": "xhigh"},
                        "phases": {
                            "finalization": {"model": "gpt-5.5", "reasoning_effort": "xhigh"},
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            output_json = root / "automation" / "credential_fixture" / "phase_prerequisites.json"
            output_md = root / "automation" / "credential_fixture" / "phase_preflight.md"
            env = offline_env(root.parent)
            env["DEMO_SERVICE_TOKEN"] = "leak-me-if-you-can-98765"
            env["CODEX_SANDBOX_NETWORK_DISABLED"] = "1"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--repo-root",
                    str(root),
                    "--roadmap-slug",
                    "credential-fixture",
                    "--output-json",
                    str(output_json),
                    "--output-markdown",
                    str(output_md),
                    "--json",
                ],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                check=False,
            )

            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            report = json.loads(proc.stdout)
            combined_output = proc.stdout + output_json.read_text(encoding="utf-8") + output_md.read_text(encoding="utf-8")

        self.assertNotIn("leak-me-if-you-can-98765", combined_output)
        phase1 = next(phase for phase in report["phases"] if phase["phase_number"] == 1)
        phase2 = next(phase for phase in report["phases"] if phase["phase_number"] == 2)
        finalization = next(phase for phase in report["phases"] if phase["key"] == "finalization")

        self.assertFalse(phase1["network_required"])
        self.assertNotIn("network_disabled", {issue["code"] for issue in phase1["issues"]})
        # Cached state fields are not runner readback. The credential finding
        # remains visible alongside the missing model/reasoning evidence.
        self.assertEqual(phase2["readiness"], "blocked")
        self.assertIn("runner_readback_missing", {issue["code"] for issue in phase2["issues"]})
        self.assertFalse(phase2["network_required"])
        self.assertIn("credential_approval_required", {issue["code"] for issue in phase2["issues"]})
        self.assertNotIn(
            ("forbidden_operation", "use_credentials"),
            {(issue["code"], issue.get("operation")) for issue in phase2["issues"]},
        )
        issue_keys = [
            (issue["code"], issue.get("operation"), issue.get("name"), issue.get("tool"))
            for issue in phase2["issues"]
        ]
        self.assertEqual(len(issue_keys), len(set(issue_keys)))
        self.assertTrue(
            any(approval["operation"] == "use_credentials" and approval["decision"] == "ask" for approval in phase2["approvals"]),
            phase2["approvals"],
        )
        pause_approvals = [
            approval for approval in finalization["approvals"] if approval["operation"] == "pause_saved_automation"
        ]
        self.assertEqual(len(pause_approvals), 1)
        self.assertEqual(pause_approvals[0]["decision"], "allowed")
        self.assertEqual(pause_approvals[0]["source"], "default_pause_automation_on_completion")
        self.assertNotIn(
            ("approval_required", "pause_saved_automation"),
            {(issue["code"], issue.get("operation")) for issue in finalization["issues"]},
        )
        self.assertTrue(report["caveats"])

    def test_preflight_flags_network_commands_beyond_curl_and_push(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            (root / "roadmaps").mkdir()
            automation_dir = root / "automation" / "network_fixture"
            automation_dir.mkdir(parents=True)
            (root / "roadmaps" / "network_fixture_roadmap.md").write_text(
                "\n".join(
                    [
                        "# Network Fixture Roadmap",
                        "",
                        "## Phase 1 - Fetch Dependency",
                        "",
                        "Required verification:",
                        "- `git clone https://example.com/demo.git /tmp/demo`",
                    ]
                ),
                encoding="utf-8",
            )
            (automation_dir / "delivery_state.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "roadmap": "roadmaps/network_fixture_roadmap.md",
                        "roadmap_slug": "network-fixture",
                        "current_phase": "Phase 1 - Fetch Dependency",
                        "status": "not_started",
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            env = offline_env(root.parent)
            env["CODEX_SANDBOX_NETWORK_DISABLED"] = "1"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--repo-root",
                    str(root),
                    "--roadmap-slug",
                    "network-fixture",
                    "--json",
                ],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                check=False,
            )

        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        report = json.loads(proc.stdout)
        phase1 = report["phases"][0]

        self.assertTrue(phase1["network_required"])
        self.assertIn("network_disabled", {issue["code"] for issue in phase1["issues"]})


if __name__ == "__main__":
    unittest.main()

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    from tests.test_helper_scripts import DeliveryFixture, REPO_ROOT, VALIDATE_SCRIPT
except ModuleNotFoundError:  # pragma: no cover - unittest discover import style
    from test_helper_scripts import DeliveryFixture, REPO_ROOT, VALIDATE_SCRIPT


class SchemaValidationTests(unittest.TestCase):
    maxDiff = None

    def run_validate(self, fixture, *extra_args, allowed_returncodes=(0, 1)):
        proc = subprocess.run(
            [
                sys.executable,
                str(VALIDATE_SCRIPT),
                "--repo-root",
                str(fixture.repo_root),
                "--roadmap-slug",
                fixture.slug,
                "--automation-id",
                fixture.automation_id,
                "--json",
                *extra_args,
            ],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=fixture.env(),
            check=False,
        )
        self.assertIn(proc.returncode, allowed_returncodes, proc.stderr or proc.stdout)
        return json.loads(proc.stdout)

    def warning_codes(self, report):
        return {item["code"] for item in report.get("warnings", [])}

    def error_codes(self, report):
        return {item["code"] for item in report.get("errors", [])}

    def test_unified_verdict_parser_canonical_and_conflicting(self):
        from roadmap_delivery.automation import _terminal_evidence
        from roadmap_delivery.state import review_verdict
        with tempfile.TemporaryDirectory() as tmp:
            fixture = DeliveryFixture(tmp, write_model_policy=True)
            state = json.loads((fixture.state_dir / "delivery_state.json").read_text())
            path = fixture.repo_root / state["last_review"]["file"]
            header = path.read_text().split("## Verdict")[0]
            ignored = "> Verdict: delivered\n~~~~md\n## Verdict\nblocked\n~~~~\n\x60\x60\x60\x60\nVerdict: blocked\n\x60\x60\x60\n\x60\x60\x60\x60\n"
            for body, expected in (("Verdict: Delivered\n## Verdict\n\ndelivered", "delivered"),
                                   ("## Verdict\n\nVerdict: delivered", "delivered"),
                                   ("## Verdict\n\nVerdict: delivered\nVerdict: blocked", None),
                                   ("## Verdict\nblocked\nVerdict: delivered", None),
                                   ("Verdict: delivered\nVerdict: unrecognized", None), ("", None)):
                with self.subTest(body=body):
                    path.write_text(header + ignored + body + "\n")
                    self.assertEqual(review_verdict(path.read_text()), expected)
                    self.assertEqual(_terminal_evidence(fixture.repo_root, state)["delivered_review"], bool(expected))
                    self.assertEqual("invalid_review_verdict" in self.error_codes(self.run_validate(fixture)),
                                     expected is None)

    def test_phase_delivery_requires_files_and_does_not_finalize_roadmap(self):
        from tests.fixtures.public_readiness.offline import cli, demo_consumer, DEMO_ARGS
        with tempfile.TemporaryDirectory() as tmp:
            root, env = demo_consumer(Path(tmp))
            state_path = root / "automation/demo_roadmap/delivery_state.json"
            state = json.loads(state_path.read_text())
            phase = state["current_phase"]
            previous = state["last_review"]["phase"]
            path = root / state["last_review"]["file"]
            current = path.with_name("current.md")
            current.write_text(path.read_text().replace(previous, phase))
            link = str(current.relative_to(root))
            state.update(status="delivered", review_iterations=1, last_review={"verdict": "delivered", "file": link, "phase": phase})
            state["last_verification"]["phase"] = phase
            pointers = state_path.with_name("review_fix_state.json")
            pointers.write_text(json.dumps(dict(json.loads(pointers.read_text()), review_iterations=1, status="delivered",
                                                last_review_file=link)))
            evidence = Path(tmp) / "gate.json"
            evidence.write_text(json.dumps(dict(prerequisites_passed=True, acceptance_passed=True, review_fresh=True,
                                                verification_passed=True, review_verdict="delivered", review_phase=phase,
                                                review_file=link, next_numbered_phase="Phase 2 - Next")))

            def plan():
                state_path.write_text(json.dumps(state))
                result = cli(root, env, "plan-control", *DEMO_ARGS, "--event", "advance_phase",
                             "--evidence-file", str(evidence), "--json")
                return json.loads(result.stdout)

            self.assertEqual(plan()["action"], "plan_next_and_stop")
            state["last_verification"]["checks"] = []
            rejected = plan()
            self.assertEqual(rejected["reason_code"], "verification_evidence_missing")
            self.assertEqual(rejected["proposed_state_changes"], {})
            current.unlink()
            self.assertEqual(plan()["reason_code"], "review_artifact_missing")

    def test_legacy_review_prompt_is_not_a_phase_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = DeliveryFixture(tmp, write_model_policy=True)
            prompt = fixture.state_dir / "reviews/independent-request.md"
            prompt.write_text("Review the roadmap independently.\n")
            path = fixture.state_dir / "delivery_state.json"
            state = json.loads(path.read_text())
            state["deep_review_prompt"] = str(prompt.relative_to(fixture.repo_root))
            path.write_text(json.dumps(state))
            self.assertNotIn("invalid_review_verdict", self.error_codes(self.run_validate(fixture)))

    def test_schema_limits_and_invalid_policy_are_public_errors(self):
        from roadmap_delivery.approval import default_approval_policy
        from roadmap_delivery.validation import validate_json_schema
        for value, key in ((3.5, "maximum"), ("abc", "maxLength"), ([1, 2, 3], "maxItems")):
            self.assertTrue(validate_json_schema(value, {key: 2}))
            self.assertFalse(validate_json_schema(value, {key: 4}))
        with tempfile.TemporaryDirectory() as tmp:
            fixture = DeliveryFixture(tmp, write_model_policy=True)
            path = fixture.state_dir / "approval_policy.json"
            policy = default_approval_policy()
            policy["pause_automation_on_stal"] = False
            path.write_text(json.dumps(policy))
            report = self.run_validate(fixture)
            self.assertIn("approval_policy_schema_error", self.error_codes(report))
            self.assertFalse(report["approval_policy"]["execution_valid"])
            self.assertEqual(json.loads(path.read_text()), policy)

    def test_invalid_check_and_output_cannot_support_delivery(self):
        from roadmap_delivery.state import verification_passed
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "checks.txt").write_text("ok")
            check = {"command": "run tests", "status": "passed", "exit_code": 0,
                     "log_path": "checks.txt", "log_sha256": hashlib.sha256(b"ok").hexdigest()}
            good = {"status": "passed", "checks": [check]}
            for field in ("exit_code", "log_path", "log_sha256"):
                partial = {k: v for k, v in check.items() if k != field}
                self.assertFalse(verification_passed(root, dict(good, checks=[partial])))
            self.assertTrue(verification_passed(root, good))
            self.assertFalse(verification_passed(root, good, final=True))
            (root / "receipt").write_text("passed")
            good["output_file"] = "receipt"
            self.assertTrue(verification_passed(root, good, final=True))
            for checks in ([], [None], [{"status": "passed"}], [{**good["checks"][0], "exit_code": 1}]):
                self.assertFalse(verification_passed(root, dict(good, checks=checks), final=True))
            self.assertFalse(verification_passed(root, dict(good, output_file=str(Path(__file__).resolve())), final=True))
            (root / "checks.txt").write_text("changed")
            self.assertFalse(verification_passed(root, good, final=True))

    def test_legacy_final_logs_must_be_complete_unambiguous_and_verified(self):
        from roadmap_delivery.state import verification_passed
        from roadmap_delivery.validation import validate_review_records
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").write_text("result")
            (root / "log").write_text("ok")
            check = dict(command="run tests", exit_code=0, status="passed",
                         log="log", sha256=hashlib.sha256(b"ok").hexdigest())

            def passed(item, final=True):
                record = dict(status="passed", output_file="output", checks=[item])
                return verification_passed(root, record, final=final)

            self.assertTrue(passed(check))
            self.assertFalse(passed(check, final=False))
            review = dict(verdict="delivered", phase="Phase 5 - Review", run_id="run", candidate_digest="a" * 64)
            manifest = dict(status="passed", output_file="output", checks=[check], phase="finalization",
                            run_id="run", inventory_sha256=review["candidate_digest"])
            for change in ({}, {"run_id": "other"}, {"inventory_sha256": "b" * 64}, {"phase": "Phase 0"}):
                state = dict(current_phase="finalization", last_delivered_phase=review["phase"],
                             last_review=review, last_verification={**manifest, **change})
                errors = []
                validate_review_records(root, root / "state.json", state, True, errors, [], relocated=False)
                self.assertEqual([e["code"] for e in errors], ["verification_evidence_missing"] if change else [])
            for key in ("exit_code", "log", "sha256"):
                self.assertFalse(passed({k: v for k, v in check.items() if k != key}))
            self.assertFalse(passed(dict(check, exit_code=False)))
            self.assertFalse(passed(dict(check, log_sha256=check["sha256"])))
            self.assertFalse(passed(dict(check, log_path="log", log_sha256="0" * 64)))
            (root / "log").write_text("changed")
            self.assertFalse(passed(check))

    def test_schema_files_are_present_and_valid_json(self):
        schema_dir = REPO_ROOT / "schemas"

        for filename in (
            "delivery_state.schema.json",
            "phase_model_policy.schema.json",
            "review_artifact.schema.json",
            "automation_run_log.schema.json",
        ):
            with self.subTest(filename=filename):
                path = schema_dir / filename
                self.assertTrue(path.exists(), path)
                schema = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")

    def test_valid_versioned_artifacts_pass_schema_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = DeliveryFixture(tmp, write_model_policy=True)

            validate = self.run_validate(fixture)

            self.assertEqual(validate["errors"], [])
            self.assertNotIn("legacy_delivery_state_schema_version", self.warning_codes(validate))
            self.assertEqual(validate["schema_validation"]["delivery_state"]["schema_version"], 1)

    def test_legacy_state_without_schema_version_passes_with_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = DeliveryFixture(tmp, write_model_policy=True, state_schema_version=None)

            validate = self.run_validate(fixture)

            self.assertEqual(validate["errors"], [])
            self.assertIn("legacy_delivery_state_schema_version", self.warning_codes(validate))
            self.assertEqual(validate["schema_validation"]["delivery_state"]["mode"], "compatibility")

    def test_invalid_state_schema_version_is_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = DeliveryFixture(tmp, write_model_policy=True, state_schema_version=2)

            validate = self.run_validate(fixture)

            self.assertIn("invalid_delivery_state_schema_version", self.error_codes(validate))

    def test_state_schema_type_violation_is_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = DeliveryFixture(tmp, write_model_policy=True)
            state_path = fixture.state_dir / "delivery_state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state["review_iterations"] = "one"
            state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")

            validate = self.run_validate(fixture)

            self.assertIn("delivery_state_schema_error", self.error_codes(validate))

    def test_run_log_entries_are_schema_validated_line_by_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = DeliveryFixture(tmp, write_model_policy=True, run_log_text='{"timestamp": "2026-05-21T00:00:00Z"}\n')

            validate = self.run_validate(fixture)

            self.assertIn("automation_run_log_schema_error", self.error_codes(validate))

    def test_run_log_schema_checks_run_quality_and_adaptive_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = DeliveryFixture(
                tmp,
                write_model_policy=True,
                run_log_text=json.dumps(
                    {
                        "timestamp": "2026-05-21T00:00:00Z",
                        "current_phase": "Phase 1 - Fixture",
                        "status": "not_started",
                        "progress_signature": "sha256:fixture",
                        "run_count": 1,
                        "stalled_run_count": 0,
                        "max_stalled_runs": 3,
                        "threshold_reached": False,
                        "phase_6_alert_required": False,
                        "run_quality": "mystery",
                        "adaptive_action": {"action": "none"},
                    }
                )
                + "\n",
            )

            validate = self.run_validate(fixture)

            self.assertIn("automation_run_log_schema_error", self.error_codes(validate))

    def test_review_artifact_schema_checks_required_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = DeliveryFixture(tmp, write_model_policy=True)
            review_path = fixture.state_dir / "reviews" / f"{fixture.slug}-phase-1-review-iteration-1.md"
            review_path.write_text(
                "\n".join(
                    [
                        "# Broken Review",
                        "",
                        "## Findings",
                        "",
                        "- Missing metadata.",
                        "",
                        "## Verdict",
                        "",
                        "delivered",
                        "",
                    ]
                ),
                encoding="utf-8",
            )

            validate = self.run_validate(fixture)

            self.assertIn("review_artifact_schema_error", self.error_codes(validate))


if __name__ == "__main__":
    unittest.main()

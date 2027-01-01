import json
import re
import shlex
import shutil
import subprocess
import tempfile
import textwrap
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from roadmap_delivery.reports import write_github_action_outputs
from tests.fixtures.public_readiness.offline import DEMO_ARGS, cli, demo_consumer


REPO_ROOT = Path(__file__).resolve().parents[1]
ACTION_DIR = REPO_ROOT / ".github" / "actions" / "roadmap-delivery-validate"
ACTION_YML = ACTION_DIR / "action.yml"
ACTION_README = ACTION_DIR / "README.md"
GITHUB_ACTION_DOC = REPO_ROOT / "docs" / "github-action.md"
REPORTS_PY = REPO_ROOT / "src" / "roadmap_delivery" / "reports.py"


EXPECTED_INPUTS = {
    "repo-root",
    "roadmap-slug",
    "automation-id",
    "roadmap-path",
    "automation-dir",
    "strict",
    "allow-warning",
    "privacy-scan",
    "adapter-check",
    "release-check",
    "review-evidence",
    "report-format",
    "report-file",
    "live-host-smoke",
    "live-hosts",
}

EXPECTED_OUTPUTS = {
    "validation-status",
    "warnings-count",
    "errors-count",
    "review-evidence-status",
    "adapter-status",
    "privacy-status",
    "release-status",
    "live-host-status",
    "skipped-live-hosts",
    "report-file",
}


def read_action() -> str:
    return ACTION_YML.read_text(encoding="utf-8")


def run_action_cli(base: Path, *args: str, allowed_returncodes=(0,)) -> subprocess.CompletedProcess[str]:
    repo, env = demo_consumer(base)
    proc = cli(repo, env, "github-action", *args)
    if proc.returncode not in allowed_returncodes:
        raise AssertionError(proc.stderr or proc.stdout)
    return proc


def section_keys(text: str, section: str) -> set[str]:
    match = re.search(rf"^{section}:\n(?P<body>.*?)(?=^\S|\Z)", text, flags=re.MULTILINE | re.DOTALL)
    if not match:
        return set()
    return set(re.findall(r"^  ([a-z0-9-]+):\n", match.group("body"), flags=re.MULTILINE))


def framed_outputs(text):
    """Parse the complete output stream, including blank lines in values."""
    values = {}
    while text:
        header, _, text = text.partition("\n")
        key, delimiter = header.split("<<")
        if key in values or not re.fullmatch("EOF_[a-f0-9]+", delimiter):
            raise AssertionError("duplicate key or invalid output delimiter")
        values[key], end, text = text.partition(f"\n{delimiter}\n")
        if not end:
            raise AssertionError("unterminated output")
    return values


class ExternalConsumerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root, self.env = demo_consumer(self.base)
        self.env.pop("PYTHONPATH")
        self.state_path = self.root / "automation/demo_roadmap/delivery_state.json"
        self.state = json.loads(self.state_path.read_text())
        self.review = self.root / self.state["last_review"]["file"]
        self.assertFalse((self.root / "scripts").exists())
        self.assertFalse((self.root / "adapters").exists())
        self.assertFalse((self.root / "roadmap_delivery").exists())

    def run_composite(self, expected_exit=0, **overrides):
        # Exercise the actual shell and its declared defaults outside the Action checkout.
        metadata, body = read_action().split("      run: |\n")
        defaults = dict(re.findall(r'^  ([\w-]+):\n    description: .*\n    required: false\n    default: "(.*)"$', metadata, re.M))
        self.assertEqual(set(defaults), EXPECTED_INPUTS)
        inputs = {**defaults, "roadmap-slug": DEMO_ARGS[1], "automation-id": DEMO_ARGS[3],
                  "report-format": "json", **overrides}
        output = self.base / "outputs"
        output.write_text("")
        env = dict(self.env, GITHUB_ACTION_PATH=str(ACTION_DIR), GITHUB_OUTPUT=str(output))
        for key, name in re.findall(r"(INPUT_\w+): \$\{\{ inputs\.([\w-]+) \}\}", metadata):
            env[key] = inputs[name]

        def inventory():
            return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*")
                    if p.is_file() and ".git" not in p.parts}

        before = inventory()
        result = subprocess.run(["bash", "-c", textwrap.dedent(body)], cwd=self.root, env=env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, expected_exit, result.stderr or result.stdout)
        self.assertEqual(before, inventory())
        outputs = framed_outputs(output.read_text())
        self.assertEqual(set(outputs), EXPECTED_OUTPUTS)
        file = Path(outputs["report-file"])
        self.assertFalse(file.is_relative_to(self.root))
        report = json.loads(file.read_text())
        self.assertEqual(report["outputs"], outputs)
        return report

    def test_external_consumer_missing_review_fails(self):
        backup = self.review.rename(self.base / "saved.md")
        missing = self.run_composite(1)
        self.assertEqual(missing["outputs"]["review-evidence-status"], "missing")
        self.assertEqual([e["code"] for e in missing["commands"][0]["stdout"]["errors"]],
                         ["review_artifact_missing"])
        initial = dict(self.state, last_review=None, last_delivered_phase=None)
        self.state_path.write_text(json.dumps(initial))
        self.assertEqual(self.run_composite()["outputs"]["review-evidence-status"], "not_due")
        self.state_path.write_text(json.dumps(self.state))
        backup.rename(self.review)
        good = self.run_composite()
        self.assertEqual(good["outputs"]["review-evidence-status"], "present")
        self.assertEqual([c["name"] for c in good["commands"]], ["validate"])

    def test_unrelated_review_and_link_do_not_satisfy_required_reference(self):
        unrelated = self.review.rename(self.review.with_name("other.md"))
        self.assertEqual(self.run_composite(1)["outputs"]["review-evidence-status"], "missing")
        self.review.symlink_to(unrelated)
        self.assertEqual(self.run_composite(1)["outputs"]["review-evidence-status"], "missing")
        self.review.unlink()
        self.review.write_text(unrelated.read_text().replace("Verdict: delivered", "Verdict: blocked"))
        self.assertEqual(self.run_composite(1)["outputs"]["review-evidence-status"], "missing")

    def test_review_due_without_pointer_even_if_reporting_disabled(self):
        for status in ("reviewing", "delivered", "completed", "completed_pending_pause"):
            with self.subTest(status=status):
                self.state_path.write_text(json.dumps(dict(self.state, last_review=None,
                                                           last_delivered_phase=None, status=status)))
                report = self.run_composite(1, **{"review-evidence": "false"})
                self.assertEqual(report["outputs"]["review-evidence-status"], "not-requested")
                self.assertIn("review_artifact_missing", [e["code"] for e in report["commands"][0]["stdout"]["errors"]])

    def test_pending_current_review_cannot_reuse_previous_phase(self):
        self.state_path.write_text(json.dumps(dict(self.state, status="reviewing")))
        self.assertEqual(self.run_composite(1)["outputs"]["review-evidence-status"], "missing")

    def test_untracked_empty_directory_is_optional_only_before_review(self):
        self.review.parent.rename(self.base / "withheld")
        required = self.run_composite(1)
        self.assertEqual(required["outputs"]["review-evidence-status"], "missing")
        self.assertIn("missing_review_dir", [e["code"] for e in required["commands"][0]["stdout"]["errors"]])
        self.state_path.write_text(json.dumps(dict(self.state, last_review=None, last_delivered_phase=None)))
        self.assertEqual(self.run_composite()["outputs"]["review-evidence-status"], "not_due")

    def test_default_paths_avoid_consumer_even_with_local_temp_settings(self):
        self.env.update(RUNNER_TEMP=str(self.root), TMPDIR=str(self.root), TEMP=str(self.base))
        report = self.run_composite()
        self.assertTrue(Path(report["outputs"]["report-file"]).is_relative_to(self.base))

    def test_path_only_target_and_empty_state(self):
        args = {"roadmap-path": self.state["roadmap"], "automation-id": "", "roadmap-slug": ""}
        self.assertEqual(self.run_composite(**args)["outputs"]["review-evidence-status"], "present")
        self.state_path.write_text("{}")
        invalid = self.run_composite(1, **args)
        self.assertEqual(invalid["outputs"]["review-evidence-status"], "blocked")
        self.assertIn("invalid_state_shape", [e["code"] for e in invalid["commands"][0]["stdout"]["errors"]])

    def test_consumer_cannot_shadow_runtime_or_enable_scripts(self):
        sentinel = self.base / "called"
        for file in ("roadmap_delivery/__init__.py", "sitecustomize.py", "scripts/build_adapters.py",
                     "scripts/check_release_privacy.py", "scripts/build_release.py"):
            path = self.root / file
            path.parent.mkdir(exist_ok=True)
            path.write_text(f"open({str(sentinel)!r}, 'w').close()\nraise SystemExit(3)\n")
        (self.root / "adapters").mkdir()
        (self.root / "pyproject.toml").touch()
        self.env["PYTHONPATH"] = str(self.root)
        self.assertEqual(self.run_composite()["outputs"]["adapter-status"], "not-requested")
        forced = self.run_composite(1, **{"adapter-check": "true", "privacy-scan": "true", "release-check": "true"})
        self.assertEqual([e["code"] for e in forced["errors"]], ["framework_check_unavailable"] * 3)
        self.assertFalse(sentinel.exists())

    def test_explicit_consumer_paths_select_real_inputs(self):
        target = self.root / "custom delivery"
        shutil.move(self.state_path.parent, target)
        self.state["last_review"]["file"] = str(Path(target.name) / "reviews" / self.review.name)
        for check in self.state["last_verification"]["checks"]:
            check["log_path"] = str(Path(target.name) / Path(check["log_path"]).name)
        (target / self.state_path.name).write_text(json.dumps(self.state))
        plan = (self.root / self.state["roadmap"]).rename(self.root / "in_progress_custom.md")
        args = {"automation-dir": target.name, "roadmap-path": plan.name, "roadmap-slug": ""}
        report = self.run_composite(**args)["commands"][0]["stdout"]
        self.assertEqual(Path(report["state_file"]), target / self.state_path.name)
        self.assertEqual(Path(report["roadmap_path"]), plan)
        for key in ("automation-dir", "roadmap-path"):
            with self.subTest(key=key):
                self.run_composite(1, **{**args, key: "missing"})
                self.run_composite(1, **{**args, key: "../outside"})


class GithubActionContractTests(unittest.TestCase):
    maxDiff = None

    def test_ci_provisions_build_dependencies_before_offline_tests(self):
        requirements = set(tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["build-system"]["requires"])
        for name in ("ci.yml", "release-check.yml"):
            with self.subTest(workflow=name):
                workflow = (REPO_ROOT / ".github/workflows" / name).read_text()
                installs = list(re.finditer(r"^\s+run: (python3 -m pip install [^\n]+)$", workflow, re.MULTILINE))
                provisioning = [match for match in installs if requirements.issubset(shlex.split(match.group(1))[4:])]
                self.assertTrue(provisioning, "Build isolation does not install tools into the test interpreter")
                self.assertLess(provisioning[0].start(), workflow.index("python3 -m unittest"))
                self.assertLess(provisioning[0].start(), workflow.index("PIP_NO_INDEX:"))

    def test_action_metadata_declares_stable_offline_contract(self):
        action = read_action()

        self.assertIn("name: Roadmap Delivery Validate", action)
        self.assertIn("using: composite", action)
        self.assertEqual(section_keys(action, "inputs"), EXPECTED_INPUTS)
        self.assertEqual(section_keys(action, "outputs"), EXPECTED_OUTPUTS)
        self.assertIn('default: "false"', action)
        self.assertIn("Reserved action-level opt-in; use the host-smoke workflow", action)

    def test_action_command_assembly_delegates_to_existing_offline_tools(self):
        action = read_action()
        reports = REPORTS_PY.read_text(encoding="utf-8")

        required_snippets = (
            "roadmap_delivery.cli",
            "github-action",
            "--repo-root",
            "--report-format",
        )
        for snippet in required_snippets:
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, action)

        report_snippets = (
            '"roadmap_delivery.cli"',
            '"validate"',
            "scripts/build_adapters.py",
            "scripts/check_release_privacy.py",
            "scripts/build_release.py",
            "reserved-for-later-phase",
        )
        for snippet in report_snippets:
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, reports)

        forbidden_snippets = (
            "${{ secrets.",
            "gh release",
            "twine upload",
            "npm publish",
            "git push",
            "~/.codex",
        )
        for snippet in forbidden_snippets:
            with self.subTest(snippet=snippet):
                self.assertNotIn(snippet, action)

    def test_action_truthy_helper_is_bash_32_compatible(self):
        action = read_action()

        self.assertNotIn("${1,,}", action)
        self.assertIn("tr '[:upper:]' '[:lower:]'", action)
        self.assertIn('printf \'%s\' "$1"', action)

    def test_action_docs_match_metadata_contract(self):
        readme = ACTION_README.read_text(encoding="utf-8")
        guide = GITHUB_ACTION_DOC.read_text(encoding="utf-8")

        for input_name in EXPECTED_INPUTS:
            with self.subTest(input=input_name):
                self.assertIn(f"`{input_name}`", readme)
                self.assertIn(f"`{input_name}`", guide)

        for output_name in EXPECTED_OUTPUTS:
            with self.subTest(output=output_name):
                self.assertIn(f"`{output_name}`", readme)
                self.assertIn(f"`{output_name}`", guide)

        self.assertIn("Strict mode is opt-in", guide)
        self.assertIn("does not require secrets", guide)
        defaults = dict(re.findall(r'^  ([\w-]+):\n    description: .*\n    required: false\n    default: "(.*)"$', read_action(), re.M))
        for doc in (readme, guide):
            for name in ("privacy-scan", "adapter-check"):
                self.assertIn(f"| `{name}` | `{defaults[name]}` |", doc)
            self.assertRegex(doc, r"\| `review-evidence-status` \| .*?`not_due`")
            self.assertIn("framework_check_unavailable", doc)

    def test_action_cli_writes_json_report_and_github_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            report_file = tmp_path / "action-report.json"
            output_file = tmp_path / "github-output.txt"

            proc = run_action_cli(
                tmp_path,
                *DEMO_ARGS,
                "--strict",
                "--allow-warning",
                "worktree_dirty",
                "--no-adapter-check",
                "--no-privacy-scan",
                "--no-release-check",
                "--report-format",
                "json",
                "--report-file",
                str(report_file),
                "--github-output",
                str(output_file),
                "--json",
            )
            stdout_report = json.loads(proc.stdout)
            file_report = json.loads(report_file.read_text(encoding="utf-8"))
            output_text = output_file.read_text(encoding="utf-8")

            self.assertEqual(stdout_report["status"], "passed")
            self.assertEqual(file_report["status"], "passed")
            self.assertEqual(file_report["outputs"]["validation-status"], "passed")
            self.assertEqual(file_report["outputs"]["adapter-status"], "not-requested")
            self.assertEqual(framed_outputs(output_text), file_report["outputs"])
            self.assertEqual(file_report["outputs"]["report-file"], str(report_file.resolve()))

    def test_multiline_output_heredoc_and_no_repo_pollution(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "outputs"
            fields = {"first": "head\nEOF_ab\nsecond=spoofed\n\n", "second": ""}
            with patch("roadmap_delivery.reports.secrets.token_hex", side_effect=["ab", "cd", "ef"]):
                write_github_action_outputs(output, fields)
            self.assertEqual(framed_outputs(output.read_text()), fields)
            with self.assertRaises(ValueError):
                write_github_action_outputs(output, {"bad\nname": "value"})

            root, env = demo_consumer(Path(tmp))
            before = set(root.rglob("*"))
            result = cli(root, env, "github-action", *DEMO_ARGS, "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(before, set(root.rglob("*")))
            for path in (data["github_output_file"], data["outputs"]["report-file"]):
                self.assertTrue(Path(path).is_file())
                self.assertFalse(Path(path).is_relative_to(root))

    def test_action_cli_writes_text_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            report_file = tmp_path / "action-report.txt"
            output_file = tmp_path / "github-output.txt"

            proc = run_action_cli(
                tmp_path,
                *DEMO_ARGS,
                "--strict",
                "--allow-warning",
                "worktree_dirty",
                "--no-adapter-check",
                "--no-privacy-scan",
                "--no-release-check",
                "--report-format",
                "text",
                "--report-file",
                str(report_file),
                "--github-output",
                str(output_file),
            )
            report_text = report_file.read_text(encoding="utf-8")

            self.assertIn("status: passed", proc.stdout)
            self.assertIn("validation-status: passed", report_text)
            self.assertIn("adapter-status: not-requested", report_text)

    def test_action_cli_blocks_missing_validation_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            report_file = tmp_path / "missing-target.json"
            output_file = tmp_path / "github-output.txt"

            proc = run_action_cli(
                tmp_path,
                "--no-adapter-check",
                "--no-privacy-scan",
                "--no-release-check",
                "--report-format",
                "json",
                "--report-file",
                str(report_file),
                "--github-output",
                str(output_file),
                "--json",
                allowed_returncodes=(1,),
            )
            stdout_report = json.loads(proc.stdout)
            file_report = json.loads(report_file.read_text(encoding="utf-8"))

            self.assertEqual(stdout_report["status"], "failed")
            self.assertEqual(file_report["outputs"]["validation-status"], "blocked")
            self.assertEqual(file_report["outputs"]["review-evidence-status"], "blocked")
            self.assertEqual(framed_outputs(output_file.read_text())["errors-count"], "1")


if __name__ == "__main__":
    unittest.main()

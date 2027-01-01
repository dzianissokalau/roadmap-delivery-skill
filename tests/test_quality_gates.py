import re
import runpy
import shutil
import subprocess
import tempfile
import textwrap
import tomllib
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"
VERSION = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
QUALITY_ROOTS = (
    REPO_ROOT / "README.md",
    REPO_ROOT / "CONTRIBUTING.md",
    REPO_ROOT / "SECURITY.md",
    REPO_ROOT / "docs/contributor-workflow.md",
    REPO_ROOT / f"docs/release-notes-{VERSION}.md",
    REPO_ROOT / ".github/ISSUE_TEMPLATE/config.yml",
    REPO_ROOT / "pyproject.toml",
    REPO_ROOT / "CHANGELOG.md",
    REPO_ROOT / "VERSION",
    REPO_ROOT / "core",
    REPO_ROOT / "schemas",
    REPO_ROOT / "src",
    REPO_ROOT / "scripts",
    REPO_ROOT / "skill" / "roadmap-delivery-skill",
    REPO_ROOT / "tests",
    REPO_ROOT / "adapters",
    WORKFLOW_DIR,
)
QUALITY_SUFFIXES = {".md", ".py", ".json", ".toml", ".yml", ".yaml"}


def iter_quality_files():
    for root in QUALITY_ROOTS:
        if root.is_file():
            candidates = [root]
        elif root.exists():
            candidates = sorted(path for path in root.rglob("*") if path.is_file())
        else:
            candidates = []
        for path in candidates:
            if path.name == "VERSION" or path.suffix.lower() in QUALITY_SUFFIXES:
                yield path


class QualityGateTests(unittest.TestCase):
    maxDiff = None

    def read_workflow(self, name):
        path = WORKFLOW_DIR / name
        self.assertTrue(path.exists(), path)
        return path.read_text(encoding="utf-8")

    def test_source_quality_files_are_ascii_and_have_clean_whitespace(self):
        checked = []
        failures = []

        for path in iter_quality_files():
            checked.append(path)
            data = path.read_bytes()
            try:
                text = data.decode("ascii")
            except UnicodeDecodeError as exc:
                failures.append(f"{path.relative_to(REPO_ROOT)} has non-ASCII byte at offset {exc.start}")
                continue
            for line_number, line in enumerate(text.splitlines(keepends=True), start=1):
                body = line[:-1] if line.endswith("\n") else line
                if body.endswith((" ", "\t")):
                    failures.append(f"{path.relative_to(REPO_ROOT)}:{line_number} has trailing whitespace")
                    break
            if text and not text.endswith("\n"):
                failures.append(f"{path.relative_to(REPO_ROOT)} is missing a final newline")

        self.assertGreater(len(checked), 20)
        self.assertEqual(failures, [])

    def test_ci_workflow_runs_repository_local_quality_gates(self):
        workflow = self.read_workflow("ci.yml")

        required_snippets = (
            "name: CI",
            "python3 -m unittest discover -s tests -v",
            "python3 -m py_compile",
            "scripts/build_release.py",
            "python3 -m unittest tests.test_schema_validation -v",
            "python3 scripts/build_codex_package.py --check",
            "python3 -m unittest tests.test_quality_gates -v",
            "./.github/actions/roadmap-delivery-validate",
            "report-file: ${{ runner.temp }}/roadmap-delivery-validate.json",
            "python3 -m roadmap_delivery.cli validate",
            "git diff --check",
            "CODEX_QUICK_VALIDATE",
        )
        for snippet in required_snippets:
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, workflow)

    def test_contributor_route_and_project_links(self):
        project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]
        self.assertEqual(project["version"], VERSION)
        self.assertEqual(project["requires-python"], ">=3.11,<3.15")
        import json
        for package in ("src", "skill/roadmap-delivery-skill/runtime", "dist/claude/skills/roadmap-delivery-skill/runtime"):
            manifest = json.loads((REPO_ROOT / package / "roadmap_delivery/_resources/runtime-manifest.json").read_text())
            self.assertEqual(manifest["python"], project["requires-python"])
            self.assertEqual(manifest["version"], VERSION)
        for host in ("codex", "claude"):
            capabilities = (REPO_ROOT / f"host-capabilities/{host}.yaml").read_text()
            self.assertIn(f"candidate_version: {VERSION}", capabilities)
            self.assertIn('python: ">=3.11,<3.15"', capabilities)
            self.assertIn("qualified_pair: macOS_arm64_CPython_3.12.16_only", capabilities)
        self.assertEqual(project["license"], {"file": "LICENSE"})
        repo = project["urls"]["Repository"]
        self.assertEqual(repo, "https://github.com/dzianissokalau/roadmap-delivery-skill")
        guide = (REPO_ROOT / "CONTRIBUTING.md").read_text()
        self.assertIn("All six historical regression cases must pass", guide)
        self.assertNotIn("known expected failures", guide)
        for name in ("installing-claude.md", "installing-codex.md", "host-smoke-checks.md", "release-process.md"):
            document = (REPO_ROOT / "docs" / name).read_text()
            self.assertIn("CPython 3.12.16", document)
            self.assertNotIn(">=3.12,<3.13", document)
            if name.startswith("installing-"):
                self.assertIn(f"-{VERSION}.tar.gz", document)
            if name in ("installing-claude.md", "host-smoke-checks.md"):
                self.assertIn("--plugin-dir", document)
                self.assertNotIn("CLAUDE_PLUGIN_DIR", document)
        self.assertIn("git clone " + repo + ".git", guide)
        self.assertIn("python3.12 -m unittest tests.test_quality_gates -v", guide)
        self.assertIn("git status --short", guide)
        self.assertIn("scripts/build_adapters.py --write", guide)
        self.assertIn(f"docs/release-notes-{VERSION}.md", guide)
        self.assertIn(project["urls"]["Security"], (REPO_ROOT / ".github/ISSUE_TEMPLATE/config.yml").read_text())
        self.assertIn(repo + "/security/advisories/new", (REPO_ROOT / "SECURITY.md").read_text())
        readme = (REPO_ROOT / "README.md").read_text()
        self.assertIn("--repo-root examples/demo-roadmap", readme)
        self.assertNotIn("--roadmap-slug framework-core-and-release-readiness", readme)

    def test_ignore_rules_leave_source_and_public_guides_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copyfile(REPO_ROOT / ".gitignore", Path(tmp) / ".gitignore")
            subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
            ignored = [".venv/bin/python", "src/roadmap_delivery.egg-info/PKG-INFO",
                       "build/lib/module.py", ".pytest_cache/state", "host-smoke-reports/codex.json"]
            visible = ["automation/README.md", "src/roadmap_delivery/build/helper.py",
                       "docs/release-notes.md", "tests/fixtures/host-smoke-reports/example.json"]
            result = subprocess.run(["git", "-c", "core.excludesFile=/dev/null", "check-ignore",
                                     "--no-index", "--stdin"], cwd=tmp, text=True, capture_output=True,
                                    input="\n".join(ignored + visible) + "\n", check=True)
            self.assertEqual(result.stdout.splitlines(), ignored)

    def test_release_rejects_mismatched_version_sources(self):
        build = runpy.run_path(str(REPO_ROOT / "scripts/build_release.py"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in build["SOURCE_PATHS"]:
                path = REPO_ROOT / name
                if path.is_dir():
                    (root / name).mkdir(parents=True)
                else:
                    shutil.copyfile(path, root / name)
            notes = f"docs/release-notes-{VERSION}.md"
            resource = "src/roadmap_delivery/_resources/VERSION"
            for name in (notes, resource, "skill/roadmap-delivery-skill/LICENSE", "dist/claude/LICENSE",
                         "skill/roadmap-delivery-skill/SKILL.md", "skill/roadmap-delivery-skill/references/phase-loop.md",
                         "skill/roadmap-delivery-skill/scripts/validate_delivery_artifacts.py"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(REPO_ROOT / name, root / name)
            build["validate_release_inputs"](root, VERSION)
            for name, message in (("pyproject.toml", "project.version"), (resource, "CLI resource"),
                                  (notes, "Release notes title"), ("CHANGELOG.md", "CHANGELOG")):
                with self.subTest(name=name):
                    path = root / name
                    text = path.read_text()
                    path.write_text(text.replace(VERSION, "99.0.0", 1))
                    with self.assertRaisesRegex(build["ReleaseBuildError"], message):
                        build["validate_release_inputs"](root, VERSION)
                    path.write_text(text)

    def test_ci_and_release_event_selection(self):
        # The two flow lists use JSON syntax so the offline suite needs no YAML dependency.
        import json

        cases = (
            ("push", "codex/feature", False),
            ("push", "feature", False),
            ("push", "main", True),
            ("pull_request", "opened", True),
            ("pull_request", "synchronize", True),
            ("pull_request", "reopened", True),
            ("pull_request", "closed", False),
            ("pull_request", "edited", False),
            ("workflow_dispatch", None, True),
        )
        for filename in ("ci.yml", "release-check.yml"):
            with self.subTest(workflow=filename):
                workflow = self.read_workflow(filename)
                events = re.search(
                    r"^on:\n  pull_request:\n    types: (\[.*\])\n"
                    r"  push:\n    branches: (\[.*\])\n  workflow_dispatch:\n(?=\n\S)",
                    workflow, re.MULTILINE,
                )
                self.assertIsNotNone(events)
                actions, branches = map(json.loads, events.groups())
                self.assertCountEqual(actions, ["opened", "synchronize", "reopened"])
                self.assertEqual(branches, ["main"])
                for event, value, expected in cases:
                    with self.subTest(event=event, value=value):
                        allowed = {"pull_request": actions, "push": branches, "workflow_dispatch": [None]}
                        self.assertEqual(value in allowed[event], expected)

    def test_only_superseded_pr_runs_share_a_cancellable_group(self):
        names = set()
        for filename, expected_name, job in (
            ("ci.yml", "CI", "Quality Gates (${{ matrix.os }}, Python ${{ matrix.python }})"),
            ("release-check.yml", "Release Check", "Build Release Artifact"),
        ):
            workflow = self.read_workflow(filename)
            self.assertTrue(workflow.startswith(f"name: {expected_name}\n"))
            self.assertIn(f"\n    name: {job}\n", workflow)
            names.add(expected_name.casefold())
            # Pin the actual Actions expressions: same PR, same event, same workflow.
            # A run ID instead of a shared ref keeps main and dispatch runs independent.
            self.assertIn(
                "\nconcurrency:\n"
                "  group: ${{ github.workflow }}-${{ github.event_name }}-"
                "${{ github.event.pull_request.number || github.run_id }}\n"
                "  cancel-in-progress: ${{ github.event_name == 'pull_request' }}\n",
                workflow,
            )
        self.assertEqual(len(names), 2)

    def test_release_check_builds_local_artifact_without_publication(self):
        workflow = self.read_workflow("release-check.yml")

        required_snippets = (
            "name: Release Check",
            "python3 -m unittest discover -s tests -v",
            "python3 scripts/build_codex_package.py --check",
            "python3 scripts/check_release_privacy.py --repo-root .",
            "python3 scripts/build_release.py --check",
            "./.github/actions/roadmap-delivery-validate",
            "repo-root: examples/demo-roadmap",
            "python3 scripts/build_release.py --output-dir dist --json",
            "uses: actions/upload-artifact@",
            "roadmap-delivery-release-artifacts",
        )
        for snippet in required_snippets:
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, workflow)
        forbidden_publication = ("gh release", "twine upload", "npm publish")
        for snippet in forbidden_publication:
            with self.subTest(snippet=snippet):
                self.assertNotIn(snippet, workflow)

    def test_workflows_do_not_interpolate_inputs_in_run_steps(self):
        revisions = {}
        for path in WORKFLOW_DIR.glob("*.yml"):
            workflow = path.read_text()
            self.assertIn("permissions:\n  contents: read\n", workflow)
            self.assertNotIn(": write", workflow)
            self.assertIn("persist-credentials: false", workflow)
            for line in workflow.splitlines():
                if "${{ inputs." in line:
                    self.assertRegex(line, r"^\s+(?:if|CODEX_BINARY|CLAUDE_BINARY): \$\{\{ inputs\.\w+ \}\}$")
            for ref in re.findall(r"(?m)^\s*uses: (\S+)", workflow):
                if ref.startswith("./"):
                    continue
                name, revision = ref.split("@")
                self.assertRegex(revision, r"^[0-9a-f]{40}$")
                self.assertEqual(revisions.setdefault(name, revision), revision)
        self.assertEqual(set(revisions), {"actions/checkout", "actions/setup-python", "actions/upload-artifact"})

    def test_dispatch_rejects_invalid_executables_before_launch(self):
        workflow = self.read_workflow("host-smoke-nightly.yml")
        first = workflow.split("    steps:\n", 1)[1].split("\n      - name: Check out", 1)[0]
        script = textwrap.dedent(first.split("        run: |\n", 1)[1])
        self.assertNotIn("scripts/host_smoke.py", script)
        with tempfile.TemporaryDirectory() as tmp:
            valid = {"CODEX_BINARY": "codex", "CLAUDE_BINARY": "claude"}
            for key in valid:
                for value in (valid[key], "codex; touch pwned", "$(touch pwned)", "claude\ntrue", "../host", ""):
                    with self.subTest(key=key, value=value):
                        proc = subprocess.run(["bash", "-e", "-c", script], cwd=tmp, capture_output=True,
                                              env={**valid, key: value})
                        self.assertEqual(proc.returncode, 0 if value == valid[key] else 2)
                        self.assertFalse((Path(tmp) / "pwned").exists())

    def test_public_ci_validates_demo_and_runs_framework_checks_separately(self):
        for name in ("ci.yml", "release-check.yml"):
            workflow = self.read_workflow(name)
            self.assertIn("repo-root: examples/demo-roadmap", workflow)
            self.assertIn("roadmap-slug: demo-roadmap", workflow)
            self.assertNotIn("framework-core-and-release-readiness", workflow)
            self.assertIn("python3 scripts/build_adapters.py --check", workflow)
            self.assertIn("python3 scripts/check_release_privacy.py --repo-root .", workflow)

    def test_workflows_do_not_require_private_codex_paths_or_credentials(self):
        for filename in ("ci.yml", "release-check.yml"):
            with self.subTest(filename=filename):
                workflow = self.read_workflow(filename)
                self.assertNotIn("/Users/", workflow)
                self.assertNotIn("~/.codex", workflow)
                self.assertNotIn("${{ secrets.", workflow)

    def test_readme_documents_local_ci_equivalents(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")

        required_snippets = (
            "## CI And Release Checks",
            "python3 -m unittest discover -s tests -v",
            "python3 -m py_compile",
            "python3 -m unittest tests.test_schema_validation -v",
            "python3 scripts/build_codex_package.py --check",
            "python3 -m unittest tests.test_quality_gates -v",
            "python3 scripts/build_release.py --check",
            "python3 -m roadmap_delivery.cli validate",
            "git diff --check",
            "CODEX_QUICK_VALIDATE",
            f"roadmap-delivery-{VERSION}-checksums.sha256",
        )
        for snippet in required_snippets:
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, readme)


if __name__ == "__main__":
    unittest.main()

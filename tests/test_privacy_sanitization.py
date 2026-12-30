import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.check_release_privacy import scan_release
from tests.fixtures.public_readiness.offline import init_repo, offline_env


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "check_release_privacy.py"


class PrivacySanitizationTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.env = offline_env(Path(temporary.name).resolve())

    def run_scanner(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=cwd or REPO_ROOT,
            env=self.env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )

    def parse_json(self, result):
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            self.fail(f"scanner did not emit JSON: {exc}\nstdout={result.stdout}\nstderr={result.stderr}")

    def test_current_release_bound_files_pass_privacy_scan(self):
        result = self.run_scanner("--repo-root", str(REPO_ROOT), "--json")

        report = self.parse_json(result)
        self.assertEqual(result.returncode, 0, report)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["findings"], [])
        self.assertGreater(report["files_scanned"], 20)

    def test_scanner_detects_unsanitized_local_paths(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "README.md").write_text(
                "Do not publish /Users/alice/project/private-state.md\n",
                encoding="utf-8",
            )

            result = self.run_scanner(
                "--repo-root",
                str(root),
                "--release-path",
                "README.md",
                "--json",
            )

        report = self.parse_json(result)
        self.assertEqual(result.returncode, 1, report)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["findings"][0]["code"], "local_absolute_path")
        self.assertEqual(report["findings"][0]["path"], "README.md")

    def test_scanner_detects_obvious_secret_shapes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "README.md").write_text(
                "Do not publish AKIAIOSFODNN7EXAMPLE\n",
                encoding="utf-8",
            )

            result = self.run_scanner(
                "--repo-root",
                str(root),
                "--release-path",
                "README.md",
                "--json",
            )

        report = self.parse_json(result)
        self.assertEqual(result.returncode, 1, report)
        self.assertEqual(report["findings"][0]["code"], "aws_access_key")
        self.assertEqual(report["findings"][0]["match"], "<redacted>")

    def test_synthetic_evidence_is_clean_until_a_local_path_is_added(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "automation" / "fixture"
            evidence.mkdir(parents=True)
            for name in ("state.json", "review.md", "runs.jsonl"):
                (evidence / name).write_text('{"project": "<repo>/example"}\n')
            args = ("--repo-root", tmp, "--release-path", "automation", "--json")
            clean = self.run_scanner(*args)
            self.assertEqual(clean.returncode, 0)
            self.assertEqual(self.parse_json(clean)["files_scanned"], 3)
            leak = "/home/" + "synthetic-person/project"
            (evidence / "runs.jsonl").write_text(json.dumps({"project": leak}))
            result = self.run_scanner(*args)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(self.parse_json(result)["rule_counts"], {"local_absolute_path": 1})
            self.assertNotIn("synthetic-person", result.stdout + result.stderr)

    def test_source_template_is_scanned_in_checkout_index_and_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            init_repo(root, self.env)
            relative = "adapters/claude/plugin.json.template"
            template = root / relative
            template.parent.mkdir(parents=True)
            template.write_text(json.dumps({"description": "/home/" + "fixture-person/project"}))
            subprocess.run(["git", "add", "--", relative], cwd=root, env=self.env, check=True)
            bundle = root / "source.tar"
            with tarfile.open(bundle, "w") as archive:
                archive.add(template, arcname="source/" + relative)
            for surface in ("release-paths", "tracked", "bundle"):
                with self.subTest(surface=surface):
                    args = ["--repo-root", str(root), "--surface", surface, "--json"]
                    if surface == "bundle":
                        args.extend(["--bundle", str(bundle)])
                    result = self.run_scanner(*args)
                    report = self.parse_json(result)
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(report["files_scanned"], 1)
                    self.assertEqual(report["rule_counts"], {"local_absolute_path": 1})
                    self.assertNotIn("fixture-person", result.stdout + result.stderr)

    def test_tracked_tree_and_extended_patterns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            env = offline_env(root)
            init_repo(root, env)
            values = {
                ".env.local": "SERVICE_TOKEN=" + "synthetic" * 4,
                ".config/auth": "github_pat_" + "X" * 30,
                "build.sh": "export API_KEY=" + "sk-proj-" + "Y" * 30,
                "record.jsonl": json.dumps({"dir": "C:\\Users\\" + "example person\\demo"}),
                "other.log": "C:/Users/" + "example-person/demo",
                "paths.json": "/var/" + "folders/fixture/scratch",
                "control.py": "token = preflight_first_command_token(command)",
                ".gitignore": "ignored.env\n",
            }
            for name, data in values.items():
                (root / name).parent.mkdir(exist_ok=True)
                (root / name).write_text(data)
            subprocess.run(["git", "add", *values], cwd=root, env=env, check=True)
            # Index bytes and working files intentionally differ.
            (root / "build.sh").write_text("echo safe")
            (root / "ignored.env").write_text("PASSWORD=" + "Z" * 32)
            (root / "new.md").write_text("/private/" + "tmp/example-person")
            args = ("--repo-root", tmp, "--json", "--surface")
            tracked = self.run_scanner(*args, "tracked")
            report = self.parse_json(tracked)
            self.assertEqual(tracked.returncode, 1)
            self.assertEqual(report["sources"]["index"]["files_with_findings"], 6)
            self.assertEqual(report["rule_counts"], {
                "generic_secret_assignment": 2, "github_token": 1, "openai_api_key": 1,
                "local_absolute_path": 2, "local_temp_path": 1,
            })
            working = self.run_scanner(*args, "working-tree")
            self.assertEqual(working.returncode, 1)
            sources = self.parse_json(working)["sources"]
            self.assertEqual(sources["tracked"]["files_with_findings"], 5)
            self.assertEqual(sources["ignored"]["rule_counts"], {"generic_secret_assignment": 1})
            self.assertEqual(sources["untracked"]["rule_counts"], {"local_temp_path": 1})
            for result in (tracked, working):
                for secret in ("example-person", "example person", "synthetic", "X"*30, "Y"*30, "Z"*32, str(root)):
                    self.assertNotIn(secret, result.stdout + result.stderr)

    def test_fixture_exemption_is_exact_and_does_not_hide_adjacent_finding(self):
        fixture = "tests/test_privacy_sanitization.py"
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / fixture
            target.parent.mkdir()
            original = Path(__file__).read_text()
            target.write_text(original)
            args = ("--repo-root", tmp, "--surface", "working-tree", "--json")
            raw = self.run_scanner(*args)
            self.assertEqual(self.parse_json(raw)["rule_counts"], {"local_absolute_path": 1, "aws_access_key": 1})
            allowed = (*args, "--exclude-fixture", fixture)
            clean = self.run_scanner(*allowed)
            self.assertEqual(clean.returncode, 0)
            self.assertEqual(len(self.parse_json(clean)["excluded_assertions"]), 2)
            target.write_text(original.replace("                encoding=", "                # /home/" +
                                               "another-person/demo\n                encoding=", 1))
            caught = self.run_scanner(*allowed)
            self.assertEqual(caught.returncode, 1)
            self.assertEqual(self.parse_json(caught)["rule_counts"], {"local_absolute_path": 1})
            self.assertNotIn("another-person", caught.stdout)
            for invalid in ("README.md", "tests/other.py", "./" + fixture, "../" + fixture):
                result = self.run_scanner(*args, "--exclude-fixture", invalid)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn(invalid, result.stderr)

    def test_external_directory_and_archive_links_fail_without_reading_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            outside = Path(tmp) / "outside"
            outside.mkdir()
            (outside / "leak.txt").write_text("/home/" + "outside-person/project")
            (root / "link").symlink_to(outside, target_is_directory=True)
            direct = self.run_scanner("--repo-root", str(root / "link"), "--surface", "working-tree", "--json")
            self.assertEqual(direct.returncode, 1)
            self.assertEqual(self.parse_json(direct)["rule_counts"], {"unsafe_symlink": 1})
            for rel in (".", "link", "link/leak.txt"):
                result = self.run_scanner("--repo-root", str(root), "--release-path", rel, "--json")
                self.assertEqual(result.returncode, 1)
                self.assertEqual(self.parse_json(result)["rule_counts"], {"unsafe_symlink": 1})
                self.assertNotIn("outside-person", result.stdout)
            env = offline_env(root)
            init_repo(root, env)
            subprocess.run(["git", "add", "link"], cwd=root, env=env, check=True)
            indexed = self.run_scanner("--repo-root", str(root), "--surface", "tracked", "--json")
            self.assertEqual(indexed.returncode, 1)
            self.assertEqual(self.parse_json(indexed)["rule_counts"], {"unsafe_symlink": 1})
            bundle = root / "links.tar"
            with tarfile.open(bundle, "w") as archive:
                for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                    member = tarfile.TarInfo(f"link-{kind.decode()}")
                    member.type = kind
                    member.linkname = str(outside)
                    archive.addfile(member)
            result = self.run_scanner("--repo-root", str(root), "--surface", "bundle", "--bundle", str(bundle), "--json")
            self.assertEqual(result.returncode, 1)
            self.assertEqual(self.parse_json(result)["rule_counts"], {"unsafe_symlink": 2})
            self.assertNotIn(str(outside), result.stdout + result.stderr)

    def test_linked_ancestors_of_external_inputs_are_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = base / "repo"
            repo.mkdir()
            external = base / "outside"
            (external / "project").mkdir(parents=True)
            alias = base / "alias"
            alias.symlink_to(external, target_is_directory=True)
            with tarfile.open(external / "clean.tar", "w") as archive:
                archive.addfile(tarfile.TarInfo("README.md"))
            args = ("--repo-root", str(repo), "--json", "--surface", "bundle", "--bundle")
            clean = self.run_scanner(*args, str(external / "clean.tar"))
            self.assertEqual(clean.returncode, 0)
            self.assertEqual(self.parse_json(clean)["files_scanned"], 1)
            linked_archive = self.run_scanner(*args, str(alias / "clean.tar"))
            linked_root = self.run_scanner("--repo-root", str(alias / "project"), "--surface", "working-tree", "--json")
            for result in (linked_archive, linked_root):
                self.assertEqual(result.returncode, 1)
                report = self.parse_json(result)
                self.assertEqual(report["rule_counts"], {"unsafe_symlink": 1})
                self.assertEqual(report["files_scanned"], 0)
                self.assertNotIn(str(base), result.stdout + result.stderr)

    def test_bundle_surface_is_independent_and_diagnostics_are_redacted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_text("/home/" + "example-person/release")
            bundle = root / "clean.tar"
            with tarfile.open(bundle, "w") as archive:
                archive.addfile(tarfile.TarInfo("package/README.md"))
            result = self.run_scanner("--repo-root", tmp, "--surface", "bundle", "--bundle", "clean.tar", "--json")
            self.assertEqual(result.returncode, 0)
            self.assertEqual(self.parse_json(result)["files_scanned"], 1)
            missing = self.run_scanner("--repo-root", tmp, "--surface", "bundle", "--bundle", "private-name", "--json")
            self.assertEqual(missing.returncode, 1)
            self.assertNotIn("private-name", missing.stdout + missing.stderr)
            self.assertNotIn(tmp, missing.stdout + missing.stderr)

    def test_bundle_scan_rejects_forbidden_release_paths(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            leaked_file = root / "private.md"
            leaked_file.write_text("local automation evidence\n", encoding="utf-8")
            for arcname in (
                "automation/private.md",
                "roadmap-delivery-0.2.0/automation/private.md",
                "roadmap-delivery-0.2.0/roadmaps/private.md",
                "roadmap-delivery-0.2.0/.git/config",
                "package/nested/Automation/state.json",
                "package/adapters/.codex/record.json",
            ):
                with self.subTest(arcname=arcname):
                    bundle = root / f"{arcname.replace('/', '-')}.tar.gz"
                    with tarfile.open(bundle, "w:gz") as archive:
                        archive.add(leaked_file, arcname=arcname)

                    result = self.run_scanner(
                        "--repo-root",
                        str(root),
                        "--release-path",
                        "README.md",
                        "--bundle",
                        str(bundle),
                        "--json",
                    )

                    report = self.parse_json(result)
                    self.assertEqual(result.returncode, 1, report)
                    self.assertEqual(report["findings"][0]["code"], "forbidden_bundle_path")
                    self.assertEqual(report["findings"][0]["path"], arcname)

    def test_bundle_accepts_directory_markers_but_still_checks_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "subdir"
            folder.mkdir()
            (folder / "README.md").write_text("Public example\n")
            bundle = root / "sample.tar.gz"
            with tarfile.open(bundle, "w:gz") as archive:
                archive.add(folder, arcname="subdir/")
            result = self.run_scanner("--repo-root", tmp, "--surface", "bundle", "--bundle", str(bundle), "--json")
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(self.parse_json(result)["files_scanned"], 1)

            # Python's tarfile may strip directory suffixes before iteration.
            # Exercise the raw names too, including aliases and unsafe segments.
            with patch("tarfile.open") as reader:
                members = []
                for name in ("ok/", "OK", "bad//", "a/../", "/root/", ".git/", "a\\b/", "file.bin/"):
                    item = tarfile.TarInfo(name)
                    item.type = tarfile.REGTYPE if name == "file.bin/" else tarfile.DIRTYPE
                    members.append(item)
                reader.return_value.__enter__.return_value = members
                report = scan_release(root, [], [str(bundle)], surface="bundle")
                self.assertEqual(report["rule_counts"], {"forbidden_bundle_path": 7})

    def test_bundle_paths_cannot_alias_another_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "probe.tar.gz"
            with tarfile.open(bundle, "w:gz") as archive:
                for name in ("root/file", "root/FILE", "root/./alias", r"root\windows", "root//file"):
                    archive.addfile(tarfile.TarInfo(name))
            result = self.run_scanner("--repo-root", tmp, "--surface", "bundle", "--bundle", str(bundle), "--json")
            self.assertEqual(result.returncode, 1)
            self.assertEqual(self.parse_json(result)["rule_counts"], {"forbidden_bundle_path": 4})

    def test_ci_and_docs_reference_privacy_guardrails(self):
        workflow = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        security = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
        privacy = (REPO_ROOT / "docs" / "privacy-and-sanitization.md").read_text(encoding="utf-8")
        release_check = (REPO_ROOT / ".github" / "workflows" / "release-check.yml").read_text(encoding="utf-8")
        release_builder = (REPO_ROOT / "scripts" / "build_release.py").read_text(encoding="utf-8")

        self.assertIn("python3 scripts/check_release_privacy.py --repo-root .", workflow)
        self.assertIn("SECURITY.md", readme)
        self.assertIn("docs/privacy-and-sanitization.md", readme)
        self.assertIn("python3 scripts/build_release.py --check", release_check)
        self.assertIn('"SECURITY.md"', release_builder)
        self.assertIn('"dist/claude"', release_builder)
        self.assertIn('"host-capabilities"', release_builder)
        self.assertIn('"CHANGELOG.md"', release_builder)
        self.assertIn('"docs"', release_builder)
        self.assertIn("Reporting A Vulnerability", security)
        self.assertIn("Manual Release Checklist", privacy)


if __name__ == "__main__":
    unittest.main()

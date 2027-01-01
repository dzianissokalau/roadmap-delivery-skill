import hashlib
import io
import json
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
VERSION = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()


class ReleaseBuilderTests(unittest.TestCase):
    maxDiff = None

    def test_release_rejects_cli_version_drift(self):
        builder = runpy.run_path(str(REPO_ROOT / "scripts/build_release.py"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in builder["SOURCE_PATHS"]:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).touch()
            (root / "pyproject.toml").write_text('[project]\nversion = "0.0.0"\n')
            with self.assertRaisesRegex(builder["ReleaseBuildError"], "project.version must match VERSION"):
                builder["validate_release_inputs"](root, VERSION)

    def test_release_rejects_invalid_cli_metadata(self):
        builder = runpy.run_path(str(REPO_ROOT / "scripts/build_release.py"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in builder["SOURCE_PATHS"]:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).touch()
            (root / "pyproject.toml").write_text('[project\n')
            with self.assertRaisesRegex(builder["ReleaseBuildError"], "Cannot read package metadata"):
                builder["validate_release_inputs"](root, VERSION)

    def build_release(self, output_dir, repo_root=REPO_ROOT):
        proc = subprocess.run(
            [
                sys.executable,
                "scripts/build_release.py",
                "--output-dir",
                str(output_dir),
                "--json",
            ],
            cwd=repo_root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        return json.loads(proc.stdout)

    def test_build_release_checksum_file_round_trips(self):
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "dist"
            report = self.build_release(output_dir)
            self.assertEqual(report["adapter_check"]["status"], "passed")
            self.assertEqual(report["codex_artifact_validation"]["status"], "passed")
            self.assertEqual(report["claude_artifact_validation"]["status"], "passed")
            self.assertEqual(report["generic_artifact_validation"]["status"], "passed")

            artifact_kinds = {item["kind"] for item in report["artifacts"]}
            self.assertEqual(
                artifact_kinds,
                {
                    "source_archive",
                    "codex_skill_package",
                    "claude_plugin_package",
                    "schema_bundle",
                    "cli_source_package",
                    "generic_markdown_pack",
                    "release_manifest",
                    "checksums",
                },
            )
            checksum_artifact = next(item for item in report["artifacts"] if item["kind"] == "checksums")
            checksum_path = Path(checksum_artifact["path"])

            self.assertTrue(checksum_path.is_file())
            expected = {
                item["filename"]: item["sha256"]
                for item in report["artifacts"]
                if item["kind"] != "checksums"
            }
            observed = {}
            for line in checksum_path.read_text(encoding="utf-8").splitlines():
                digest, filename = line.split("  ", 1)
                artifact_path = output_dir / filename
                self.assertTrue(artifact_path.is_file(), filename)
                observed[filename] = digest
                actual = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
                self.assertEqual(actual, digest)

            self.assertEqual(observed, expected)

    def test_build_release_contains_multi_host_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "dist"
            report = self.build_release(output_dir)
            artifacts = {item["kind"]: Path(item["path"]) for item in report["artifacts"]}

            with tarfile.open(artifacts["claude_plugin_package"], "r:gz") as archive:
                names = set(archive.getnames())
            self.assertIn(
                f"roadmap-delivery-claude-plugin-{VERSION}/.claude-plugin/plugin.json",
                names,
            )
            self.assertIn(
                f"roadmap-delivery-claude-plugin-{VERSION}/skills/roadmap-delivery-skill/SKILL.md",
                names,
            )
            self.assertIn(f"roadmap-delivery-claude-plugin-{VERSION}/agents/reviewer.md", names)
            self.assertIn(f"roadmap-delivery-claude-plugin-{VERSION}/hooks/hooks.json", names)

            with tarfile.open(artifacts["generic_markdown_pack"], "r:gz") as archive:
                names = set(archive.getnames())
            self.assertIn(f"roadmap-delivery-generic-markdown-pack-{VERSION}/README.md", names)
            self.assertIn(
                f"roadmap-delivery-generic-markdown-pack-{VERSION}/workflow/phase-loop.md",
                names,
            )
            self.assertIn(
                f"roadmap-delivery-generic-markdown-pack-{VERSION}/schemas/delivery_state.schema.json",
                names,
            )

            manifest = json.loads((output_dir / f"roadmap-delivery-{VERSION}-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["compatibility"]["requires_python"], ">=3.11,<3.15")
            self.assertEqual(manifest["compatibility"]["qualified_pairs"], ["macOS arm64 CPython 3.12.16"])
            self.assertEqual(manifest["compatibility"]["supported_host_packages"], ["codex", "claude"])
            self.assertEqual(manifest["compatibility"]["claude_plugin_path"], "dist/claude")

    def test_release_inputs_are_verified_in_a_disposable_checkout(self):
        builder = runpy.run_path(str(REPO_ROOT / "scripts/build_release.py"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name in builder["SOURCE_PATHS"]:
                source, dest = REPO_ROOT / name, root / name
                dest.parent.mkdir(exist_ok=True, parents=True)
                if source.is_dir():
                    shutil.copytree(source, dest, ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
                else:
                    shutil.copyfile(source, dest)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "add", "--", *builder["SOURCE_PATHS"]], cwd=root, check=True)
            builder["check_checkout_inputs"](root)
            for folder in ("dist/claude", "skill/roadmap-delivery-skill"):
                license_path = root / folder / "LICENSE"
                license_path.unlink()
                with self.assertRaisesRegex(builder["ReleaseBuildError"], "missing_license"):
                    builder["validate_release_inputs"](root, VERSION)
                license_path.write_bytes(b"altered")
                with self.assertRaisesRegex(builder["ReleaseBuildError"], "license_mismatch"):
                    builder["validate_release_inputs"](root, VERSION)
                shutil.copyfile(root / "LICENSE", license_path)
            stray = root / "config/untracked.json"
            stray.write_text("{}")
            with self.assertRaisesRegex(builder["ReleaseBuildError"], "untracked_source"):
                builder["check_checkout_inputs"](root)
            stray.unlink()
            for name in ("automation", "roadmaps", ".git", ".codex"):
                with self.subTest(name=name):
                    folder = root / "adapters/codex" / name
                    folder.mkdir()
                    with self.assertRaisesRegex(builder["ReleaseBuildError"], "private release input"):
                        builder["check_checkout_inputs"](root)
                    folder.rmdir()
            (root / "config/link").symlink_to(root / "docs", target_is_directory=True)
            with self.assertRaisesRegex(builder["ReleaseBuildError"], "unsafe_symlink"):
                builder["check_checkout_inputs"](root)

    def test_archive_validation_rejects_missing_license_wrong_modes_and_unsafe_entries(self):
        builder = runpy.run_path(str(REPO_ROOT / "scripts/build_release.py"))
        expected = (REPO_ROOT / "LICENSE").read_bytes()
        specs = [*builder["artifact_specs"](VERSION), builder["generic_spec"](VERSION)]
        self.assertEqual(len(specs), 6)
        with tempfile.TemporaryDirectory() as tmp:
            archive_path = Path(tmp) / "probe.tar.gz"

            def make(spec, *, license_data=expected, mode=0o644, extra=None, link=False):
                with tarfile.open(archive_path, "w:gz") as archive:
                    def add(name, data=b"", permissions=0o644, is_link=False):
                        info = tarfile.TarInfo(f"{spec.prefix}/{name}")
                        info.mode = permissions
                        if is_link:
                            info.type, info.linkname = tarfile.SYMTYPE, "LICENSE"
                        info.size = len(data)
                        archive.addfile(info, io.BytesIO(data))

                    for name in builder["REQUIRED_FILES"][spec.kind]:
                        data = b""
                        if name == ".claude-plugin/plugin.json":
                            data = json.dumps({"name": "roadmap-delivery", "version": VERSION}).encode()
                        add(name, data)
                    if license_data is not None:
                        add("LICENSE", license_data, mode)
                    if extra is not None:
                        add(extra, is_link=link)
                return builder["validate_artifact"](archive_path, spec, VERSION, expected, {})

            for spec in specs:
                with self.subTest(kind=spec.kind):
                    self.assertEqual(make(spec)["status"], "passed")
                    for change, error in [
                        ({"license_data": None}, "missing_license"),
                        ({"license_data": b"different"}, "license_mismatch"),
                        ({"mode": 0o755}, "wrong_mode"),
                    ]:
                        result = make(spec, **change)
                        self.assertEqual(result["status"], "failed")
                        self.assertIn(error, result["errors"])
                    for name in ("LICENSE", "../escape", "nested/.git/index", "nested/automation/state.json",
                                 "nested/roadmaps/plan.md", "nested/.codex/state", "a//b", "link", "license"):
                        result = make(spec, extra=name, link=name == "link")
                        self.assertEqual(result["status"], "failed")
                        self.assertTrue(result["forbidden_entries"])
                    self.assertIn("misplaced_license", make(spec, extra="references/LICENSE")["errors"])
                    if spec.kind == "codex_skill_package":
                        make(spec, extra="automation/state.json")
                        self.assertEqual(builder["validate_codex_artifact"](archive_path, VERSION)["status"], "failed")

    def test_extracted_source_rebuilds_without_git_and_ignores_generated_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            report = self.build_release(base / "dist")
            self.assertEqual(len(report["artifact_validations"]), 6)
            self.assertTrue(all(row["status"] == "passed" for row in report["artifact_validations"].values()))
            built = {item["kind"]: item for item in report["artifacts"]}
            with tarfile.open(built["source_archive"]["path"]) as archive:
                archive.extractall(base / "source", filter="data")
            root = base / "source" / f"roadmap-delivery-{VERSION}"
            self.assertFalse((root / ".git").exists())
            (root / "README.md").chmod(0o755)
            for extension in ("egg-info", "dist-info"):
                metadata = root / "src" / f"sample.{extension}"
                metadata.mkdir()
                (metadata / "PKG-INFO").write_text("Name: sample\n")
            before = {p: p.stat().st_mtime_ns for p in root.rglob("*")}
            after = self.build_release(base / "rebuilt", root)
            self.assertEqual(before, {p: p.stat().st_mtime_ns for p in root.rglob("*")})
            self.assertEqual({key: value["sha256"] for key, value in built.items()},
                             {item["kind"]: item["sha256"] for item in after["artifacts"]})
            for kind in ("source_archive", "cli_source_package"):
                with tarfile.open(built[kind]["path"]) as archive:
                    self.assertEqual(archive.getmember(f"{archive.getnames()[0].split('/')[0]}/README.md").mode, 0o644)
                    self.assertFalse(any(".egg-info/" in n or ".dist-info/" in n for n in archive.getnames()))

    def test_manifest_records_release_notes_packages_and_capabilities(self):
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "dist"
            report = self.build_release(output_dir)
            manifest = json.loads((output_dir / f"roadmap-delivery-{VERSION}-manifest.json").read_text(encoding="utf-8"))

            artifact_by_filename = {
                item["filename"]: item
                for item in report["artifacts"]
                if item["kind"] not in {"release_manifest", "checksums"}
            }
            self.assertEqual(manifest["release_notes"]["path"], f"docs/release-notes-{VERSION}.md")
            self.assertIn("known limitations", manifest["release_notes"]["source_of_truth_for"])
            self.assertIn("python3 scripts/build_release.py --check --json", manifest["verification_commands"])

            packages = {item["name"]: item for item in manifest["packages"]}
            self.assertEqual(
                sorted(packages),
                [
                    "roadmap-delivery-claude-plugin",
                    "roadmap-delivery-codex-skill",
                    "roadmap-delivery-generic-markdown-pack",
                ],
            )
            for package in packages.values():
                with self.subTest(package=package["name"]):
                    self.assertEqual(package["version"], VERSION)
                    self.assertIn(package["artifact"], artifact_by_filename)
                    self.assertEqual(package["sha256"], artifact_by_filename[package["artifact"]]["sha256"])
                    self.assertGreater(len(package["capability_summary"]), 1)
                    self.assertGreater(len(package["limitations"]), 0)

            self.assertEqual(packages["roadmap-delivery-codex-skill"]["host"], "codex")
            self.assertEqual(packages["roadmap-delivery-claude-plugin"]["host"], "claude")
            self.assertEqual(packages["roadmap-delivery-generic-markdown-pack"]["support_status"], "documentation_template")

    def test_manifest_and_checksum_bytes_are_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            first_dir = Path(tmp) / "first"
            second_dir = Path(tmp) / "second"
            self.build_release(first_dir)
            self.build_release(second_dir)

            for filename in (
                f"roadmap-delivery-{VERSION}-manifest.json",
                f"roadmap-delivery-{VERSION}-checksums.sha256",
            ):
                with self.subTest(filename=filename):
                    self.assertEqual(
                        (first_dir / filename).read_bytes(),
                        (second_dir / filename).read_bytes(),
                    )


if __name__ == "__main__":
    unittest.main()

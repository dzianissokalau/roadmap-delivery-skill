#!/usr/bin/env python3
"""Build deterministic local release artifacts for roadmap delivery."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

if not (3, 11) <= sys.version_info[:2] < (3, 15):
    raise SystemExit("Roadmap delivery requires Python 3.11 through 3.14.")

import tomllib
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
CODEX_SKILL_ROOT = "skill/roadmap-delivery-skill"
CLAUDE_PLUGIN_ROOT = "dist/claude"
SOURCE_PATHS = (
    "README.md",
    "SECURITY.md",
    "LICENSE",
    "pyproject.toml",
    "CHANGELOG.md",
    "VERSION",
    "docs",
    "core",
    "schemas",
    "src",
    "scripts",
    "adapters",
    "host-capabilities",
    "config",
    CLAUDE_PLUGIN_ROOT,
    CODEX_SKILL_ROOT,
)
CLI_SOURCE_PATHS = (
    "README.md",
    "LICENSE",
    "pyproject.toml",
    "CHANGELOG.md",
    "VERSION",
    "src",
)
SCHEMA_PATHS = (
    "LICENSE",
    "VERSION",
    "schemas",
)
RELEASE_VERIFICATION_COMMANDS = (
    "python3 -m unittest discover -s tests -v",
    "python3 scripts/build_adapters.py --check",
    "python3 scripts/build_codex_package.py --check",
    "python3 scripts/build_release.py --check --json",
    "python3 scripts/check_release_privacy.py --repo-root .",
    "python3 -m unittest tests.test_install_smoke -v",
    "git diff --check",
)


class ReleaseBuildError(RuntimeError):
    """Raised when release artifacts cannot be built safely."""


@dataclass(frozen=True)
class ArtifactSpec:
    kind: str
    filename: str
    prefix: str
    paths: Sequence[str]
    strip_prefix: Optional[str] = None


@dataclass(frozen=True)
class BuiltArtifact:
    kind: str
    filename: str
    path: Path
    sha256: str
    size: int

    def as_report(self, *, include_path: bool) -> Dict[str, Any]:
        row: Dict[str, Any] = {
            "kind": self.kind,
            "filename": self.filename,
            "sha256": self.sha256,
            "size": self.size,
        }
        if include_path:
            row["path"] = str(self.path)
        return row


def safe_relative_path(value: str, *, field: str) -> Path:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or not value:
        raise ReleaseBuildError(f"{field} must stay inside the repository: {value!r}")
    return path


def read_version(repo_root: Path) -> str:
    version_path = repo_root / "VERSION"
    try:
        version = version_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ReleaseBuildError(f"Cannot read VERSION: {exc}") from exc
    if not VERSION_RE.match(version):
        raise ReleaseBuildError(f"VERSION must be semantic version text, got {version!r}")
    return version


def validate_release_inputs(repo_root: Path, version: str) -> None:
    missing = [path for path in SOURCE_PATHS if not (repo_root / path).exists()]
    if missing:
        raise ReleaseBuildError(f"Release inputs are missing: {', '.join(missing)}")

    try:
        metadata = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ReleaseBuildError(f"Cannot read package metadata: {exc}") from exc
    project = metadata.get("project")
    if not isinstance(project, dict) or project.get("version") != version:
        raise ReleaseBuildError("pyproject.toml project.version must match VERSION")
    if project.get("requires-python") != ">=3.11,<3.15":
        raise ReleaseBuildError("project.requires-python must match the portable runtime")
    if project.get("license") != {"file": "LICENSE"}:
        raise ReleaseBuildError("pyproject.toml project.license must reference LICENSE")
    resources = repo_root / "src/roadmap_delivery/_resources"
    if (resources / "VERSION").read_text(encoding="utf-8").strip() != version:
        raise ReleaseBuildError("CLI resource version must match VERSION")

    release_notes = repo_root / release_notes_path(version)
    if not release_notes.is_file():
        raise ReleaseBuildError(f"Release notes are missing for {version}: {release_notes.relative_to(repo_root)}")
    release_notes_text = release_notes.read_text(encoding="utf-8")
    if release_notes_text.partition("\n")[0] != f"# Release Notes {version}":
        raise ReleaseBuildError("Release notes title must match VERSION")
    required_note_sections = (
        "## Release Artifacts",
        "## Local Verification",
        "## Limitations",
        "## Publication Boundary",
    )
    missing_note_sections = [section for section in required_note_sections if section not in release_notes_text]
    if missing_note_sections:
        raise ReleaseBuildError(
            "Release notes must be the source of truth for artifacts, verification, limitations, and publication: "
            + ", ".join(missing_note_sections)
        )

    changelog = (repo_root / "CHANGELOG.md").read_text(encoding="utf-8")
    entries = re.split(r"(?m)^## ", changelog)
    if len(entries) < 2 or not entries[1].startswith(f"{version} "):
        raise ReleaseBuildError(f"CHANGELOG.md must start with an entry for {version}")
    if "### Compatibility Notes" not in entries[1]:
        raise ReleaseBuildError("CHANGELOG.md must identify compatibility notes")

    license_bytes = (repo_root / "LICENSE").read_bytes()
    if not license_bytes.strip():
        raise ReleaseBuildError("missing_license: empty root LICENSE")
    for folder in (CODEX_SKILL_ROOT, CLAUDE_PLUGIN_ROOT):
        license_path = repo_root / folder / "LICENSE"
        if not license_path.is_file():
            raise ReleaseBuildError(f"missing_license: {folder}")
        if license_path.read_bytes() != license_bytes:
            raise ReleaseBuildError(f"license_mismatch: {folder}")

    skill_root = repo_root / CODEX_SKILL_ROOT
    for required in ("SKILL.md", "references/phase-loop.md", "scripts/validate_delivery_artifacts.py"):
        if not (skill_root / required).is_file():
            raise ReleaseBuildError(f"Codex skill package is missing {required}")


def artifact_specs(version: str) -> List[ArtifactSpec]:
    return [
        ArtifactSpec(
            kind="source_archive",
            filename=f"roadmap-delivery-{version}-source.tar.gz",
            prefix=f"roadmap-delivery-{version}",
            paths=SOURCE_PATHS,
        ),
        ArtifactSpec(
            kind="codex_skill_package",
            filename=f"roadmap-delivery-codex-skill-{version}.tar.gz",
            prefix=f"roadmap-delivery-codex-skill-{version}",
            paths=(CODEX_SKILL_ROOT,),
            strip_prefix=CODEX_SKILL_ROOT,
        ),
        ArtifactSpec(
            kind="claude_plugin_package",
            filename=f"roadmap-delivery-claude-plugin-{version}.tar.gz",
            prefix=f"roadmap-delivery-claude-plugin-{version}",
            paths=(CLAUDE_PLUGIN_ROOT,),
            strip_prefix=CLAUDE_PLUGIN_ROOT,
        ),
        ArtifactSpec(
            kind="schema_bundle",
            filename=f"roadmap-delivery-schemas-{version}.tar.gz",
            prefix=f"roadmap-delivery-schemas-{version}",
            paths=SCHEMA_PATHS,
        ),
        ArtifactSpec(
            kind="cli_source_package",
            filename=f"roadmap-delivery-cli-{version}.tar.gz",
            prefix=f"roadmap-delivery-cli-{version}",
            paths=CLI_SOURCE_PATHS,
        ),
    ]


def generic_artifact_filename(version: str) -> str:
    return f"roadmap-delivery-generic-markdown-pack-{version}.tar.gz"


def release_notes_path(version: str) -> str:
    return f"docs/release-notes-{version}.md"


def should_skip_file(path: Path) -> bool:
    generated_metadata = any(part.endswith((".egg-info", ".dist-info")) for part in path.parts)
    return path.name == ".DS_Store" or path.suffix == ".pyc" or "__pycache__" in path.parts or generated_metadata


PRIVATE_PARTS = {"automation", "roadmaps", ".git", ".codex"}


def safe_member(name: str) -> bool:
    parts = name.split("/")
    return (name.isprintable() and "\\" not in name and ":" not in name
            and all(part not in {"", ".", ".."} and part.casefold() not in PRIVATE_PARTS for part in parts))


def iter_release_files(repo_root: Path, paths: Sequence[str]) -> Iterable[Tuple[Path, Path]]:
    def visit(path: Path) -> Iterable[Tuple[Path, Path]]:
        relative = path.relative_to(repo_root)
        if path.is_symlink():
            raise ReleaseBuildError("unsafe_symlink in release inputs")
        if path != repo_root and not safe_member(relative.as_posix()):
            raise ReleaseBuildError("Unsafe or private release input")
        if path.is_dir():
            for child in sorted(path.iterdir()):
                yield from visit(child)
        elif not path.is_file():
            raise ReleaseBuildError("Missing or non-regular release input")
        elif not should_skip_file(relative):
            yield relative, path

    for raw_path in paths:
        relative = safe_relative_path(raw_path, field="release path")
        path = repo_root / relative
        if any((repo_root / parent).is_symlink() for parent in relative.parents):
            raise ReleaseBuildError("unsafe_symlink in release inputs")
        yield from visit(path)


def check_checkout_inputs(root: Path) -> None:
    # An extracted source archive has no index. Still check every member
    # before invoking the adapter builders, even in that case.
    selected = {rel.as_posix() for rel, _ in iter_release_files(root, SOURCE_PATHS)}
    if (root / ".git").is_symlink():
        raise ReleaseBuildError("unsafe_symlink in checkout metadata")
    if not (root / ".git").exists():
        return
    result = subprocess.run(
        ["git", "ls-files", "--cached", "-z", "--", *SOURCE_PATHS], cwd=root, capture_output=True,
    )
    if result.returncode:
        raise ReleaseBuildError("Cannot verify release inputs against the Git index")
    tracked = {os.fsdecode(name) for name in result.stdout.split(b"\0") if name}
    if selected - tracked:
        raise ReleaseBuildError("untracked_source: unexpected file under a release input")
    if tracked - selected:
        raise ReleaseBuildError("Missing or excluded tracked release input")


def package_modes(report: Dict[str, Any]) -> Dict[str, int]:
    """Use renderer declarations instead of filesystem execute bits."""
    return {row["path"]: int(row.get("mode", "0644"), 8) for row in report["files"]}


def archive_name(spec: ArtifactSpec, rel_path: Path) -> str:
    relative = rel_path.relative_to(spec.strip_prefix) if spec.strip_prefix else rel_path
    name = f"{spec.prefix}/{relative.as_posix()}"
    if not safe_member(name):
        raise ReleaseBuildError("Archive member escapes release root")
    return name


def write_tar_gz(repo_root: Path, output_path: Path, spec: ArtifactSpec, modes: Dict[str, int]) -> BuiltArtifact:
    files = list(iter_release_files(repo_root, spec.paths))
    if not files:
        raise ReleaseBuildError(f"No files selected for {spec.kind}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("wb") as raw_file:
        with gzip.GzipFile(filename="", fileobj=raw_file, mode="wb", mtime=0) as stream:
            with tarfile.open(fileobj=stream, mode="w") as archive:
                for rel_path, source in files:
                    name = archive_name(spec, rel_path)
                    data = source.read_bytes()
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    info.mode = modes.get(name.split("/", 1)[1], 0o644)
                    archive.addfile(info, io.BytesIO(data))
    return describe_artifact(spec.kind, output_path)


def describe_artifact(kind: str, path: Path) -> BuiltArtifact:
    data = path.read_bytes()
    return BuiltArtifact(
        kind=kind,
        filename=path.name,
        path=path,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
    )


REQUIRED_FILES = {
    "source_archive": {"VERSION", "pyproject.toml", "scripts/build_release.py", "src/roadmap_delivery/cli.py"},
    "cli_source_package": {"VERSION", "pyproject.toml", "src/roadmap_delivery/cli.py"},
    "schema_bundle": {"VERSION", "schemas/delivery_state.schema.json"},
    "codex_skill_package": {
        "SKILL.md", "references/phase-loop.md", "scripts/validate_delivery_artifacts.py",
        "runtime/roadmap_delivery/_resources/runtime-manifest.json",
        "runtime/roadmap_delivery/_resources/schemas/delivery_state.schema.json",
    },
    "claude_plugin_package": {
        ".claude-plugin/plugin.json", "README.md", "skills/roadmap-delivery-skill/SKILL.md",
        "agents/reviewer.md", "hooks/hooks.json", "hooks/roadmap_delivery_safety.py",
        "hooks/scripts/launch.sh",
        "skills/roadmap-delivery-skill/runtime/roadmap_delivery/_resources/runtime-manifest.json",
    },
    "generic_markdown_pack": {
        "README.md", "cli/install.md", "checklists/future-adapter.md", "capabilities/generic.yaml",
        "schemas/delivery_state.schema.json", "workflow/phase-loop.md",
    },
}


def validate_artifact(path: Path, spec: ArtifactSpec, version: str, license_bytes: bytes,
                      modes: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    """Inspect raw members before reading content. Do not resolve links by name."""
    required = REQUIRED_FILES[spec.kind] | {"LICENSE"}
    names = set()
    seen = set()
    forbidden = []
    errors = set()
    manifest_ok = False
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            prefix, _, relative = member.name.partition("/")
            if (not member.isfile() or not safe_member(member.name) or prefix != spec.prefix
                    or not relative or relative.casefold() in seen
                    or (spec.kind == "claude_plugin_package" and relative.endswith("agents/openai.yaml"))):
                forbidden.append(member.name)
                continue
            names.add(relative)
            seen.add(relative.casefold())
            if (member.mode not in (0o644, 0o755)
                    or (modes is not None and member.mode != modes.get(relative, 0o644))):
                errors.add("wrong_mode")
            if relative.endswith("/LICENSE"):
                if spec.kind != "source_archive" or relative not in {
                    f"{CODEX_SKILL_ROOT}/LICENSE", f"{CLAUDE_PLUGIN_ROOT}/LICENSE",
                }:
                    errors.add("misplaced_license")
            if relative == "LICENSE" or relative.endswith("/LICENSE"):
                if member.mode != 0o644:
                    errors.add("wrong_mode")
                if member.size != len(license_bytes) or archive.extractfile(member).read() != license_bytes:
                    errors.add("license_mismatch")
            elif relative == ".claude-plugin/plugin.json" and spec.kind == "claude_plugin_package":
                try:
                    metadata = json.load(archive.extractfile(member))
                    manifest_ok = (isinstance(metadata, dict) and metadata.get("name") == "roadmap-delivery"
                                   and metadata.get("version") == version)
                except ValueError:
                    manifest_ok = False
    missing = sorted(f"{spec.prefix}/{name}" for name in required - names)
    if "LICENSE" not in names:
        errors.add("missing_license")
    result = {}
    if spec.kind == "claude_plugin_package":
        result["manifest_identity_valid"] = manifest_ok
        if not manifest_ok:
            errors.add("invalid_plugin_identity")
    return {
        **result,
        "status": "failed" if missing or forbidden or errors else "passed",
        "required_entries_present": not missing,
        "missing": missing,
        "forbidden_entries": forbidden,
        "errors": sorted(errors),
        "entries": len(names),
    }


def generic_spec(version: str) -> ArtifactSpec:
    return ArtifactSpec("generic_markdown_pack", generic_artifact_filename(version),
                        f"roadmap-delivery-generic-markdown-pack-{version}", (".",))


def validate_package(path: Path, version: str, kind: str) -> Dict[str, Any]:
    specs = [*artifact_specs(version), generic_spec(version)]
    spec = next(item for item in specs if item.kind == kind)
    license_bytes = (Path(__file__).resolve().parents[1] / "LICENSE").read_bytes()
    return validate_artifact(path, spec, version, license_bytes)


def validate_codex_artifact(path: Path, version: str) -> Dict[str, Any]:
    return validate_package(path, version, "codex_skill_package")


def validate_claude_artifact(path: Path, version: str) -> Dict[str, Any]:
    return validate_package(path, version, "claude_plugin_package")


def validate_generic_artifact(path: Path, version: str) -> Dict[str, Any]:
    return validate_package(path, version, "generic_markdown_pack")


def run_json_command(command: Sequence[str], *, cwd: Path) -> Dict[str, Any]:
    proc = subprocess.run(
        command,
        cwd=cwd,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        payload = {"stdout": proc.stdout.strip()}
    return {
        "command": list(command),
        "returncode": proc.returncode,
        "stdout": payload,
        "stderr": proc.stderr.strip(),
        "status": "passed" if proc.returncode == 0 else "failed",
    }


def write_json(path: Path, payload: Dict[str, Any]) -> BuiltArtifact:
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8")
    return describe_artifact("release_manifest", path)


def write_checksums(path: Path, artifacts: Sequence[BuiltArtifact]) -> BuiltArtifact:
    lines = [f"{artifact.sha256}  {artifact.filename}\n" for artifact in sorted(artifacts, key=lambda item: item.filename)]
    path.write_text("".join(lines), encoding="utf-8")
    return describe_artifact("checksums", path)


def artifact_report_by_kind(artifacts: Sequence[BuiltArtifact]) -> Dict[str, BuiltArtifact]:
    return {artifact.kind: artifact for artifact in artifacts}


def release_package_metadata(version: str, artifacts: Sequence[BuiltArtifact]) -> List[Dict[str, Any]]:
    by_kind = artifact_report_by_kind(artifacts)

    def package(
        *,
        name: str,
        host: str,
        kind: str,
        install_source: str,
        support_status: str,
        capabilities: Sequence[str],
        limitations: Sequence[str],
    ) -> Dict[str, Any]:
        artifact = by_kind[kind]
        return {
            "name": name,
            "host": host,
            "version": version,
            "artifact": artifact.filename,
            "sha256": artifact.sha256,
            "size": artifact.size,
            "install_source": install_source,
            "support_status": support_status,
            "capability_summary": list(capabilities),
            "limitations": list(limitations),
        }

    return [
        package(
            name="roadmap-delivery-codex-skill",
            host="codex",
            kind="codex_skill_package",
            install_source=CODEX_SKILL_ROOT,
            support_status="supported",
            capabilities=(
                "Generated Codex skill instruction package.",
                "File-backed inspection and validation helper scripts.",
                "Phase model policy and blocked-remediation workflow guidance.",
                "Same-context review fallback when subagent review is unavailable.",
            ),
            limitations=(
                "Installed-skill synchronization is human-approved.",
                "Live Codex binary checks are optional and environment-dependent.",
            ),
        ),
        package(
            name="roadmap-delivery-claude-plugin",
            host="claude",
            kind="claude_plugin_package",
            install_source=CLAUDE_PLUGIN_ROOT,
            support_status="supported_local_plugin_package",
            capabilities=(
                "Generated local Claude plugin package.",
                "Packaged roadmap delivery skill, reviewer agent, and safety hooks.",
                "File-backed CLI validation against the same repository artifacts.",
                "Host-specific recurring automation is not assumed.",
            ),
            limitations=(
                "Installed-plugin synchronization is human-approved.",
                "Live Claude binary checks are optional and environment-dependent.",
            ),
        ),
        package(
            name="roadmap-delivery-generic-markdown-pack",
            host="generic",
            kind="generic_markdown_pack",
            install_source="generated release artifact",
            support_status="documentation_template",
            capabilities=(
                "Documentation and schema pack for future host adapter planning.",
                "No runtime integration claim for named hosts.",
                "Approval-boundary and validation guidance for future adapters.",
            ),
            limitations=(
                "Not a supported runtime package.",
                "Future hosts need their own capability file, adapter package, tests, and smoke checks.",
            ),
        ),
    ]


def build_once(repo_root: Path, output_dir: Path, *, include_paths: bool) -> Dict[str, Any]:
    check_checkout_inputs(repo_root)
    version = read_version(repo_root)
    validate_release_inputs(repo_root, version)
    output_dir.mkdir(parents=True, exist_ok=True)

    adapter_check = run_json_command(
        [sys.executable, "scripts/build_adapters.py", "--check", "--json"],
        cwd=repo_root,
    )
    if adapter_check["returncode"] != 0:
        raise ReleaseBuildError("Codex and Claude adapter generation check failed")

    codex_check = run_json_command(
        [sys.executable, "scripts/build_codex_package.py", "--check", "--json"],
        cwd=repo_root,
    )
    if codex_check["returncode"] != 0:
        raise ReleaseBuildError("Codex package generation check failed")

    specs = artifact_specs(version)
    reports = {row["adapter"]: row for row in adapter_check["stdout"]["reports"]}
    codex_modes = package_modes(reports["codex"])
    claude_modes = package_modes(reports["claude"])
    modes = {
        "codex_skill_package": codex_modes,
        "claude_plugin_package": claude_modes,
        "source_archive": {
            "scripts/build_release.py": 0o755,
            **{f"{CODEX_SKILL_ROOT}/{name}": mode for name, mode in codex_modes.items()},
            **{f"{CLAUDE_PLUGIN_ROOT}/{name}": mode for name, mode in claude_modes.items()},
        },
    }
    primary_artifacts = []
    validations = {}
    license_bytes = (repo_root / "LICENSE").read_bytes()

    def build_and_verify(root: Path, spec: ArtifactSpec) -> None:
        declared = modes.get(spec.kind, {})
        artifact = write_tar_gz(root, output_dir / spec.filename, spec, declared)
        validation = validate_artifact(artifact.path, spec, version, license_bytes, declared)
        if validation["status"] != "passed":
            raise ReleaseBuildError(f"{spec.kind} validation failed: {validation['errors']}")
        validations[spec.kind] = validation
        primary_artifacts.append(artifact)

    for spec in specs:
        build_and_verify(repo_root, spec)
    with tempfile.TemporaryDirectory(prefix="roadmap-delivery-generic-pack-") as generic_dir:
        # macOS may provide a system temp directory through /var or /tmp.
        generic_root = Path(generic_dir).resolve()
        generic_build = run_json_command(
            [sys.executable, "scripts/build_adapters.py", "--adapter", "generic",
             "--write", "--output-root", str(generic_root), "--json"],
            cwd=repo_root,
        )
        if generic_build["returncode"] != 0:
            raise ReleaseBuildError("Generic markdown pack generation failed")
        modes["generic_markdown_pack"] = package_modes(generic_build["stdout"]["reports"][0])
        build_and_verify(generic_root / "generic", generic_spec(version))

    manifest_payload = {
        "schema_version": 1,
        "name": "roadmap-delivery",
        "version": version,
        "version_policy": "VERSION is the repository release version; external publication is human-approved.",
        "release_notes": {
            "path": release_notes_path(version),
            "source_of_truth_for": [
                "release contents",
                "known limitations",
                "local verification commands",
                "publication boundary",
            ],
        },
        "artifacts": [artifact.as_report(include_path=False) for artifact in primary_artifacts],
        "packages": release_package_metadata(version, primary_artifacts),
        "verification_commands": list(RELEASE_VERIFICATION_COMMANDS),
        "compatibility": {
            "locking": "cooperative_posix_directory_locks",
            "live_host_versions": "untested_by_offline_release_checks",
            "codex_skill_path": CODEX_SKILL_ROOT,
            "claude_plugin_path": CLAUDE_PLUGIN_ROOT,
            "generic_markdown_pack": "documentation-only adapter preparation pack",
            "helper_scripts_remain_wrappers": True,
            "runtime_dependencies": "Python standard library only",
            "qualified_pairs": ["macOS arm64 CPython 3.12.16"],
            "requires_python": ">=3.11,<3.15",
            "bundled_resources": "Hash-bound canonical schemas and runtime manifest",
            "legacy_state_compatibility": "warning-backed where validators allow it",
            "supported_host_packages": ["codex", "claude"],
        },
        "publication": {
            "external_publication": False,
            "requires_human_approval": True,
        },
    }
    manifest = write_json(output_dir / f"roadmap-delivery-{version}-manifest.json", manifest_payload)
    checksums = write_checksums(output_dir / f"roadmap-delivery-{version}-checksums.sha256", [*primary_artifacts, manifest])
    all_artifacts = [*primary_artifacts, manifest, checksums]

    privacy_scan = run_json_command(
        [
            sys.executable,
            "scripts/check_release_privacy.py",
            "--repo-root",
            str(repo_root),
            "--json",
            *[part for artifact in primary_artifacts for part in ("--bundle", str(artifact.path))],
        ],
        cwd=repo_root,
    )
    if privacy_scan["returncode"] != 0:
        raise ReleaseBuildError("Release privacy scan failed")

    return {
        "schema_version": 1,
        "status": "ok",
        "version": version,
        "output_dir": str(output_dir) if include_paths else None,
        "artifacts": [artifact.as_report(include_path=include_paths) for artifact in all_artifacts],
        "adapter_check": {
            "status": adapter_check["status"],
            "package_status": adapter_check["stdout"].get("status") if isinstance(adapter_check["stdout"], dict) else None,
        },
        "codex_package_check": {
            "status": codex_check["status"],
            "package_status": codex_check["stdout"].get("status") if isinstance(codex_check["stdout"], dict) else None,
        },
        "artifact_validations": validations,
        "codex_artifact_validation": validations["codex_skill_package"],
        "claude_artifact_validation": validations["claude_plugin_package"],
        "generic_artifact_validation": validations["generic_markdown_pack"],
        "privacy_scan": {
            "status": privacy_scan["status"],
            "scanner_status": privacy_scan["stdout"].get("status") if isinstance(privacy_scan["stdout"], dict) else None,
            "findings": len(privacy_scan["stdout"].get("findings", [])) if isinstance(privacy_scan["stdout"], dict) else None,
        },
        "errors": [],
    }


def artifact_fingerprint(report: Dict[str, Any]) -> Dict[str, str]:
    return {
        str(artifact["filename"]): str(artifact["sha256"])
        for artifact in report.get("artifacts", [])
    }


def run_check(repo_root: Path) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="roadmap-delivery-release-a-") as first_dir:
        first = build_once(repo_root, Path(first_dir), include_paths=False)
        with tempfile.TemporaryDirectory(prefix="roadmap-delivery-release-b-") as second_dir:
            second = build_once(repo_root, Path(second_dir), include_paths=False)
    reproducible = artifact_fingerprint(first) == artifact_fingerprint(second)
    first["check"] = True
    first["reproducible"] = reproducible
    if not reproducible:
        first["status"] = "failed"
        first["errors"] = ["Release artifacts are not reproducible across two builds."]
    return first


def print_text(report: Dict[str, Any]) -> None:
    print(f"status: {report['status']}")
    print(f"version: {report.get('version')}")
    print(f"check: {report.get('check', False)}")
    print(f"reproducible: {report.get('reproducible', True)}")
    print(f"output_dir: {report.get('output_dir')}")
    print("artifacts:")
    for artifact in report.get("artifacts", []):
        print(f"- {artifact['filename']} {artifact['sha256']} ({artifact['size']} bytes)")
    print(f"errors: {len(report.get('errors', []))}")
    for error in report.get("errors", []):
        print(f"- {error}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", default=".", help="Repository root. Defaults to current directory.")
    parser.add_argument("--output-dir", default="dist", help="Output directory for release artifacts.")
    parser.add_argument("--check", action="store_true", help="Build twice in temporary directories and verify reproducibility.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root).expanduser().resolve()

    try:
        if args.check:
            report = run_check(repo_root)
        else:
            output_dir = Path(args.output_dir)
            if not output_dir.is_absolute():
                output_dir = repo_root / output_dir
            report = build_once(repo_root, output_dir.resolve(), include_paths=True)
            report["check"] = False
            report["reproducible"] = True
    except (OSError, ReleaseBuildError, tarfile.TarError) as exc:
        report = {
            "schema_version": 1,
            "status": "failed",
            "version": None,
            "output_dir": None,
            "artifacts": [],
            "check": bool(args.check),
            "reproducible": False,
            "errors": [str(exc)],
        }

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print_text(report)
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())

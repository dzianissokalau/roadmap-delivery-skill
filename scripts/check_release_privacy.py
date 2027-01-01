#!/usr/bin/env python3
"""Scan release-bound artifacts for obvious privacy and secret leaks."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tarfile
from typing import Any, Optional, Sequence

if not (3, 11) <= sys.version_info[:2] < (3, 15):
    raise SystemExit("Roadmap delivery requires Python 3.11 through 3.14.")


DEFAULT_RELEASE_PATHS = (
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
    "dist/claude",
    "skill/roadmap-delivery-skill",
)
TEXT_SUFFIXES = {
    "",
    ".cfg",
    ".ini",
    ".json",
    ".jsonl",
    ".ndjson",
    ".log",
    ".sh",
    ".fish",
    ".ksh",
    ".bash",
    ".zsh",
    ".ps1",
    ".env",
    ".conf",
    ".md",
    ".py",
    ".template",
    ".toml",
    ".txt",
    ".yaml",
    ".yml",
}
FORBIDDEN_BUNDLE_SEGMENTS = {"automation", "roadmaps", ".git", ".codex"}


@dataclass(frozen=True)
class PatternRule:
    code: str
    message: str
    pattern: re.Pattern[str]


PATTERN_RULES = (
    PatternRule(
        code="local_absolute_path",
        message="Release-bound content contains an unsanitized local absolute path.",
        pattern=re.compile(
            r"(?<![A-Za-z0-9_.-])(?<!\b[A-Za-z]:)/(?:Users|home)/[A-Za-z0-9._-]+/[^\s\"'`<>)]*"
        ),
    ),
    PatternRule(
        code="local_absolute_path",
        message="Release-bound content contains an unsanitized Windows user path.",
        pattern=re.compile(
            r"(?<![A-Za-z0-9_.-])(?i:[A-Z]:[\\/]+Users[\\/]+[A-Z0-9._ -]+[\\/]+)[^\s\"'`<>)]*"
        ),
    ),
    PatternRule(
        code="local_temp_path",
        message="Release-bound content contains an unsanitized local temporary path.",
        pattern=re.compile(r"(?<![A-Za-z0-9_.-])/(?:private/tmp|(?:private/)?var/folders)/[^\s\"'`<>)]*"),
    ),
    PatternRule(
        code="private_key",
        message="Release-bound content contains a private key marker.",
        pattern=re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    ),
    PatternRule(
        code="aws_access_key",
        message="Release-bound content contains a value shaped like an AWS access key.",
        pattern=re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ),
    PatternRule(
        code="github_token",
        message="Release-bound content contains a value shaped like a GitHub token.",
        pattern=re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}\b"),
    ),
    PatternRule(
        code="github_token",
        message="Release-bound content contains a value shaped like a GitHub fine-grained token.",
        pattern=re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b"),
    ),
    PatternRule(
        code="openai_api_key",
        message="Release-bound content contains a value shaped like an OpenAI API key.",
        pattern=re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    ),
    PatternRule(
        code="generic_secret_assignment",
        message="Release-bound content contains a long token assigned to a secret-like name.",
        pattern=re.compile(
            r"(?i)\b(?:[a-z0-9]+[_-])*(?:api[_-]?key|token|secret|password)[\"']?\s*[:=]\s*"
            r"[\"']?[A-Za-z0-9_./+=-]{24,}(?![A-Za-z0-9_./+=(-])"
        ),
    ),
)


# SHA-256 of each stripped source line. Only one exact assertion per named
# method is exempt. A changed line, adjacent value or copied match still fails.
FIXTURE = "tests/test_privacy_sanitization.py"
ASSERTIONS = {
    "test_scanner_detects_unsanitized_local_paths":
        ("local_absolute_path", "5871d7f6638e6a5aea635c487bce8b8bf15f69148c04d13fad48ea45216710fa"),
    "test_scanner_detects_obvious_secret_shapes":
        ("aws_access_key", "6c9b5e260f0655a19f4a1c278842b0ac38f773ce4a5038434399c9357d815497"),
}


def should_scan_text(path: str) -> bool:
    name = PurePosixPath(path)
    return (name.suffix.lower() in TEXT_SUFFIXES or name.name.startswith(".")
            or ".config" in name.parts)


def display_path(path: str) -> str:
    if (path.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", path)
            or not path.isprintable() or any(r.pattern.search(path) for r in PATTERN_RULES)):
        return "<redacted>"
    return path


class Scan:
    def __init__(self, exclude_fixture: bool = False):
        self.exclude_fixture = exclude_fixture
        self.findings = []
        self.errors = []
        self.files = Counter()
        self.hits = set()
        self.excluded = Counter()
        self.archive = None

    def finding(self, source, path, code, message, line=None):
        self.hits.add((source, self.archive, path))
        self.findings.append({
            "code": code, "severity": "error", "source": source, "path": display_path(path),
            "archive": self.archive, "line": line, "message": message, "match": "<redacted>",
        })

    def link(self, source, path):
        self.finding(source, path, "unsafe_symlink", "Link rejected without following its target.")

    def text(self, source, path, data):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return
        self.files[source] += 1
        fixture = self.exclude_fixture and path == FIXTURE and source != "bundle"
        method = None
        for number, line in enumerate(text.splitlines(), 1):
            if fixture and line.strip() and not line.startswith("        "):
                header = re.fullmatch(r"    def (test_\w+)\(self\):", line)
                method = header[1] if header else None
            for rule in PATTERN_RULES:
                for _ in rule.pattern.finditer(line):
                    if (fixture and method in ASSERTIONS and not self.excluded[method]
                            and ASSERTIONS[method] == (rule.code, hashlib.sha256(line.strip().encode()).hexdigest())):
                        self.excluded[method] += 1
                        continue
                    self.finding(source, path, rule.code, rule.message, number)

    def summary(self, source=None):
        hits = [f for f in self.findings if source is None or f["source"] == source]
        return {
            "files_scanned": self.files[source] if source else self.files.total(),
            "files_with_findings": sum(source is None or surface == source for surface, _, _ in self.hits),
            "findings_count": len(hits),
            "rule_counts": dict(Counter(f["code"] for f in hits)),
        }

    def report(self, surface, revision):
        sources = set(self.files) | {key for key, _, _ in self.hits}
        return {
            "schema_version": 1, "surface": surface, "revision": revision,
            "status": "failed" if self.findings or self.errors else "passed",
            **self.summary(), "sources": {key: self.summary(key) for key in sorted(sources)},
            "excluded_assertions": dict(self.excluded), "findings": self.findings, "errors": self.errors,
        }


def git(root, *args, data=None):
    return subprocess.run(["git", "-C", str(root), *args], input=data, capture_output=True, check=True).stdout


def scan_tracked(scan, root, revision):
    """Read Git blobs, never a modified, missing or linked worktree counterpart."""
    source = "revision" if revision else "index"
    scan.files[source] = 0
    if revision:
        revision = git(root, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()
        records = git(root, "ls-tree", "-rz", revision)
    else:
        records = git(root, "ls-files", "--stage", "-z")
    blobs = []
    for record in records.split(b"\0"):
        if not record:
            continue
        meta, raw = record.split(b"\t", 1)
        mode, middle, last = meta.split()
        path = os.fsdecode(raw)
        if not revision and last != b"0":
            raise ValueError("unmerged index")
        if mode == b"120000":
            scan.link(source, path)
        elif not mode.startswith(b"100"):
            scan.finding(source, path, "unsupported_entry", "Cannot inspect non-file Git entry.")
        elif should_scan_text(path):
            blobs.append((path, last if revision else middle))
    for offset in range(0, len(blobs), 32):
        batch = blobs[offset:offset + 32]
        payload = git(root, "cat-file", "--batch", data=b"".join(oid + b"\n" for _, oid in batch))
        pos = 0
        for path, oid in batch:
            end = payload.index(b"\n", pos)
            actual, kind, size = payload[pos:end].split()
            if actual != oid or kind != b"blob":
                raise ValueError("unexpected Git object")
            pos = end + 1
            scan.text(source, path, payload[pos:pos + int(size)])
            pos += int(size) + 1
    return revision


def scan_tree(scan, root, paths, *, working=False):
    # Check every component before descending, including explicitly named paths.
    classifications = {}
    if working and (root / ".git").exists():
        for key, flags in (
            ("tracked", ["--cached"]),
            ("untracked", ["--others", "--exclude-standard"]),
            ("ignored", ["--others", "--ignored", "--exclude-standard"]),
        ):
            scan.files[key] = 0
            for name in git(root, "ls-files", "-z", *flags).split(b"\0"):
                if name:
                    classifications[os.fsdecode(name)] = key

    seen = set()

    def visit(path):
        if path in seen:
            return
        seen.add(path)
        relative = path.relative_to(root).as_posix()
        source = classifications.get(relative, "working-tree") if working else "release-paths"
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            scan.link(source, relative)
        elif stat.S_ISDIR(mode):
            for child in sorted(path.iterdir()):
                if child.name != ".git" or child.is_symlink():
                    visit(child)
        elif not stat.S_ISREG(mode):
            scan.finding(source, relative, "unsupported_entry", "Special file rejected.")
        elif should_scan_text(relative):
            scan.text(source, relative, path.read_bytes())

    for raw in paths:
        rel = Path(raw)
        if rel.is_absolute() or ".." in rel.parts or ".git" in rel.parts:
            raise ValueError("invalid scan path")
        path = root
        for part in rel.parts:
            path /= part
            if path.is_symlink():
                break
        if path.is_symlink() or path.exists():
            visit(path)


def has_link(path: Path) -> bool:
    """Check from the filesystem root, including inputs outside the checkout."""
    for parent in reversed(path.absolute().parents):
        if not parent.is_symlink():
            continue
        # macOS exposes its standard temporary directories through these aliases.
        if (sys.platform == "darwin" and parent in (Path("/var"), Path("/tmp"))
                and parent.readlink() == Path("private") / parent.name):
            continue
        return True
    return path.is_symlink()


def scan_bundle(scan, path, number):
    source = "bundle"
    scan.files.setdefault(source, 0)
    if has_link(path):
        scan.link(source, f"archive-{number}")
        return
    if not path.is_file():
        raise ValueError("Expected an archive file")
    seen = set()
    with tarfile.open(path, "r:*") as archive:
        for member in archive:
            # Some tar readers preserve the directory marker. Remove only that
            # one slash, then check the same canonical name for safety and aliases.
            raw = member.name.removesuffix("/") if member.isdir() else member.name
            name = raw.replace("\\", "/")
            parts = PurePosixPath(name).parts
            if member.issym() or member.islnk():
                scan.link(source, name)
                continue
            if (name != raw or not name.isprintable() or ":" in name
                    or any(part in {"", ".", ".."} for part in name.split("/"))
                    or FORBIDDEN_BUNDLE_SEGMENTS.intersection(part.casefold() for part in parts)
                    or name.casefold() in seen):
                scan.finding(source, name, "forbidden_bundle_path", "Unsafe, duplicate or private archive member.")
            seen.add(name.casefold())
            if member.isdir():
                continue
            if not member.isfile():
                scan.finding(source, name, "unsupported_entry", "Special archive member rejected.")
            elif should_scan_text(name):
                with archive.extractfile(member) as stream:
                    scan.text(source, name, stream.read())


def scan_release(repo_root: Path, release_paths: Sequence[str], bundles: Sequence[str], *,
                 surface="release-paths", revision=None, exclude_fixture=False) -> dict[str, Any]:
    scan = Scan(exclude_fixture)
    resolved = None
    try:
        if has_link(repo_root):
            scan.link(surface, ".")
            return scan.report(surface, resolved)
        if not repo_root.is_dir():
            raise ValueError("missing root")
        if surface in ("working-tree", "tracked") and (repo_root / ".git").is_symlink():
            scan.link(surface, ".git")
            return scan.report(surface, resolved)
        if surface == "tracked":
            resolved = scan_tracked(scan, repo_root, revision)
        elif surface == "working-tree":
            scan_tree(scan, repo_root, ["."], working=True)
        elif surface == "release-paths":
            scan_tree(scan, repo_root, release_paths)
    except (OSError, ValueError, subprocess.CalledProcessError):
        scan.errors.append("Unable to scan selected repository surface.")
    for number, raw in enumerate(bundles, 1):
        scan.archive = number
        try:
            scan_bundle(scan, repo_root / raw, number)
        except (OSError, ValueError, tarfile.TarError, EOFError):
            scan.errors.append(f"Cannot read archive {number}.")
    return scan.report(surface, resolved)


def print_text(report):
    for key in ("status", "surface", "files_scanned", "files_with_findings", "findings_count"):
        print(f"{key}: {report[key]}")
    for code, count in sorted(report["rule_counts"].items()):
        print(f"- {code}: {count}")
    for error in report["errors"]:
        print(f"- {error}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--surface", choices=("release-paths", "tracked", "working-tree", "bundle"),
                        default="release-paths", help="Tracked scans index blobs by default. Working-tree includes ignored files.")
    parser.add_argument("--revision", help="Read a committed tree instead of the index with --surface tracked.")
    parser.add_argument("--release-path", action="append", dest="release_paths")
    parser.add_argument("--bundle", action="append", default=[], help="Tar archive, repeatable. Also supported alongside release paths.")
    parser.add_argument("--exclude-fixture", action="append", default=[],
                        help=f"Only the two exact synthetic assertions in {FIXTURE} may be excluded.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.exclude_fixture and (args.exclude_fixture != [FIXTURE] or args.surface == "bundle"):
        parser.error("only the documented synthetic assertions may be excluded")
    if args.surface == "bundle" and not args.bundle:
        parser.error("bundle surface requires --bundle")
    if args.revision is not None and (not args.revision or args.surface != "tracked"):
        parser.error("--revision requires a tracked scan and a revision")
    if args.release_paths and args.surface != "release-paths":
        parser.error("--release-path requires release-paths")
    root = Path(args.repo_root).expanduser().absolute()
    report = scan_release(root, args.release_paths or DEFAULT_RELEASE_PATHS, args.bundle,
                          surface=args.surface, revision=args.revision, exclude_fixture=bool(args.exclude_fixture))
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print_text(report)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())

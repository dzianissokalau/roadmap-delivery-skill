"""State file loading helpers."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
import re
from pathlib import Path
import tempfile
from typing import Any, Dict
import stat


class JsonObjectError(RuntimeError):
    """Raised when a JSON file cannot be read as an object."""


def review_body(text: str) -> str:
    """Exclude Markdown quotes, indented code and fenced examples from evidence."""
    lines = []
    fence = None
    for line in text.splitlines():
        if fence:
            if re.fullmatch(r" {0,3}" + fence[0] + "{" + str(len(fence)) + r",}\s*", line):
                fence = None
            continue
        marker = re.match(r"^ {0,3}(\x60{3,}|~{3,})", line)
        if marker:
            fence = marker.group(1)
        elif not line.lstrip().startswith(">") and not line.startswith(("    ", "\t")):
            lines.append(line)
    return "\n".join(lines)


def review_verdict(text: str) -> str | None:
    """Equivalent legacy declarations agree. Missing, malformed or mixed ones fail."""
    body = review_body(text)
    values = re.findall(r"(?im)^ {0,3}Verdict:[ \t]*(.*)$", body)
    headings = re.findall(r"(?im)^ {0,3}##[ \t]+Verdict[ \t]*$(?:\n[ \t]*)*([^\n]*)", body)
    values.extend(re.sub(r"(?i)^Verdict:[ \t]*", "", value) for value in headings)
    verdicts = {value.strip().lower() for value in values}
    if len(verdicts) != 1:
        return None
    verdict = verdicts.pop()
    return verdict if verdict in {"delivered", "needs-fix", "blocked"} else None


def valid_waiver(record: Any, scope: str) -> bool:
    if not (isinstance(record, dict) and record.get("scope") == scope
            and all(isinstance(record.get(k), str) and record[k].strip()
                    for k in ("actor", "waived_at", "reason"))):
        return False
    try:
        return datetime.fromisoformat(record["waived_at"]).tzinfo is not None
    except ValueError:
        return False


def review_provenance_valid(profile: str, record: dict, text: str) -> bool:
    """Only the verifier's independent receipt can establish reviewer origin."""
    origin = record.get("provenance")
    allowed = {"lite": ("self_review", "human_review"),
               "strict": ("separate_agent", "fresh_context_dispatched", "human_review", "human_waiver")}
    if not isinstance(profile, str) or origin not in allowed.get(profile, ()):
        return False
    body = review_body(text)
    labels = re.findall(r"(?im)^ {0,3}Provenance:[ \t]*(.*)$", body)
    if not labels:  # Legacy reviews used the context field for the token.
        labels = re.findall(r"(?im)^ {0,3}Reviewer context:[ \t]*(.*)$", body)
    if not labels or any(label.strip() not in (origin, f"`{origin}`") for label in labels):
        return False
    if origin == "self_review":
        return True
    receipt = record.get("attestation")
    if not (isinstance(receipt, dict) and receipt.get("provenance") == origin
            and all(isinstance(record.get(k), str) and record[k] and receipt.get(k) == record[k]
                    for k in ("sha256", "phase", "run_id", "candidate_digest", "contract_digest"))
            and isinstance(receipt.get("actor"), str) and receipt["actor"].strip()):
        return False
    if origin in ("human_review", "human_waiver"):
        return receipt.get("source") == "operator" and (
            origin != "human_waiver" or valid_waiver(receipt, record["phase"]))
    return (receipt.get("source") == "dispatcher" and isinstance(receipt.get("executor"), str)
            and bool(receipt["executor"].strip()) and receipt["executor"] != receipt["actor"]
            and isinstance(receipt.get("dispatch_id"), str) and bool(receipt["dispatch_id"].strip()))


def digest_matches(root: Path, path: Any, digest: Any) -> bool:
    if not isinstance(path, str) or not isinstance(digest, str):
        return False
    try:
        file = root / path
        return (file.is_file() and not file.is_symlink() and file.resolve().is_relative_to(root.resolve())
                and hashlib.sha256(file.read_bytes()).hexdigest() == digest)
    except (OSError, ValueError, RuntimeError):
        return False


def verification_passed(root: Path, record: Any, *, final: bool = False) -> bool:
    """Require concrete passing commands and, at closeout, a local output file.

    Legacy terminal records may supply the output alone. An explicit list of
    checks, even on those records, must never be empty or contradictory.
    """
    if not isinstance(record, dict) or record.get("status") != "passed":
        return False
    if final or "output_file" in record:
        output = record.get("output_file")
        if not isinstance(output, str) or not output.strip():
            return False
        try:
            path = root / output
            if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
                return False
        except (OSError, ValueError, RuntimeError):
            return False
    if final and "checks" not in record:
        return True
    checks = record.get("checks")
    if not isinstance(checks, list) or not checks:
        return False
    for check in checks:
        if (not isinstance(check, dict) or check.get("status") != "passed"
                or not isinstance(check.get("command"), str) or not check["command"].strip()
                or type(check.get("exit_code")) is not int or check["exit_code"] != 0):
            return False
        pair = (check.get("log_path"), check.get("log_sha256"))
        # Older finalization manifests recorded the same evidence as log/sha256.
        if final and ("log" in check or "sha256" in check):
            legacy = (check.get("log"), check.get("sha256"))
            if ("log_path" in check or "log_sha256" in check) and legacy != pair:
                return False
            pair = legacy
        if not digest_matches(root, *pair):
            return False
    return True


def load_json_object(path: Path) -> Dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as fh:
            value = json.load(fh)
    except json.JSONDecodeError as exc:
        raise JsonObjectError(f"Invalid JSON in {path}: {exc}") from exc
    except OSError as exc:
        raise JsonObjectError(f"Cannot read {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise JsonObjectError(f"JSON root is not an object: {path}")
    return value


def atomic_write_text(path: Path, text: str) -> None:
    """Replace a complete fsynced file, preserving existing permissions."""
    temporary = None
    try:
        mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix="." + path.name, delete=False) as fh:
            temporary = Path(fh.name)
            fh.write(text)
            fh.flush()
            os.fchmod(fh.fileno(), mode)
            os.fsync(fh.fileno())
        os.replace(str(temporary), str(path))
        directory = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as exc:
        raise JsonObjectError(f"Cannot write {path}: {exc}") from exc
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def write_json_object(path: Path, value: Dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(value, indent=2, sort_keys=False) + "\n")

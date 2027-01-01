"""Narrow runner updates and durable, resumable terminal reconciliation.

Host adapters provide acknowledged readback and an idempotent status-only
operation. Local TOML is never assumed to be a scheduler's source of truth.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Dict, Optional, Protocol

from .state import (JsonObjectError, atomic_write_text, digest_matches, load_json_object,
                    review_verdict, valid_waiver, verification_passed, write_json_object)
from .toml import TomlError, dump_toml, parse_minimal_toml, parse_toml


AUTOMATIONS_DIR_ENV = "AUTONOMOUS_ROADMAP_AUTOMATIONS_DIR"
# This transport timestamp is set by the host, not a runner setting.
TRANSPORT_FIELDS = {"updated_at"}


class AutomationConfigError(RuntimeError):
    """Raised when a saved automation config cannot be read or updated."""


class RunnerError(AutomationConfigError):
    def __init__(self, code: str, message: str, *, transient: bool = False):
        super().__init__(message)
        self.code = code
        self.transient = transient


class RunnerAdapter(Protocol):
    """Readback must be authoritative; updates must compare the revision.

    Reusing request_id must be idempotent. An update acknowledgement by itself
    is never evidence of PAUSED. Full-payload adapters preserve unknown fields.
    A transient_failure rejection from pause_status_only asserts non-execution.
    Report uncertain transport failures as OSError so they cannot grant a retry.
    """
    def readback(self, automation_id: str) -> Dict[str, Any]: ...
    def pause_status_only(self, request: Dict[str, Any]) -> None: ...


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def automations_dir(path: Optional[Path] = None) -> Path:
    if path is not None:
        return path.expanduser()
    override = os.environ.get(AUTOMATIONS_DIR_ENV) or os.environ.get("ROADMAP_DELIVERY_AUTOMATIONS_DIR")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    return (Path(override) if override else home / "automations").expanduser()


def automation_config_path(automation_id: str, *, root: Optional[Path] = None) -> Path:
    if not automation_id or automation_id in {".", ".."} or any(c in automation_id for c in ("/", "\\", "\x00")):
        raise AutomationConfigError("Automation id must be a single directory name.")
    return automations_dir(root) / automation_id / "automation.toml"


def read_automation_config(path: Path) -> Dict[str, Any]:
    try:
        return parse_minimal_toml(path)
    except (OSError, TomlError) as exc:
        raise AutomationConfigError(f"Cannot read automation config {path}: {exc}") from exc


def _replace_status(text: str, status: str) -> str:
    data = parse_toml(text)
    if data.get("status") not in {"ACTIVE", "PAUSED"} or status != "PAUSED":
        raise AutomationConfigError("A known top-level status and a PAUSED target are required.")
    return dump_toml({**data, "status": status})


def config_revision(config: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True, default=lambda value: {"$type": type(value).__name__, "value": str(value)}, ensure_ascii=False).encode()).hexdigest()


def runner_snapshot(config: Dict[str, Any], *, source: str, authoritative: bool = True,
                    revision: Optional[str] = None, evidence_kind: Optional[str] = None) -> Dict[str, Any]:
    """Never upgrade a locally computed config digest to a host pause receipt."""
    if evidence_kind is None:
        return {"config": deepcopy(config), "revision": revision or config_revision(config),
                "source": source, "scheduler_authoritative": authoritative}
    return {"config": deepcopy(config), "revision": revision, "source": source,
            "evidence_kind": evidence_kind,
            "scheduler_authoritative": authoritative and evidence_kind == "confirmed_by_host" and bool(revision)}


def validate_runner_snapshot(snapshot: Dict[str, Any], expected: Dict[str, Any]) -> Dict[str, Any]:
    if (not isinstance(snapshot, dict) or not isinstance(snapshot.get("config"), dict)
            or snapshot.get("scheduler_authoritative") is not True
            or not isinstance(snapshot.get("source"), str) or not snapshot["source"].strip()
            or not isinstance(snapshot.get("revision"), str) or not snapshot["revision"].strip()):
        raise RunnerError("unsupported", "Authoritative runner readback with a revision is required.")
    config = snapshot["config"]
    if snapshot.get("evidence_kind") not in (None, "confirmed_by_host"):
        raise RunnerError("unsupported", "Operator or local evidence is not scheduler proof.")
    if (not isinstance(expected, dict) or not expected.get("id")
            or config.get("id") != expected["id"]
            or any(config.get(key) != value for key, value in expected.items())):
        raise RunnerError("identity_mismatch", "Runner identity/scope differs from the selected automation.")
    if config.get("status") not in ("ACTIVE", "PAUSED"):
        raise RunnerError("readback_unknown", "Runner has no recognized ACTIVE/PAUSED status.")
    return deepcopy(config)


def _pause_readback(snapshot: Dict[str, Any], expected: Dict[str, Any]) -> Dict[str, Any]:
    config = validate_runner_snapshot(snapshot, expected)
    # Legacy ACTIVE snapshots can still request a safety pause, never prove it.
    if config["status"] == "PAUSED" and snapshot.get("evidence_kind") != "confirmed_by_host":
        raise RunnerError("unsupported", "Obtain fresh confirmed_by_host readback; do not relabel legacy or operator evidence.")
    return config


def _settings(config: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in config.items() if key not in TRANSPORT_FIELDS | {"status"}}


def retarget_settings_digest(config: Dict[str, Any]) -> str:
    """Pin every setting except the two model fields and host timestamp."""
    return config_revision({k: v for k, v in config.items()
                            if k not in TRANSPORT_FIELDS | {"model", "reasoning_effort"}})


def binding_fingerprints(config: dict) -> dict:
    """Derive all pins from the same verified observation, never a proposed update."""
    return {"binding_sha256": config_revision(config),
            "settings_sha256": config_revision(_settings(config)),
            "retarget_settings_sha256": retarget_settings_digest(config),
            "prompt_sha256": hashlib.sha256(config["prompt"].encode()).hexdigest()}


def prepare_pause_request(snapshot: Dict[str, Any], expected: Dict[str, Any], request_id: str) -> Dict[str, Any]:
    config = _pause_readback(snapshot, expected)
    if not isinstance(request_id, str) or not request_id:
        raise RunnerError("invalid_input", "A durable request id is required.")
    return {"schema_version": 1, "operation": "pause_status_only", "runner_id": config["id"],
            "request_id": request_id, "expected_revision": snapshot["revision"], "observed_status": config["status"],
            "preserve_non_status_settings": True,
            "settings_sha256": config_revision(_settings(config)),
            "payload": {**config, "status": "PAUSED"},
            "required_tool": "host supported status update followed by authoritative readback"}


def validate_pause_request(request: Dict[str, Any], runner_id: str, request_id: Optional[str] = None) -> None:
    """Bind the full outgoing payload before any adapter can execute it."""
    if (not isinstance(request, dict) or request.get("schema_version") != 1
            or request.get("operation") != "pause_status_only"
            or request.get("runner_id") != runner_id
            or not isinstance(request.get("request_id"), str) or not request["request_id"]
            or (request_id is not None and request["request_id"] != request_id)
            or not isinstance(request.get("expected_revision"), str) or not request["expected_revision"]
            or request.get("preserve_non_status_settings") is not True
            or not isinstance(request.get("payload"), dict)
            or request["payload"].get("id") != runner_id or request["payload"].get("status") != "PAUSED"
            or config_revision(_settings(request["payload"])) != request.get("settings_sha256")):
        raise RunnerError("invalid_request", "Stored pause request/payload does not match its identity and settings binding.")


def verify_pause_receipt(snapshot: Dict[str, Any], expected: Dict[str, Any], request: Dict[str, Any]) -> Dict[str, Any]:
    validate_pause_request(request, expected["id"])
    config = _pause_readback(snapshot, expected)
    if config_revision(_settings(config)) != request["settings_sha256"]:
        raise RunnerError("settings_changed", "Runner settings changed across the status-only update; reconcile before continuing.")
    if config["status"] != "PAUSED":
        raise RunnerError("pause_unconfirmed", "Pause request did not read back PAUSED.", transient=True)
    if request.get("observed_status") == "ACTIVE" and request["expected_revision"] == snapshot["revision"]:
        raise RunnerError("stale_revision", "PAUSED cannot reuse the original ACTIVE revision.")
    return {"status": "paused", "paused": True, "readback_status": "PAUSED",
            "runner_id": config["id"], "request_id": request["request_id"],
            "observed_revision": snapshot["revision"], "source": snapshot["source"],
            "scheduler_authoritative": True, "evidence_kind": snapshot["evidence_kind"],
            "settings_sha256": request["settings_sha256"]}


class FileRunnerAdapter:
    """Opt-in backend only for hosts documenting this file as authoritative.

    The contract string is an operator-supplied host capability reference, not
    proof that Codex reads config changes as live scheduler acknowledgements.
    Atomic updates and advisory locks require cooperating writers. A final
    byte revision check rejects changes made since the observed snapshot.
    """
    def __init__(self, root: Path, *, host_contract: Optional[str] = None):
        self.root = root
        self.host_contract = host_contract

    def _path(self, automation_id: str) -> Path:
        if not self.host_contract:
            raise RunnerError("unsupported", "File backend requires a documented authoritative host contract; use the host tool.")
        path = automation_config_path(automation_id, root=self.root)
        if path.is_symlink() or path.parent.is_symlink():
            raise RunnerError("unsafe_path", "Runner config must not be a symlink.")
        return path

    def readback(self, automation_id: str) -> Dict[str, Any]:
        path = self._path(automation_id)
        try:
            raw = path.read_bytes()
            config = parse_toml(raw.decode("utf-8"))
        except (OSError, ValueError) as exc:
            raise RunnerError("read_failed", str(exc)) from exc
        return runner_snapshot(config, source=self.host_contract, evidence_kind="confirmed_by_host",
                               revision=hashlib.sha256(raw).hexdigest())

    def pause_status_only(self, request: Dict[str, Any]) -> None:
        validate_pause_request(request, request.get("runner_id"))
        path = self._path(request["runner_id"])
        from .progress import _recording_lock
        with _recording_lock(path):
            current = self.readback(request["runner_id"])
            if current["revision"] != request["expected_revision"]:
                # A replay may find the prior update already persisted.
                if current["config"].get("status") != "PAUSED":
                    raise RunnerError("stale_revision", "Runner changed since observed revision.")
                verify_pause_receipt(current, {"id": request["runner_id"]}, request)
                return
            if config_revision(_settings(current["config"])) != request["settings_sha256"]:
                raise RunnerError("settings_changed", "Request does not match the observed runner settings.")
            if path.stat().st_mode & 0o222 == 0 or path.parent.stat().st_mode & 0o222 == 0:
                raise RunnerError("write_failed", "Runner configuration is read-only.")
            candidate = _replace_status(path.read_text(encoding="utf-8"), "PAUSED")
            if parse_toml(candidate) != {**current["config"], "status": "PAUSED"}:
                raise RunnerError("invalid_candidate", "Candidate changed unrelated configuration values.")
            if hashlib.sha256(path.read_bytes()).hexdigest() != current["revision"]:
                raise RunnerError("stale_revision", "Runner changed before replacement.")
            try:
                atomic_write_text(path, candidate)
            except JsonObjectError as exc:
                raise RunnerError("write_failed", str(exc)) from exc


def pause_saved_automation(automation_id: Optional[str], *, root: Optional[Path] = None,
                           timestamp: Optional[str] = None, reason: Optional[str] = None,
                           host_contract: Optional[str] = None,
                           adapter: Optional[RunnerAdapter] = None,
                           expected: Optional[Dict[str, Any]] = None,
                           expected_revision: Optional[str] = None,
                           request_id: str = "status-only-pause") -> Dict[str, Any]:
    """Compatibility entrypoint. File mutation requires an explicit host contract.

    The caller owns authorization; terminal workflows use resume_terminal_closeout
    to resolve policy and durably record intent before invoking an effect.
    """
    result = {"automation_id": automation_id, "attempted": False, "paused": False,
              "status": "missing_automation_id", "paused_at": timestamp or utc_now(), "reason": reason}
    if not automation_id:
        return result
    backend = adapter or FileRunnerAdapter(automations_dir(root), host_contract=host_contract)
    expected = expected or {"id": automation_id}
    try:
        if expected.get("id") != automation_id:
            raise RunnerError("identity_mismatch", "Expected runner differs from selected automation id.")
        initial = backend.readback(automation_id)
        config = _pause_readback(initial, expected)
        if expected_revision is not None and initial["revision"] != expected_revision:
            raise RunnerError("stale_revision", "Observed runner revision changed before pause.")
        result["previous_status"] = config["status"]
        request = prepare_pause_request(initial, expected, request_id)
        if config["status"] != "PAUSED":
            result["attempted"] = True
            if not callable(getattr(backend, "pause_status_only", None)):
                raise RunnerError("unsupported", "Adapter has no supported status-only update operation.")
            backend.pause_status_only(request)
        receipt = verify_pause_receipt(backend.readback(automation_id), expected, request)
        result.update(receipt)
        if not result["attempted"]:
            result["status"] = "already_paused"
    except RunnerError as exc:
        result.update(status=exc.code, reason=str(exc))
    except (OSError, AutomationConfigError, JsonObjectError) as exc:
        result.update(status="update_failed", reason=str(exc))
    return result


def automation_id_from_state(state: Dict[str, Any]) -> Optional[str]:
    automation = state.get("automation")
    if isinstance(automation, dict) and automation.get("id"):
        return str(automation["id"])
    return str(state["automation_id"]) if state.get("automation_id") else None


def inspection_runner(state: Dict[str, Any], requested: Optional[str], context: str) -> Optional[str]:
    """Never discover a runner by slug for an explicitly owned project."""
    from .control import runner_binding
    binding = runner_binding(state)
    if context == "ci" or binding in ("pending_setup", "ambiguous"):
        return None
    if binding == "manual" and ("runner_binding" in state or not requested):
        return None
    if "runner_binding" in state:
        saved = automation_id_from_state(state)
        if requested and requested != saved:
            raise RunnerError("identity_mismatch", "Requested runner differs from this project's binding.")
        requested = saved
    if requested:
        try:
            automation_config_path(requested)
        except AutomationConfigError as exc:
            raise RunnerError("invalid_automation_id", str(exc)) from exc
    return requested


def host_observation(config: Dict[str, Any], snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Record observation provenance without persisting the scheduler payload."""
    if not config:
        return {"status": "unavailable", "source": None, "observed_at": utc_now(),
                "revision": None, "authoritative": False}
    status = config.get("status")
    return {"status": status if status in ("ACTIVE", "PAUSED") else "unknown",
            "source": snapshot["source"] if snapshot else "local_config",
            "observed_at": utc_now(),
            "revision": snapshot["revision"] if snapshot else config_revision(config),
            "authoritative": bool(snapshot and snapshot.get("scheduler_authoritative") is True
                                  and snapshot.get("evidence_kind") == "confirmed_by_host")}


def bind_runner(repo_root: Path, slug: str, automation_id: str, project_id: str,
                snapshot_path: Path, expected_revision: str, *,
                previous_revision: Optional[str] = None,
                host_capabilities: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Associate local intent with one host observation. Never provision or edit a host."""
    from .approval import read_approval_policy
    from .control import runner_binding
    from .paths import slug_forms, state_candidates
    from .policy import (has_blocked_remediation_guard, has_hard_stop_guard,
                         has_state_resolved_roadmap_guard, reasoning_effort_exceeds)
    from .progress import _load_recording, _recording_lock
    from .migrations import activation_issue, apply_activation, finish_activation
    from .validation import load_schema, validate_approval_policy_state, validate_json_schema, validate_model_policy

    root = repo_root.resolve()
    if not slug or Path(slug).name != slug or slug == ".." or not project_id.strip():
        raise RunnerError("invalid_scope", "Supply one roadmap slug and a trusted project ID.")
    paths = [p for p in state_candidates(root, slug_forms(slug)) if p.is_file()]
    if len(paths) != 1 or paths[0].resolve() != paths[0]:
        raise RunnerError("ambiguous_state", "Select exactly one local, non-symlinked state file.")
    path = paths[0]
    state = load_json_object(path)
    binding = runner_binding(state)
    if binding == "ambiguous" or "runner_binding" not in state:
        raise RunnerError("ambiguous_binding", "Resolve legacy runner ownership explicitly before binding.")
    if binding not in ("pending_setup", "bound_scheduled"):
        raise RunnerError("manual_binding", "Only a scheduled setup can bind a runner.")
    errors, warnings = [], []
    schema, _ = load_schema(root, "delivery_state", errors, warnings)
    if errors or not schema or validate_json_schema(state, schema):
        raise RunnerError("invalid_state", "Resolve invalid setup state before binding.")
    if slug_forms(state.get("roadmap_slug"))["dash"] != slug_forms(slug)["dash"]:
        raise RunnerError("identity_mismatch", "The state belongs to a different roadmap.")
    automation_config_path(automation_id)
    intent = state["automation"]
    if (automation_id != intent.get("id") or intent.get("cwd") != str(root)
            or intent.get("project_id") not in (None, project_id) or not intent.get("execution_environment")):
        raise RunnerError("identity_mismatch", "Runner, project, or repository differs from setup.")
    snapshot = load_json_object(snapshot_path)
    expected = {"id": automation_id, "target": {"type": "project", "project_id": project_id},
                "execution_environment": intent["execution_environment"], "cwds": [str(root)]}
    config = validate_runner_snapshot(snapshot, expected)
    if snapshot.get("evidence_kind") != "confirmed_by_host":
        raise RunnerError("unsupported", "Supply a fresh confirmed_by_host observation.")
    if snapshot["revision"] != expected_revision:
        raise RunnerError("stale_revision", "The observed revision differs from the expected host revision.")
    prompt = config.get("prompt")
    if (not isinstance(prompt, str) or str(path.relative_to(root)) not in prompt
            or not has_state_resolved_roadmap_guard(prompt) or not has_hard_stop_guard(prompt)
            or not has_blocked_remediation_guard(prompt)
            or hashlib.sha256(prompt.encode()).hexdigest() != intent.get("prompt_sha256")):
        raise RunnerError("runner_prompt_mismatch", "Supply the setup prompt with the original path and guards.")
    policy_path = path.parent / "phase_model_policy.json"
    approval_path = path.parent / "approval_policy.json"
    if (root / (state.get("approval_policy_path") or "") != approval_path
            or policy_path.is_symlink() or approval_path.is_symlink()):
        raise RunnerError("invalid_policy", "Use the local setup policies for this roadmap.")
    approval = read_approval_policy(root, path, state)
    validate_approval_policy_state(state, approval, path, errors, warnings)
    if errors or not approval["execution_valid"] or not approval["present"]:
        raise RunnerError("invalid_policy", "Verify the local approval policy against setup.")
    if "write_state_log_review_artifacts" not in approval["approved_operations"]:
        raise RunnerError("permission_required", "Binding requires permission to write local state.")
    model_policy = load_json_object(policy_path)
    model_schema, _ = load_schema(root, "phase_model_policy", errors, warnings)
    checked = validate_model_policy(policy_path, state, config, errors, warnings, model_schema, host_capabilities)
    resolution = checked.get("target_resolution", {})
    if (errors or resolution.get("status") != "resolved" or not checked["reasoning_satisfied"]
            or not config.get("model") or not config.get("reasoning_effort")
            or config["model"] != checked["required_model"]
            or reasoning_effort_exceeds(config.get("reasoning_effort"), resolution.get("reasoning_cap"))):
        raise RunnerError(errors[0]["code"] if errors else "runner_model_bounds",
                          "Verify the phase policy and the observed model, effort floor and cap.")
    observation = host_observation(config, snapshot)
    pins = binding_fingerprints(config)
    pending = path.parent / "activation_pending.json"
    prior = state.get("observed_host_status") or {}
    if binding == "bound_scheduled":
        if prior.get("revision") == expected_revision and intent.get("binding_sha256") == pins["binding_sha256"]:
            with _recording_lock(path):
                if load_json_object(path) != state or load_json_object(snapshot_path) != snapshot:
                    raise RunnerError("stale_revision", "Binding changed during readback.")
                if pending.exists():
                    finish_activation(root, path, pending)
                issue = activation_issue(root, path, state)
                if issue and not _closeout_context(state):
                    raise RunnerError("activation_conflict", issue)
            return {"status": "already_bound", "runner_binding": binding, "changed": False,
                    "observed_host_status": prior}
        if (not previous_revision or prior.get("revision") != previous_revision
                or previous_revision == expected_revision or prior.get("status") != "PAUSED"
                or intent.get("status") != "PAUSED" or state.get("configured_automation_status") != "PAUSED"
                or config["status"] != "ACTIVE"
                or (intent.get("settings_sha256") != pins["settings_sha256"]
                    and intent.get("binding_sha256") != config_revision({**config, "status": "PAUSED"}))):
            raise RunnerError("stale_revision", "Already bound. Reconcile changed host settings separately.")
    elif previous_revision:
        raise RunnerError("stale_revision", "Pending setup has no previous host revision.")
    if _closeout_context(state) or state.get("active_run") or state.get("terminal_closeout"):
        raise RunnerError("binding_locked", "Preserve the active attempt or terminal intent.")
    if not pending.exists():
        issue = activation_issue(root, path, state)
        if issue:
            raise RunnerError("activation_conflict", issue)
    candidate = deepcopy(state)
    stamp = observation["observed_at"]
    candidate.update(runner_binding="bound_scheduled", observed_host_status=observation,
                     configured_automation_status=config["status"], configured_automation_model=config["model"],
                     configured_automation_reasoning_effort=config["reasoning_effort"],
                     configured_execution_environment=config["execution_environment"], updated_at=stamp)
    candidate["automation"].update(kind="cron", project_id=project_id, status=config["status"],
                                   readback_at=stamp, **pins)
    with _recording_lock(path):
        if (load_json_object(path) != state or load_json_object(snapshot_path) != snapshot
                or read_approval_policy(root, path, state) != approval
                or load_json_object(policy_path) != model_policy
                or [p for p in state_candidates(root, slug_forms(slug)) if p.is_file()] != paths):
            raise RunnerError("stale_revision", "State, policy or readback changed before binding.")
        recovered, _ = _load_recording(path)
        if (recovered["progress_accounting"]["revision"]
                != (state.get("progress_accounting") or {}).get("revision", 0)):
            raise RunnerError("binding_locked", "Recover the unfinished progress journal before activation.")
        if config["status"] == "ACTIVE":
            if "edit_phase_owned_files" not in approval["approved_operations"]:
                raise RunnerError("permission_required", "Activation requires permission to align the roadmap.")
            apply_activation(root, path, state, candidate, schema, pending)
        else:
            if pending.exists():
                raise RunnerError("activation_pending", "Recover the outstanding activation first.")
            if validate_json_schema(candidate, schema):
                raise RunnerError("invalid_state", "Binding cannot be represented by this state schema.")
            write_json_object(path, candidate)
    return {"status": "activated" if previous_revision else "bound",
            "runner_binding": "bound_scheduled", "changed": True,
            "observed_host_status": observation}


def _closeout_context(state: Dict[str, Any]) -> Optional[str]:
    from .control import scope_complete
    if scope_complete(state):
        return "completion"
    count, threshold = state.get("stalled_run_count", 0), state.get("max_stalled_runs", 2)
    if type(count) is not int or type(threshold) is not int or count < 0 or threshold < 1:
        raise RunnerError("invalid_input", "Malformed consecutive-run counters.")
    return "stall" if count >= threshold else None


def _prepare_packet(root: Path, directory: Path, state: dict) -> None:
    """A deterministic, separate handoff. Never replace an authored review."""
    packet = directory / "reviews" / "final-deep-review-prompt.md"
    if packet.resolve() != packet:
        raise RunnerError("unsafe_path", "Reconcile the final review packet path.")
    lines = ["# Independent roadmap review", "", f"Roadmap slug: {state['roadmap_slug']}",
             f"Candidate: {state['candidate_digest']}", f"Contract: {state['contract_digest']}", "",
             "Independently assess every acceptance criterion against the current candidate.",
             "Check the state, run journal, delivery log, phase reviews and verification outputs.",
             "Report branch and worktree risks, missing checks, unresolved findings and exceptions.",
             "Give a separate verdict on whether human merge review can begin.",
             "No promotion or publication is authorized.", "", "## Phase evidence", ""]
    lines.extend(f"- {r['phase']} ({r['run_id']}) \u2014 {r['file']}" for r in state["phase_reviews"])
    lines.extend(f"- {c['command']} \u2014 {c['log_path']}" for c in state["last_verification"]["checks"])
    content = "\n".join(lines) + "\n"
    if not packet.exists():
        atomic_write_text(packet, content)
    if packet.read_text(encoding="utf-8") != content:
        raise RunnerError("packet_conflict", "Preserve the existing packet and reconcile its candidate.")
    state.update(all_phases_complete=True, final_deep_review_prompt_prepared=True,
                 final_deep_review_prompt_file=str(packet.relative_to(root)),
                 final_deep_review_prompt_sha256=hashlib.sha256(content.encode()).hexdigest(),
                 final_deep_review_status="prompt-prepared")


def _finish_handoff(root: Path, path: Path, state: dict) -> None:
    """After alert and disposition, resume only the original lifecycle move."""
    old = root / state["accepted_roadmap"]
    new = old.with_name(re.sub(r"^(not_started|in_progress)_", "delivered_", old.name))
    pointers = path.parent / "review_fix_state.json"
    guide = path.parent / "automation_guide.md"
    if any(p.resolve() != p or not p.is_relative_to(root) for p in (old, new, pointers, guide)):
        raise RunnerError("unsafe_path", "Reconcile lifecycle paths without symlinks.")
    if new != old and old.exists() and new.exists() and not old.samefile(new):
        raise RunnerError("lifecycle_conflict", "Preserve both roadmap files and reconcile the destination.")
    if not state.get("handoff_recorded"):
        source = old if old.exists() else new
        original = source.read_text(encoding="utf-8")
        header, marker, rest = original.partition("\n## ")
        header = re.sub(r"^Status: .*?$", "Status: Delivered", header, count=1, flags=re.M)
        header = re.sub(r"^Current phase: .*?$", "Current phase: finalization", header, count=1, flags=re.M)
        header = re.sub(r"^Next action: .*?$", "Next action: Check terminal evidence and independent review.",
                        header, count=1, flags=re.M)
        if new != old and old.exists():
            if not new.exists():
                os.link(old, new)
            old.unlink()
        if header + marker + rest != original:
            atomic_write_text(new, header + marker + rest)
    roadmap = str(new.relative_to(root))
    if guide.exists() and not state.get("handoff_recorded"):
        prior = guide.read_text(encoding="utf-8")
        updated = prior.replace(state["accepted_roadmap"], roadmap)
        updated = re.sub(r"^Status: .*?$", "Status: Finalization", updated, count=1, flags=re.M)
        updated = re.sub(r"^Current phase: .*?$", "Current phase: finalization", updated, count=1, flags=re.M)
        if prior != updated:
            atomic_write_text(guide, updated)
    if pointers.exists():
        review = load_json_object(pointers)
        if not state.get("handoff_recorded") or review.get("status") != state["status"]:
            review.update(roadmap=roadmap, current_phase="finalization", status=state["status"],
                          last_review_file=state["last_review"]["file"], last_verdict="delivered",
                          last_delivered_phase=state["last_delivered_phase"], updated_at=state["updated_at"])
            write_json_object(pointers, review)
    state["roadmap"] = roadmap
    state["handoff_recorded"] = True
    write_json_object(path, state)


def _terminal_evidence(repo_root: Path, state: Dict[str, Any]) -> Dict[str, Any]:
    diagnostics = []
    def exists(value: Any) -> bool:
        try:
            return (isinstance(value, str) and bool(value) and not (repo_root / value).is_symlink()
                    and (repo_root / value).resolve().is_relative_to(repo_root.resolve()) and (repo_root / value).is_file())
        except (OSError, RuntimeError, ValueError) as exc:
            diagnostics.append(f"Cannot inspect final evidence {value}: {exc}")
            return False
    verification, review = state.get("last_verification"), state.get("last_review")
    verification = verification if isinstance(verification, dict) else {}
    review = review if isinstance(review, dict) else {}
    review_file = repo_root / review["file"] if exists(review.get("file")) else None
    review_delivered = False
    if review_file is not None:
        try:
            review_delivered = review_verdict(review_file.read_text(encoding="utf-8")) == "delivered"
            if not review_delivered:
                diagnostics.append("Final review must contain one unambiguous delivered verdict.")
        except (OSError, UnicodeError) as exc:
            diagnostics.append(f"Cannot read final review {review_file}: {exc}")
    if state.get("delivery_profile"):
        from .validation import verified_review
        review_delivered = (review_delivered and verified_review(repo_root, state, review)
                            and review.get("phase") == state.get("last_delivered_phase"))
    prompt = state.get("final_deep_review_prompt_file")
    packet = False
    if state.get("final_deep_review_prompt_prepared") is True and exists(prompt):
        try:
            file = repo_root / prompt
            content = file.read_text(encoding="utf-8")
            packet = (bool(content.strip()) and not review_verdict(content)
                      and (not review_file or not file.samefile(review_file))
                      and ("final_deep_review_prompt_sha256" not in state
                           or digest_matches(repo_root, prompt, state["final_deep_review_prompt_sha256"])))
        except (OSError, UnicodeError, ValueError):
            diagnostics.append("Cannot verify the distinct independent review packet.")
    waiver = state.get("final_deep_review_waiver")
    waived = (state.get("final_deep_review_status") == "waived-by-human" and valid_waiver(waiver, "finalization")
              and waiver.get("candidate_digest") == state.get("candidate_digest"))
    candidate = state.get("candidate_files")
    current = True
    if state.get("implementation_status") == "all_phases_accepted":
        current = (isinstance(candidate, dict) and bool(candidate)
                   and config_revision(candidate) == state.get("candidate_digest") == verification.get("candidate_digest")
                   and all(digest_matches(repo_root, name, digest) for name, digest in candidate.items()))
        if state.get("accepted_roadmap"):
            from .validation import verified_review
            reviews = state.get("phase_reviews")
            review_delivered = bool(review_delivered and isinstance(reviews, list) and reviews
                                    and reviews[-1] == review
                                    and all(isinstance(r, dict) and verified_review(repo_root, state, r) for r in reviews))
            try:
                road = repo_root / state["roadmap"]
                if not road.exists() and not state.get("handoff_recorded"):
                    road = road.with_name(re.sub(r"^(not_started|in_progress)_", "delivered_", road.name))
                if not exists(str(road)):
                    raise ValueError("Missing accepted roadmap.")
                source = road.read_text(encoding="utf-8")
                contract = source[source.index("## " + reviews[0]["phase"]):]
                current = current and hashlib.sha256(contract.encode()).hexdigest() == state["contract_digest"]
            except (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError):
                current = False
        if not current:
            diagnostics.append("Accepted candidate changed. Reverify before any completion or promotion claim.")
    return {"diagnostics": diagnostics,
            "final_verification_passed": current and verification_passed(repo_root, verification, final=True),
            "delivered_review": review.get("verdict") == "delivered" and review_delivered,
            "final_deep_review_prompt_present": packet, "human_waiver_recorded": waived}


def _validate_closeout(closeout: Dict[str, Any], intent_id: str, context: str, runner_id: Optional[str]) -> None:
    if (not isinstance(closeout, dict) or closeout.get("schema_version") != 1
            or closeout.get("intent_id") != intent_id or closeout.get("context") != context
            or closeout.get("runner_id") != runner_id
            or type(closeout.get("attempts")) is not int or closeout["attempts"] < 0
            or type(closeout.get("max_attempts")) is not int or not 1 <= closeout["max_attempts"] <= 3
            or closeout["attempts"] > closeout["max_attempts"]
            or not isinstance(closeout.get("created_at"), str)
            or not isinstance(closeout.get("status"), str)
            or "receipt" not in closeout or "request" not in closeout):
        raise RunnerError("invalid_journal", "Terminal intent counters/identity are malformed; preserve and reconcile it.")
    if closeout["request"] is not None:
        validate_pause_request(closeout["request"], runner_id, intent_id)
    if closeout.get("attempt_transport") not in {None, "external", "adapter"}:
        raise RunnerError("invalid_journal", "Unknown terminal attempt transport.")
    rejection = closeout.get("effect_rejection")
    if rejection is not None and (not isinstance(rejection, dict)
            or not isinstance(rejection.get("code"), str) or not rejection["code"]
            or not isinstance(rejection.get("reason"), str) or not rejection["reason"]):
        raise RunnerError("invalid_journal", "Invalid durable effect rejection.")
    outcomes = closeout.get("external_outcomes", [])
    if not isinstance(outcomes, list):
        raise RunnerError("invalid_journal", "External outcome history must be a list.")
    attempts = []
    for outcome in outcomes:
        _validate_external_outcome(outcome, closeout)
        attempts.append(outcome["attempt"])
    if len(attempts) != len(set(attempts)):
        raise RunnerError("invalid_journal", "External attempt outcomes must be unique.")


def _validate_external_outcome(outcome: Any, closeout: Dict[str, Any]) -> None:
    if (not isinstance(outcome, dict)
            or set(outcome) != {"request_id", "attempt", "status", "source"}
            or outcome.get("request_id") != closeout["intent_id"]
            or type(outcome.get("attempt")) is not int
            or not 1 <= outcome["attempt"] <= closeout["attempts"]
            or outcome.get("status") not in {"acknowledged", "transient_failure", "permission_required", "unsupported", "not_executed"}
            or not isinstance(outcome.get("source"), str) or not outcome["source"].strip()
            or closeout.get("request") is None):
        raise RunnerError("invalid_external_outcome", "Bind a host outcome to its exact request, reserved attempt, status and source.")


def pause_outcome(closeout: dict, attestation: Optional[dict] = None) -> str:
    """Public evidence classes stay independent of transport diagnostics."""
    status = closeout.get("status")
    if closeout.get("receipt"):
        return "confirmed_by_host"
    if status == "not_applicable":
        return "not_applicable"
    if status == "disabled":
        return "disabled_by_policy"
    if closeout.get("effect_rejection") or status == "runner_reactivated":
        return "failed"
    if (isinstance(attestation, dict) and attestation.get("intent_id") == closeout.get("intent_id")
            and attestation.get("runner_id") == closeout.get("runner_id")
            and attestation.get("evidence_kind") == "attested_by_operator"):
        return "attested_by_operator"
    if status == "pause_requested":
        return "requested"
    if status in (
            "unsupported", "pause_unconfirmed", "transient_failure", "readback_unknown"):
        return "unconfirmed"
    return "failed"


def confirm_pause(root: Path, path: Path, *, runner_id: str, intent_id: str,
                  actor: str, reason: str, evidence: str) -> dict:
    """Interactive operator entry only. Never contacts or updates the host."""
    import sys
    from .approval import read_approval_policy
    from .control import runner_binding
    from .progress import _recording_lock

    if (not sys.stdin.isatty() or os.environ.get("CI") or os.environ.get("CODEX_THREAD_ID")
            or path.resolve() != path or not path.is_relative_to(root)
            or not all(s.strip() and s.isprintable() for s in (actor, reason, evidence, runner_id, intent_id))):
        raise ValueError("Require a human at a local terminal, actor, reason, runner, intent and evidence.")
    challenge = f"PAUSED {runner_id} {intent_id}"
    print(f"Confirm your own observation as {actor}. Type {challenge} to attest: ", end="", file=sys.stderr, flush=True)
    if sys.stdin.readline().strip() != challenge:
        raise ValueError("Operator attestation cancelled.")
    with _recording_lock(path):
        state = load_json_object(path)
        terminal = state.get("terminal_closeout") or {}
        policy = read_approval_policy(root, path, state)
        journal = load_json_object(path.parent / "terminal_closeout.json")
        if (not policy["execution_valid"] or "write_state_log_review_artifacts" not in policy["approved_operations"]
                or runner_binding(state) != "bound_scheduled" or automation_id_from_state(state) != runner_id
                or state["automation"].get("cwd") != str(root) or not _closeout_context(state)
                or terminal.get("receipt") or terminal.get("status") in ("disabled", "not_applicable")
                or journal.get("state_changes", {}).get("terminal_closeout") != terminal):
            raise ValueError("Require an unresolved local terminal pause for this bound runner.")
        _validate_closeout(terminal, intent_id, _closeout_context(state), runner_id)
        record = dict(actor=actor, reason=reason, evidence=evidence, intent_id=intent_id,
                      runner_id=runner_id, evidence_kind="attested_by_operator", scheduler_authoritative=False)
        prior = state.get("operator_pause_attestation") or {}
        if prior.get("intent_id") == intent_id:
            if not all(prior.get(k) == v for k, v in record.items()):
                raise ValueError("Preserve the original attestation for this intent.")
            return prior
        record["attested_at"] = utc_now()
        state.update(operator_pause_attestation=record, pause_outcome=pause_outcome(terminal, record),
                     updated_at=record["attested_at"])
        write_json_object(path, state)
        return record


def resume_terminal_closeout(repo_root: Path, state_file: Path, *,
                              finalize_run: Optional[str] = None,
                              adapter: Optional[RunnerAdapter] = None,
                              observed: Optional[Dict[str, Any]] = None,
                              external_outcome: Optional[Dict[str, Any]] = None,
                              max_attempts: int = 2,
                              timestamp: Optional[str] = None,
                              failpoint: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """Resume terminal effects only; allocate no phase attempt or run counter.

    Without a Python host adapter, emit an action request for the agent's host
    tool once per reserved attempt. A later invocation supplies its bound outcome
    and fresh authoritative readback. Inspection cannot reissue an outstanding
    action; acknowledgements alone cannot complete closeout. Retries are persisted and
    bounded, including attempts interrupted after intent and before invocation.
    """
    from .alerts import OperatorAlertError, ensure_terminal_alert
    from .approval import read_approval_policy
    from .control import decide_control, runner_binding
    from .progress import _recording_lock

    if type(max_attempts) is not int or not 1 <= max_attempts <= 3:
        raise RunnerError("invalid_input", "Retry bound must be between one and three.")
    try:
        state_file.resolve().relative_to(repo_root.resolve())
    except ValueError as exc:
        raise RunnerError("unsafe_path", "Terminal state must be inside the selected repository.") from exc
    if state_file.resolve() != state_file.absolute():
        raise RunnerError("unsafe_path", "Terminal state must not traverse symlinks.")
    stamp = timestamp or utc_now()
    hook = failpoint or (lambda point: None)
    with _recording_lock(state_file):
        state = load_json_object(state_file)
        context = _closeout_context(state)
        if finalize_run is not None and context is None:
            from .validation import finalization_records
            state.update(finalization_records(repo_root, state_file, state, finalize_run))
            # Persist the hard stop first. Packet/alert recovery never starts another run.
            state["updated_at"] = stamp
            write_json_object(state_file, state)
            context = "completion"
        if context is None:
            return {"result": "not_applicable", "status": "nonterminal", "extract_phase": False, "exit_code": 0}
        runner_id = automation_id_from_state(state)
        packet_error = None
        if (state.get("accepted_roadmap") and not state.get("final_deep_review_prompt_prepared")
                and state.get("final_deep_review_status") != "waived-by-human"):
            try:
                _prepare_packet(repo_root, state_file.parent, state)
            except (RuntimeError, OSError, UnicodeError, ValueError, KeyError, TypeError) as exc:
                packet_error = f"Restore the independent review packet: {exc}"
        automation = state.get("automation") or {}
        binding = runner_binding(state)
        manual = binding == "manual"
        wrong_root = (state.get("runner_binding") == "bound_scheduled"
                      and automation.get("cwd") != str(repo_root.resolve()))
        unbound = binding in ("pending_setup", "ambiguous", None) or wrong_root
        expected = {"id": runner_id} if runner_id else {}
        # State supplies scope; readback alone cannot authorize another project.
        if automation.get("project_id"):
            expected["target"] = {"type": "project", "project_id": automation["project_id"]}
        if not manual:
            expected["cwds"] = [automation.get("cwd") or str(repo_root.resolve())]
        if automation.get("execution_environment"):
            expected["execution_environment"] = automation["execution_environment"]
        intent_id = config_revision({"roadmap": state.get("roadmap_slug"), "context": context,
                                     "runner_id": runner_id, "epoch": state.get("last_completed_run_id")})[:24]
        journal = state_file.parent / "terminal_closeout.json"
        if journal.is_symlink():
            raise RunnerError("unsafe_path", "Terminal journal must not be a symlink.")
        if journal.exists():
            saved = load_json_object(journal)
            if saved.get("schema_version") != 1 or not isinstance(saved.get("intent_id"), str):
                raise RunnerError("invalid_journal", "Invalid terminal journal envelope.")
            if saved["intent_id"] != intent_id:
                prior = (saved.get("state_changes") or {}).get("terminal_closeout") or {}
                if (prior.get("context") != "stall" or not state.get("last_blocker_repair")
                        or prior.get("runner_id") != runner_id or prior.get("intent_id") != saved["intent_id"]):
                    raise RunnerError("invalid_journal", "Reconcile the original terminal intent before replacing it.")
            if saved.get("intent_id") == intent_id:
                changes = saved.get("state_changes")
                if not isinstance(changes, dict) or not isinstance(changes.get("terminal_closeout"), dict):
                    raise RunnerError("invalid_journal", "Terminal journal is malformed; preserve and reconcile it.")
                allowed = {"status", "updated_at", "terminal_closeout", "last_operator_alert", "last_automation_pause", "configured_automation_status", "automation", "observed_host_status", "pause_outcome"}
                if set(changes) - allowed or changes.get("status") not in {"blocked", "completed", "completed_pending_pause"}:
                    raise RunnerError("invalid_journal", "Terminal journal contains unrelated state changes.")
                if "automation" in changes:
                    old_scope = {k:v for k,v in automation.items() if k != "status"}
                    recovered = changes["automation"] or {}
                    if not isinstance(recovered, dict) or {k:v for k,v in recovered.items() if k != "status"} != old_scope:
                        raise RunnerError("invalid_journal", "Terminal journal changes runner scope.")
                _validate_closeout(changes["terminal_closeout"], intent_id, context, runner_id)
                state.update(deepcopy(changes))
        closeout = state.get("terminal_closeout")
        if not isinstance(closeout, dict) or closeout.get("intent_id") != intent_id:
            closeout = {"schema_version": 1, "intent_id": intent_id, "context": context,
                        "runner_id": runner_id, "created_at": stamp, "attempts": 0,
                        "max_attempts": max_attempts, "status": "intent_recorded", "request": None,
                        "receipt": None, "required_action": None}
        _validate_closeout(closeout, intent_id, context, runner_id)
        previous_receipt = deepcopy(closeout.get("receipt"))
        if closeout["attempts"] and closeout.get("request") and closeout.get("attempt_transport") is None:
            # Legacy reservations lack transport provenance; require an outcome
            # or PAUSED proof rather than guessing that another execution is safe.
            closeout["attempt_transport"] = "external"
        if (closeout["attempts"] and closeout.get("attempt_transport") == "adapter"
                and "uncertain_dispatch" not in closeout):
            # Older journals did not distinguish a pending call from a lost response.
            closeout["uncertain_dispatch"] = True
        if external_outcome is not None:
            _validate_external_outcome(external_outcome, closeout)
            outcomes = closeout.setdefault("external_outcomes", [])
            previous = next((item for item in outcomes if item["attempt"] == external_outcome["attempt"]), None)
            if previous is not None and previous != external_outcome:
                raise RunnerError("invalid_external_outcome", "An attempt already has a different outcome; preserve its history.")
            if previous is None:
                if (external_outcome["attempt"] != closeout["attempts"]
                        or closeout.get("attempt_transport") != "external"):
                    raise RunnerError("invalid_external_outcome", "Only the current outstanding attempt can receive a new outcome.")
                outcomes.append(deepcopy(external_outcome))
                status = external_outcome["status"]
                if status == "acknowledged":
                    closeout["uncertain_dispatch"] = True
                closeout.update(status="pause_unconfirmed" if status == "acknowledged" else
                                "transient_failure" if status == "not_executed" else status,
                                transient=status in {"transient_failure", "not_executed"},
                                required_action="Host outcome recorded; verify fresh scheduler readback.")
                if status in {"permission_required", "unsupported"}:
                    closeout["effect_rejection"] = {"code": status,
                        "reason": f"Host rejected terminal attempt: {status}. Reconcile manually; do not retry the effect."}
        action_emitted = False
        state["terminal_closeout"] = closeout
        state["status"] = "completed_pending_pause" if context == "completion" else "blocked"

        def checkpoint(point: str) -> None:
            state["updated_at"] = stamp
            changes = {key: deepcopy(state[key]) for key in
                       ("status", "updated_at", "terminal_closeout", "last_operator_alert", "last_automation_pause",
                        "configured_automation_status", "automation", "observed_host_status", "pause_outcome") if key in state}
            write_json_object(journal, {"schema_version": 1, "intent_id": intent_id, "state_changes": changes})
            hook("after_journal_" + point)
            write_json_object(state_file, state)
            hook("after_state_" + point)

        checkpoint("intent")
        hook("before_alert")
        alert_error = None
        try:
            ensure_terminal_alert(repo_root, state_file, state, closeout)
        except (OSError, UnicodeError, JsonObjectError, OperatorAlertError) as exc:
            alert_error = f"Restore terminal alert evidence: {exc}"
        closeout["alert_error"] = alert_error
        hook("after_alert")
        checkpoint("alert")
        policy = read_approval_policy(repo_root, state_file, state)
        try:
            evidence = _terminal_evidence(repo_root, state) if context == "completion" else {}
        except (KeyError, TypeError, ValueError, RuntimeError, OSError) as exc:
            evidence = {"diagnostics": [f"Reconcile unreadable final evidence: {exc}"]}
        closeout["evidence_diagnostics"] = evidence.get("diagnostics", [])
        if packet_error:
            closeout["evidence_diagnostics"].append(packet_error)
        snapshot = observed
        read_error = None
        authority = policy.get("execution_valid") is not False
        # Do not contact the runner at all for explicit context opt-outs/manual.
        from .approval import approval_decision_for_pause_context
        disabled = approval_decision_for_pause_context(policy, context).get("decision") == "disabled"
        if adapter is not None and not manual and not unbound and not disabled and authority:
            try:
                hook("before_readback")
                if not callable(getattr(adapter, "readback", None)):
                    raise RunnerError("unsupported", "Adapter has no supported runner readback operation.")
                snapshot = adapter.readback(runner_id)
                hook("after_readback")
            except RunnerError as exc:
                read_error = exc
            except OSError as exc:
                read_error = RunnerError("transient_failure", str(exc), transient=True)
        config = {}
        if snapshot is not None and not disabled and not manual and not unbound:
            try:
                observed_config = _pause_readback(snapshot, expected)
                prior = state.get("observed_host_status") or {}
                if not isinstance(prior, dict):
                    raise RunnerError("invalid_input", "Reconcile the original scheduler observation.")
                if (prior.get("authoritative") is True and prior.get("revision") == snapshot["revision"]
                        and prior.get("status") != observed_config["status"]):
                    raise RunnerError("stale_revision", "A status change requires a new scheduler revision.")
                config = observed_config
                try:
                    json.dumps(snapshot)
                except (TypeError, ValueError) as exc:
                    raise RunnerError("unsupported", "Terminal host snapshots must contain JSON-compatible configuration values.") from exc
                closeout["last_readback"] = deepcopy(snapshot)
            except RunnerError as exc:
                read_error = exc
        normalized_expected = {"id": runner_id}
        normalized_observed = {"id": config.get("id"), "status": config.get("status")}
        if config:
            target = config.get("target")
            normalized_observed.update(cwd=config["cwds"][0], execution_environment=config.get("execution_environment"),
                                       project_id=target.get("project_id") if isinstance(target, dict) else None)
            for key in ("evidence_kind", "scheduler_authoritative", "revision", "source"):
                normalized_observed[key] = snapshot.get(key)
        plan = decide_control(state, policy, evidence,
                              {"kind": "manual" if manual else "scheduled",
                               "expected": normalized_expected, "observed": normalized_observed,
                               "capabilities": {"readback": bool(config) and read_error is None,
                                                "status_update": callable(getattr(adapter, "pause_status_only", None)) if adapter is not None else observed is not None}})
        if config:
            state["configured_automation_status"] = config["status"]
            if isinstance(state.get("automation"), dict):
                state["automation"]["status"] = config["status"]
        if wrong_root:
            closeout.update(status="identity_mismatch", receipt=None,
                            required_action="Resume closeout from the canonical bound project.")
        elif unbound:
            closeout.update(status="pending_setup" if binding == "pending_setup" else "ambiguous_binding",
                            receipt=None, required_action="Resolve runner ownership before terminal pause.")
        elif read_error is not None:
            closeout.update(status=read_error.code, required_action=str(read_error), receipt=None)
            closeout["last_readback_error"] = {"code": read_error.code, "reason": str(read_error)}
            if closeout.get("effect_rejection"):
                closeout["required_action"] += " " + closeout["effect_rejection"]["reason"]
        elif plan["action"] == "record_not_applicable":
            closeout.update(status="not_applicable", receipt=None, required_action=None)
        elif plan["result"] == "disabled":
            closeout.update(status="disabled", receipt=None,
                            required_action="Automatic terminal pause explicitly disabled; pause manually if desired.")
        elif closeout.get("effect_rejection") and not config:
            rejection = closeout["effect_rejection"]
            closeout.update(status=rejection["code"], required_action=rejection["reason"], receipt=None)
        elif not config and authority:
            closeout.update(status="pause_unconfirmed", receipt=None,
                            required_action="Supply fresh authoritative scheduler readback for this intent. Do not replay a request.")
        elif plan["result"] in {"invalid_input", "permission_required", "unsupported"}:
            closeout.update(status=plan["result"], receipt=None,
                            required_action="Provide supported runner readback/status update for the selected identity: " + plan["reason_code"])
        else:
            request = closeout.get("request")
            effect_invoked = False
            try:
                if request is not None:
                    validate_pause_request(request, runner_id, intent_id)
                if request is not None and config_revision(_settings(config)) != request["settings_sha256"]:
                    raise RunnerError("settings_changed", "Runner settings changed since terminal intent; reconcile manually.")
                if (automation.get("settings_sha256") and request is None
                        and automation["settings_sha256"] != config_revision(_settings(config))):
                    raise RunnerError("settings_changed", "Reconcile the changed bound settings before a status update.")
                if request is None:
                    request = prepare_pause_request(snapshot, expected, intent_id)
                    closeout["request"] = request
                if config.get("status") == "PAUSED":
                    if closeout["attempts"] and request["expected_revision"] == snapshot["revision"]:
                        raise RunnerError("stale_revision", "PAUSED cannot reuse the original ACTIVE revision.")
                    receipt = verify_pause_receipt(snapshot, expected, request)
                    if closeout["attempts"] == 0:
                        receipt["status"] = "already_paused"
                    closeout.update(status=receipt["status"], receipt=receipt, required_action=None)
                elif previous_receipt or closeout.get("previous_receipt"):
                    if previous_receipt:
                        closeout["previous_receipt"] = previous_receipt
                    raise RunnerError("runner_reactivated", "Runner reads ACTIVE after a confirmed terminal pause; pause it through the supported host tool and provide fresh readback.")
                elif closeout.get("effect_rejection"):
                    rejection = closeout["effect_rejection"]
                    raise RunnerError(rejection["code"], rejection["reason"])
                elif closeout.get("uncertain_dispatch") or (state.get("operator_pause_attestation") or {}).get("intent_id") == intent_id:
                    closeout.update(status="pause_unconfirmed", receipt=None,
                                    required_action="Reconcile the original attempt through the scheduler. Do not resubmit.")
                elif (closeout.get("attempt_transport") == "external" and closeout["attempts"] > 0
                      and not any(item["attempt"] == closeout["attempts"] for item in closeout.get("external_outcomes", []))):
                    # An outstanding reservation is not another execution grant.
                    closeout.update(status="pause_requested", required_action=
                                    "Record the outstanding host attempt outcome and fresh readback; do not execute its request again.")
                elif closeout["attempts"] > 0 and closeout["status"] not in {"pause_requested", "pause_unconfirmed", "transient_failure"} and not closeout.get("transient"):
                    raise RunnerError(closeout["status"], closeout.get("required_action") or "Reconcile rejected terminal request manually.")
                elif closeout["attempts"] >= closeout["max_attempts"]:
                    raise RunnerError("retry_exhausted", "Bounded pause retries exhausted; pause selected automation through its supported host tool, then provide fresh readback.")
                elif request["expected_revision"] != snapshot["revision"]:
                    raise RunnerError("stale_revision", "Runner revision changed before update; reconcile manually.")
                else:
                    closeout.update(status="pause_requested", required_action="Execute stored status-only action and supply authoritative PAUSED readback.")
                    if adapter is not None:
                        # Persist the proposed request first. No dispatch has been reserved yet.
                        checkpoint("request")
                        hook("before_pause")
                    closeout["attempts"] += 1
                    closeout["attempt_transport"] = "external" if adapter is None else "adapter"
                    if adapter is None:
                        checkpoint("request")
                        action_emitted = True
                    else:
                        # A process can die inside the adapter or before the next readback.
                        # From this point ACTIVE alone cannot disprove execution.
                        closeout["uncertain_dispatch"] = True
                        closeout["required_action"] = "Reconcile the reserved dispatch with fresh scheduler readback."
                        checkpoint("dispatch")
                        effect_invoked = True
                        try:
                            adapter.pause_status_only(deepcopy(request))
                        except RunnerError as rejection:
                            if rejection.code == "transient_failure" and rejection.transient:
                                closeout["uncertain_dispatch"] = False
                            raise
                        hook("after_pause")
                        hook("before_receipt_readback")
                        snapshot = adapter.readback(runner_id)
                        config = _pause_readback(snapshot, expected)
                        try:
                            json.dumps(snapshot)
                        except (TypeError, ValueError) as exc:
                            raise RunnerError("unsupported", "Terminal readback contains values incompatible with its durable JSON journal.") from exc
                        closeout["last_readback"] = deepcopy(snapshot)
                        receipt = verify_pause_receipt(snapshot, expected, request)
                        hook("after_receipt_readback")
                        closeout.update(status=receipt["status"], receipt=receipt, required_action=None)
            except RunnerError as exc:
                closeout.update(status=exc.code, receipt=None, required_action=str(exc), transient=exc.transient)
                if effect_invoked and not exc.transient and exc.code != "pause_unconfirmed":
                    closeout["effect_rejection"] = {"code": exc.code, "reason": str(exc)}
            except OSError as exc:
                if effect_invoked:
                    closeout["uncertain_dispatch"] = True
                closeout.update(status="transient_failure", receipt=None, required_action=str(exc), transient=True)
        if config:
            state["configured_automation_status"] = config["status"]
            if isinstance(state.get("automation"), dict):
                state["automation"]["status"] = config["status"]
        if config and "runner_binding" in state:
            state["observed_host_status"] = host_observation(config, snapshot)
        if not closeout.get("receipt"):
            if previous_receipt:
                closeout["previous_receipt"] = previous_receipt
            state["last_automation_pause"] = {"status": closeout["status"], "paused": False,
                                             "readback_status": config.get("status"), "context": context,
                                             "reason": closeout.get("required_action"), "observed_at": stamp}
        if closeout.get("receipt"):
            state["last_automation_pause"] = {**deepcopy(closeout["receipt"]), "paused_at": stamp, "context": context}
            state["configured_automation_status"] = "PAUSED"
            if isinstance(state.get("automation"), dict):
                state["automation"]["status"] = "PAUSED"
        final_gates = not alert_error and evidence.get("final_verification_passed") and evidence.get("delivered_review") and (evidence.get("final_deep_review_prompt_present") or evidence.get("human_waiver_recorded"))
        if context == "completion" and final_gates and (closeout.get("receipt") or closeout["status"] == "not_applicable"):
            state["status"] = "completed"
        if context == "completion" and not final_gates:
            final_action = "Supply final verification, delivered review and distinct final deep-review prompt or recorded human waiver."
            closeout["required_action"] = ((closeout.get("required_action") + " ") if closeout.get("required_action") else "Preserve pause outcome; ") + final_action
        if alert_error:
            closeout["required_action"] = ((closeout.get("required_action") + " ") if closeout.get("required_action") else "") + alert_error
        state["pause_outcome"] = pause_outcome(closeout, state.get("operator_pause_attestation"))
        checkpoint("receipt")
        if state.get("accepted_roadmap") and final_gates:
            try:
                _finish_handoff(repo_root, state_file, state)
            except (RuntimeError, ValueError, OSError, UnicodeError) as exc:
                state["status"] = "completed_pending_pause"
                closeout["required_action"] = f"Reconcile finalization pointers: {exc}"
                checkpoint("handoff")
        hook("before_log")
        log = state_file.parent / "delivery_log.md"
        marker = f"Terminal receipt: {intent_id} / {closeout['status']} / attempt {closeout['attempts']}"
        existing = log.read_text(encoding="utf-8") if log.exists() else ""
        handoff = f"Finalization: {intent_id}"
        if state.get("accepted_roadmap") and state["roadmap"] != state["accepted_roadmap"] and handoff not in existing:
            existing += (f"\n{handoff} at {stamp}. {state['accepted_roadmap']} to {state['roadmap']}. "
                         f"Packet {state['final_deep_review_prompt_file']}. Pause {state['pause_outcome']}.\n")
            atomic_write_text(log, existing)
        if marker not in existing:
            alert_file = (state.get("last_operator_alert") or {}).get("file", "unavailable")
            atomic_write_text(log, existing + f"\n## Terminal Closeout - {stamp}\n\n{marker}\nContext: {context}\nAlert: `{alert_file}`\nRequired action: {closeout.get('required_action') or 'none'}\n")
        hook("after_log")
        result = {"result": "reconcile", "status": closeout["status"], "state_status": state["status"],
                  "pause_outcome": state["pause_outcome"],
                  "intent_id": intent_id, "attempts": closeout["attempts"], "receipt": deepcopy(closeout.get("receipt")),
                  "action_request": deepcopy(closeout.get("request")) if action_emitted else None,
                  "external_attempt": closeout["attempts"] if action_emitted else None,
                  "required_action": closeout.get("required_action"), "extract_phase": False,
                  "completion_claim": state["status"] == "completed", "exit_code": 0 if closeout.get("receipt") or closeout["status"] in {"disabled", "not_applicable"} else 4}
        return result

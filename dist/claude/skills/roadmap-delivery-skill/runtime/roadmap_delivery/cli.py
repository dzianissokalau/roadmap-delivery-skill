"""Stable command line interface for roadmap delivery workflows."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Dict, Iterable, List, Optional

from . import __version__
from .approval import APPROVAL_MODES, read_approval_policy
from .policy import ALLOWED_REASONING_EFFORTS
from .reports import inspect as inspect_state
from .reports import (
    build_evidence_benchmark,
    build_github_action_report,
    build_control_plan,
    print_benchmark_text,
    print_github_action_text,
    resolve_action_report_file,
    resolve_github_output_file,
    write_github_action_outputs,
    write_github_action_report,
)
from .scaffold import (
    DEFAULT_MODEL,
    DEFAULT_MAX_STALLED_RUNS,
    ScaffoldOptions,
    apply_scaffold_plan as apply_scaffold_artifact_plan,
    build_scaffold_plan as build_scaffold_artifact_plan,
)
from .state import JsonObjectError, load_json_object
from .validation import parse_allowed_warning_codes, print_text as print_validation_text, validate
from .wizard import apply_wizard_plan, build_wizard_plan, options_from_values


CLI_SCHEMA_VERSION = 1


def _repo_root(value: str) -> Path:
    return Path(value).expanduser().resolve()


def _status(report: Dict[str, Any]) -> str:
    if report.get("errors"):
        return "error"
    if report.get("warnings"):
        return "warning"
    return "ok"


def _with_cli_fields(report: Dict[str, Any], command: str) -> Dict[str, Any]:
    result = dict(report)
    result["cli_schema_version"] = CLI_SCHEMA_VERSION
    result["command"] = command
    result["status"] = _status(result)
    return result


def _strict_failed(report: Dict[str, Any], allowed: set[str]) -> bool:
    return any(str(item.get("code")) not in allowed for item in report.get("warnings", []))


def _print_json(report: Dict[str, Any]) -> None:
    print(json.dumps(report, indent=2, sort_keys=True))


def _print_key_values(report: Dict[str, Any], keys: Iterable[str]) -> None:
    for key in keys:
        print(f"{key}: {report.get(key)}")
    for section in ("errors", "warnings"):
        items = report.get(section) or []
        print(f"{section}: {len(items)}")
        for item in items:
            path = f" [{item['path']}]" if item.get("path") else ""
            print(f"- {item.get('code')}: {item.get('message')}{path}")


def _require_slug_or_automation(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if not args.roadmap_slug and not args.automation_id:
        parser.error("at least one of --roadmap-slug or --automation-id is required")


def run_version(args: argparse.Namespace) -> int:
    report = {
        "cli_schema_version": CLI_SCHEMA_VERSION,
        "command": "version",
        "status": "ok",
        "name": "roadmap-delivery",
        "version": __version__,
    }
    if args.json:
        _print_json(report)
    else:
        print(f"roadmap-delivery {__version__}")
    return 0


def run_inspect(args: argparse.Namespace) -> int:
    _require_slug_or_automation(args.parser, args)
    namespace = argparse.Namespace(
        repo_root=args.repo_root,
        roadmap_slug=args.roadmap_slug,
        automation_id=args.automation_id,
        capabilities_file=args.capabilities_file,
        context=args.context,
    )
    try:
        report = _with_cli_fields(inspect_state(namespace), "inspect")
    except RuntimeError as exc:
        report = _with_cli_fields(
            {
                "repo_root": str(_repo_root(args.repo_root)),
                "errors": [{"code": "inspect_failed", "message": str(exc)}],
                "warnings": [],
            },
            "inspect",
        )

    if args.json:
        _print_json(report)
    else:
        _print_key_values(
            report,
            (
                "command",
                "status",
                "automation_id",
                "automation_status",
                "delivery_profile",
                "runner_binding",
                "invocation_context",
                "observed_host_status",
                "desired_runner_status",
                "roadmap_path",
                "state_file",
                "state_status",
                "current_phase",
                "autonomy_mode",
                "allowed_operations",
                "required_model",
                "required_reasoning_effort",
                "configured_automation_model",
                "configured_automation_reasoning_effort",
                "last_run_quality",
                "adaptive_model_decision",
                "pause_status",
                "delivery_facts",
                "current_branch",
                "worktree_dirty",
            ),
        )

    if report.get("errors"):
        return 1
    allowed = parse_allowed_warning_codes(args.allow_warning)
    if args.strict and _strict_failed(report, allowed):
        return 1
    return 0


def run_validate(args: argparse.Namespace) -> int:
    if not args.automation_dir and not args.roadmap_path:
        _require_slug_or_automation(args.parser, args)
    repo_root = _repo_root(args.repo_root)
    metadata = load_json_object(Path(args.capabilities_file)) if args.capabilities_file else None
    report = validate(repo_root, args.roadmap_slug, args.automation_id, host_capabilities=metadata,
                      roadmap_path=args.roadmap_path, automation_dir=args.automation_dir, context=args.context)
    attach_approval_policy_report(report, repo_root)
    report = _with_cli_fields(report, "validate")
    if args.json:
        _print_json(report)
    else:
        print_validation_text(report)

    if report.get("errors"):
        return 1
    allowed = parse_allowed_warning_codes(args.allow_warning)
    if args.strict and _strict_failed(report, allowed):
        return 1
    return 0


def run_plan_control(args: argparse.Namespace) -> int:
    _require_slug_or_automation(args.parser, args)
    try:
        evidence = load_json_object(Path(args.evidence_file)) if args.evidence_file else None
        runner = load_json_object(Path(args.runner_snapshot)) if args.runner_snapshot else None
        report = build_control_plan(
            _repo_root(args.repo_root), args.roadmap_slug, args.automation_id,
            evidence=evidence, runner=runner, event=args.event,
            context=args.context,
            host_capabilities=load_json_object(Path(args.capabilities_file)) if args.capabilities_file else None,
        )
    except (RuntimeError, ValueError, OSError) as exc:
        report = {"result": "invalid_input", "exit_code": 2, "reason_code": "plan_input_unreadable", "errors": [{"code": "plan_input_unreadable", "message": str(exc)}]}
    report.update(cli_schema_version=CLI_SCHEMA_VERSION, command="plan-control")
    if args.json:
        _print_json(report)
    else:
        _print_key_values(report, ("command", "stage", "action", "result", "reason_code", "authority", "proposed_state_changes", "required_effects"))
    return int(report["exit_code"])


def run_bind_runner(args: argparse.Namespace) -> int:
    from .automation import RunnerError, bind_runner
    try:
        if args.context == "ci":
            raise RunnerError("read_only_context", "CI cannot bind a scheduler.")
        report = bind_runner(_repo_root(args.repo_root), args.roadmap_slug, args.automation_id,
                             args.project_id, Path(args.runner_snapshot), args.expected_revision,
                             previous_revision=args.previous_revision,
                             host_capabilities=load_json_object(Path(args.capabilities_file)) if args.capabilities_file else None)
    except (RuntimeError, ValueError, OSError) as exc:
        report = {"status": "error", "reason_code": getattr(exc, "code", "binding_input_unreadable"),
                  "reason": str(exc), "changed": False}
    report.update(cli_schema_version=CLI_SCHEMA_VERSION, command="bind-runner", invocation_context=args.context)
    if args.json:
        _print_json(report)
    else:
        _print_key_values(report, ("status", "runner_binding", "reason_code", "reason"))
    return 2 if report["status"] == "error" else 0


def run_confirm_pause(args: argparse.Namespace) -> int:
    from .automation import confirm_pause
    from .alerts import find_state_file
    try:
        if args.context != "interactive":
            raise ValueError("Only a human operator can attest a pause interactively.")
        root = _repo_root(args.repo_root)
        record = confirm_pause(root, find_state_file(root, args.roadmap_slug), actor=args.actor,
                               runner_id=args.automation_id, intent_id=args.intent_id,
                               reason=args.reason, evidence=args.evidence)
        report = {"status": "attested_by_operator", "attestation": record, "exit_code": 0}
    except (RuntimeError, ValueError, OSError) as exc:
        report = {"status": "refused", "reason": str(exc), "exit_code": 2}
    report.update(command="confirm-pause", cli_schema_version=CLI_SCHEMA_VERSION, scheduler_pause_confirmed=False)
    if args.json:
        _print_json(report)
    else:
        _print_key_values(report, ("status", "reason", "attestation"))
    return report["exit_code"]


def run_terminal_closeout(args: argparse.Namespace) -> int:
    from .automation import resume_terminal_closeout
    from .alerts import find_state_file
    root = _repo_root(args.repo_root)
    try:
        if args.context == "ci":
            raise ValueError("CI cannot run terminal closeout.")
        state_file = root / args.state_file if args.state_file else find_state_file(root, args.roadmap_slug)
        observed = load_json_object(Path(args.runner_snapshot)) if args.runner_snapshot else None
        outcome = load_json_object(Path(args.external_outcome)) if args.external_outcome else None
        options = {"finalize_run": args.finalize_run} if args.finalize_run is not None else {}
        report = resume_terminal_closeout(root, state_file, observed=observed, external_outcome=outcome,
                                          **options)
    except (RuntimeError, ValueError, OSError) as exc:
        report = {"exit_code": 2, "result": "invalid_input", "reason": str(exc), "extract_phase": False}
    report.update(cli_schema_version=CLI_SCHEMA_VERSION, command="terminal-closeout", invocation_context=args.context)
    if args.json:
        _print_json(report)
    else:
        _print_key_values(report, ("command", "status", "pause_outcome", "required_action", "reason", "action_request", "receipt"))
    return int(report["exit_code"])


def run_plan_migration(args: argparse.Namespace) -> int:
    from .migrations import plan_migration
    try:
        policy = load_json_object(Path(args.policy_file)) if args.policy_file else None
        report = plan_migration(load_json_object(Path(args.runner_snapshot)),
                                load_json_object(Path(args.expected_file)), args.roadmap_slug,
                                policy, roadmap=args.roadmap_path, policy_path=args.policy_file,
                                supersedes_rollback=args.supersedes_rollback)
        code = 2 if report["status"] == "needs-decision" else 0
    except (RuntimeError, ValueError, OSError) as exc:
        report = {"status": "needs-decision", "errors": [{"code": "migration_input_invalid", "message": str(exc)}]}
        code = 2
    report.update(cli_schema_version=CLI_SCHEMA_VERSION, command="plan-migration", read_only=True)
    if args.json:
        _print_json(report)
    else:
        _print_key_values(report, ("command", "status", "plan_id", "effects", "diffs", "required_action", "errors"))
    return code


def run_verify_migration(args: argparse.Namespace) -> int:
    from .migrations import verify_migration
    try:
        report = verify_migration(load_json_object(Path(args.plan_file)),
                                  load_json_object(Path(args.runner_snapshot)),
                                  Path(args.policy_file), args.expected_revision)
    except (RuntimeError, ValueError, OSError) as exc:
        report = {"status": "needs-decision", "receipt": None,
                  "errors": [{"code": getattr(exc, "code", "migration_input_invalid"), "message": str(exc)}]}
    report.update(cli_schema_version=CLI_SCHEMA_VERSION, command="verify-migration", read_only=True)
    if args.json:
        _print_json(report)
    else:
        _print_key_values(report, ("status", "receipt", "errors"))
    return 0 if report["status"] == "verified" else 2


def attach_approval_policy_report(report: Dict[str, Any], repo_root: Path) -> None:
    if "approval_policy" in report:
        return
    state_file_value = report.get("state_file")
    if not isinstance(state_file_value, str) or not state_file_value:
        return
    state_file = Path(state_file_value)
    try:
        state = load_json_object(state_file)
    except JsonObjectError:
        return
    approval_report = read_approval_policy(repo_root, state_file, state)
    report["approval_policy"] = approval_report
    report.setdefault("errors", []).extend(approval_report.get("errors", []))


def _setup_capabilities(args: argparse.Namespace) -> Optional[Dict[str, Any]]:
    if not args.capabilities_file:
        return None
    try:
        return load_json_object(Path(args.capabilities_file))
    except (JsonObjectError, OSError) as exc:
        args.parser.error(f"Cannot load --capabilities-file: {exc}")


def run_scaffold(args: argparse.Namespace) -> int:
    options = ScaffoldOptions(
        initial_model=args.initial_model, reasoning_effort=args.reasoning_effort,
        repo_root=_repo_root(args.repo_root),
        roadmap_slug=args.roadmap_slug,
        automation_id=args.automation_id,
        approval_mode=args.approval_mode,
        approval_operations=args.approval_operation,
        host_capabilities=_setup_capabilities(args),
        max_stalled_runs=args.max_stalled_runs,
        pause_on_completion=args.pause_on_completion,
        pause_on_stall=args.pause_on_stall,
    )
    report = build_scaffold_artifact_plan(options, command="scaffold")
    report["dry_run"] = bool(args.dry_run)
    report["write"] = not bool(args.dry_run)
    if report.get("errors"):
        if args.json:
            _print_json(report)
        else:
            _print_key_values(report, ("command", "status", "dry_run", "repo_root", "roadmap_slug", "automation_id"))
        return 1
    if not args.dry_run:
        apply_scaffold_artifact_plan(report)
        if report["errors"]:
            _print_json(report) if args.json else _print_key_values(report, ("status", "errors"))
            return 1
    if args.json:
        _print_json(report)
    else:
        _print_key_values(report, ("command", "status", "dry_run", "repo_root", "roadmap_slug", "automation_id"))
        print("approved_operations:")
        for operation in report["approval_policy"]["approved_operations"]:
            print(f"- {operation}")
        print("would_create:")
        for path in report["would_create"]:
            print(f"- {path}")
    allowed = parse_allowed_warning_codes(args.allow_warning)
    if args.strict and _strict_failed(report, allowed):
        return 1
    return 0


def run_wizard(args: argparse.Namespace) -> int:
    options = options_from_values(
        repo_root=_repo_root(args.repo_root),
        roadmap_slug=args.roadmap_slug,
        automation_id=args.automation_id,
        roadmap_title=args.roadmap_title,
        roadmap_path=args.roadmap_path,
        initial_phase=args.initial_phase,
        approval_mode=args.approval_mode,
        approval_operations=args.approval_operation,
        host_capabilities=_setup_capabilities(args),
        initial_model=args.initial_model if args.initial_model is not None else (DEFAULT_MODEL if args.host_target == "codex" else ""),
        reasoning_effort=args.reasoning_effort,
        cadence=args.cadence,
        project_id=args.project_id,
        execution_environment=args.execution_environment,
        host_target=args.host_target,
        branch_prefix=args.branch_prefix,
        max_stalled_runs=args.max_stalled_runs,
        pause_on_completion=args.pause_on_completion,
        pause_on_stall=args.pause_on_stall,
        write=args.write,
        force=args.force,
    )
    report = build_wizard_plan(options)
    if report.get("errors"):
        if args.json:
            _print_json(report)
        else:
            _print_key_values(report, ("command", "status", "mode", "repo_root", "roadmap_slug", "automation_id"))
        return 1
    if args.write:
        apply_wizard_plan(report)
    if args.json:
        _print_json(report)
    else:
        _print_key_values(report, ("command", "status", "mode", "repo_root", "roadmap_slug", "automation_id"))
        print("approval_mode:", report["approval_mode"])
        print("model:", report["model_policy"]["default_model"])
        print("reasoning_effort:", report["model_policy"]["default_reasoning_effort"])
        print("would_create:")
        for path in report["would_create"]:
            print(f"- {path}")
        print("next_commands:")
        for command in report["next_commands"]:
            print(f"- {command}")
    if report.get("errors"):
        return 1
    allowed = parse_allowed_warning_codes(args.allow_warning)
    if args.strict and _strict_failed(report, allowed):
        return 1
    return 0


def run_benchmark(args: argparse.Namespace) -> int:
    repo_root = _repo_root(args.repo_root)
    fixture_root = Path(args.fixture_root).expanduser()
    if not fixture_root.is_absolute():
        fixture_root = repo_root / fixture_root
    report = build_evidence_benchmark(
        repo_root,
        fixture_root=fixture_root,
        roadmap_slug=args.roadmap_slug,
        automation_id=args.automation_id,
    )
    report["cli_schema_version"] = CLI_SCHEMA_VERSION
    report["command"] = "benchmark"

    if args.output:
        output_path = Path(args.output).expanduser()
        if not output_path.is_absolute():
            output_path = repo_root / output_path
        output_path.parent.mkdir(parents=True, exist_ok=True)
        report["output_path"] = str(output_path)
        output_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    if args.json:
        _print_json(report)
    else:
        print_benchmark_text(report)
    return 0 if report.get("status") == "passed" else 1


def run_github_action(args: argparse.Namespace) -> int:
    repo_root = _repo_root(args.repo_root)
    report_format = str(args.report_format).strip().lower()
    try:
        report_file = resolve_action_report_file(repo_root, args.report_file or "", report_format)
        github_output = resolve_github_output_file(repo_root, args.github_output or "")
    except ValueError as exc:
        args.parser.error(str(exc))
    report = build_github_action_report(
        repo_root=repo_root,
        roadmap_slug=args.roadmap_slug or "",
        automation_id=args.automation_id or "",
        roadmap_path=args.roadmap_path or "",
        automation_dir=args.automation_dir or "",
        strict=bool(args.strict),
        allow_warning=args.allow_warning,
        privacy_scan=args.privacy_scan,
        adapter_check=args.adapter_check,
        release_check=bool(args.release_check),
        review_evidence=bool(args.review_evidence),
        report_file=report_file,
        live_host_smoke=bool(args.live_host_smoke),
        live_hosts=args.live_hosts,
        python_executable=sys.executable,
    )
    report["report_format"] = report_format
    report["github_output_file"] = str(github_output)
    write_github_action_report(report, report_file, report_format)
    write_github_action_outputs(github_output, report["outputs"])
    if args.json:
        _print_json(report)
    else:
        print_github_action_text(report)
    return 0 if report.get("status") == "passed" else 1


def build_package_plan(args: argparse.Namespace) -> Dict[str, Any]:
    repo_root = _repo_root(args.repo_root)
    adapter = args.adapter
    core_paths = [
        repo_root / "core" / "references",
        repo_root / "core" / "templates",
        repo_root / "core" / "prompts",
    ]
    adapter_dir = repo_root / "adapters" / adapter
    output_dir = repo_root / "skill" / f"{adapter}-roadmap-delivery-skill"
    if adapter == "codex":
        output_dir = repo_root / "skill" / "roadmap-delivery-skill"

    required_paths = [*core_paths, output_dir]
    missing = [str(path) for path in required_paths if not path.exists()]
    warnings = []
    if missing:
        warnings.append(
            {
                "code": "package_sources_missing",
                "message": "Some package dry-run inputs are not present.",
                "paths": missing,
            }
        )
    return {
        "cli_schema_version": CLI_SCHEMA_VERSION,
        "command": "package",
        "status": "warning" if warnings else "ok",
        "dry_run": True,
        "repo_root": str(repo_root),
        "adapter": adapter,
        "dry_run_ready": not missing,
        "renderer_ready": adapter_dir.exists() and not missing,
        "adapter_overlay_present": adapter_dir.exists(),
        "planned_adapter_overlay": str(adapter_dir),
        "would_read": [str(path) for path in [*core_paths, adapter_dir]],
        "would_write": str(output_dir),
        "errors": [],
        "warnings": warnings,
    }


def run_package(args: argparse.Namespace) -> int:
    report = build_package_plan(args)
    if args.json:
        _print_json(report)
    else:
        _print_key_values(report, ("command", "status", "dry_run", "repo_root", "adapter", "renderer_ready", "would_write"))
        print("would_read:")
        for path in report["would_read"]:
            print(f"- {path}")
    allowed = parse_allowed_warning_codes(args.allow_warning)
    if args.strict and _strict_failed(report, allowed):
        return 1
    return 0


def add_common_flags(parser: argparse.ArgumentParser, *, require_repo_root: bool = True) -> None:
    parser.add_argument("--repo-root", required=require_repo_root, help="Repository root.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")


def add_state_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--capabilities-file", help="Trusted adapter/operator model metadata JSON.")
    parser.add_argument("--roadmap-slug", help="Roadmap slug, accepting hyphen or underscore form.")
    parser.add_argument("--automation-id", help="Codex automation id under ~/.codex/automations.")


def add_context_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--context", choices=("interactive", "scheduled", "ci"), default="interactive",
                        help="Caller for this invocation only. CI cannot bind or close out a runner.")


def add_validation_paths(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--roadmap-path", default="", help="Repository-local roadmap to validate.")
    parser.add_argument("--automation-dir", default="", help="Repository-local directory containing delivery_state.json.")


def add_strict_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--strict", action="store_true", help="Return non-zero when warnings are present.")
    parser.add_argument(
        "--allow-warning",
        action="append",
        default=[],
        metavar="CODE",
        help="Warning code to allow under --strict. May be repeated or comma-separated.",
    )


def add_setup_safety_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--capabilities-file", help="Trusted model and effort metadata. Required for max and ultra.")
    parser.add_argument(
        "--max-stalled-runs",
        type=int,
        default=DEFAULT_MAX_STALLED_RUNS,
        help=(
            "Consecutive no-progress runs before blocking and safety-pausing "
            f"the saved automation. Default: {DEFAULT_MAX_STALLED_RUNS}."
        ),
    )
    completion_group = parser.add_mutually_exclusive_group()
    completion_group.add_argument(
        "--pause-on-completion",
        dest="pause_on_completion",
        action="store_true",
        default=None,
        help="Allow completion safety pause. This is the default.",
    )
    completion_group.add_argument(
        "--no-pause-on-completion",
        dest="pause_on_completion",
        action="store_false",
        help="Disable completion safety pause in the generated policy.",
    )
    stall_group = parser.add_mutually_exclusive_group()
    stall_group.add_argument(
        "--pause-on-stall",
        dest="pause_on_stall",
        action="store_true",
        default=None,
        help="Allow stalled-run safety pause. This is the default.",
    )
    stall_group.add_argument(
        "--no-pause-on-stall",
        dest="pause_on_stall",
        action="store_false",
        help="Disable stalled-run safety pause in the generated policy.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="roadmap-delivery", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    version_parser = subparsers.add_parser("version", help="Print the CLI version.")
    version_parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    version_parser.set_defaults(func=run_version, parser=version_parser)

    inspect_parser = subparsers.add_parser("inspect", help="Inspect delivery state without mutating files.")
    add_common_flags(inspect_parser)
    add_state_flags(inspect_parser)
    add_context_flag(inspect_parser)
    add_strict_flags(inspect_parser)
    inspect_parser.set_defaults(func=run_inspect, parser=inspect_parser)

    validate_parser = subparsers.add_parser("validate", help="Validate roadmap delivery artifacts.")
    add_common_flags(validate_parser)
    add_state_flags(validate_parser)
    add_context_flag(validate_parser)
    add_validation_paths(validate_parser)
    add_strict_flags(validate_parser)
    validate_parser.set_defaults(func=run_validate, parser=validate_parser)

    control_parser = subparsers.add_parser("plan-control", help="Inspect a pure runtime decision; execute no effects.")
    add_common_flags(control_parser)
    add_state_flags(control_parser)
    add_context_flag(control_parser)
    control_parser.add_argument("--event", default="start_run", choices=("start_run", "operator_resume", "phase_review", "advance_phase", "record_outcome", "recover_run"))
    control_parser.add_argument("--evidence-file", help="Validated evidence JSON object.")
    control_parser.add_argument("--runner-snapshot", help="Observed runner/identity/capability JSON; file config alone supplies no host capability.")
    control_parser.set_defaults(func=run_plan_control, parser=control_parser)

    bind = subparsers.add_parser("bind-runner", help="Verify a scheduler snapshot and bind local setup once.")
    add_common_flags(bind)
    add_context_flag(bind)
    bind.add_argument("--roadmap-slug", required=True)
    bind.add_argument("--automation-id", required=True)
    bind.add_argument("--project-id", required=True, help="Trusted project identity independent of the snapshot.")
    bind.add_argument("--runner-snapshot", required=True, help="Fresh authoritative host readback JSON.")
    bind.add_argument("--expected-revision", required=True, help="Expected opaque host revision.")
    bind.add_argument("--previous-revision", help="Previously bound PAUSED revision for operator activation.")
    bind.add_argument("--capabilities-file", help="Trusted adapter/operator model metadata JSON.")
    bind.set_defaults(func=run_bind_runner, parser=bind)

    terminal_parser = subparsers.add_parser("terminal-closeout", help="Resume terminal alert/receipt; emit host tool action, never edit live config.")
    add_common_flags(terminal_parser)
    add_context_flag(terminal_parser)
    terminal_state = terminal_parser.add_mutually_exclusive_group(required=True)
    terminal_state.add_argument("--roadmap-slug")
    terminal_state.add_argument("--state-file")
    terminal_parser.add_argument("--runner-snapshot", help="Authoritative full runner config/revision/source JSON, supplied by host adapter.")
    terminal_parser.add_argument("--external-outcome", help="Host action outcome JSON with exact request_id, attempt, status and source.")
    terminal_parser.add_argument("--finalize-run", help="Enter finalization from the last accepted journal run and prepare an independent review packet.")
    terminal_parser.set_defaults(func=run_terminal_closeout, parser=terminal_parser)

    attest = subparsers.add_parser("confirm-pause", help="Interactively record a human observation without contacting the scheduler.")
    add_common_flags(attest)
    add_context_flag(attest)
    for field in ("roadmap-slug", "automation-id", "intent-id", "actor", "reason", "evidence"):
        attest.add_argument("--" + field, required=True)
    attest.set_defaults(func=run_confirm_pause, parser=attest)

    migration_parser = subparsers.add_parser("plan-migration", help="Read-only exact saved-prompt and policy upgrade plan; no host effects.")
    migration_parser.add_argument("--roadmap-slug", required=True)
    migration_parser.add_argument("--roadmap-path", help="Concrete legacy literal roadmap path used by an old template.")
    migration_parser.add_argument("--runner-snapshot", required=True)
    migration_parser.add_argument("--expected-file", required=True, help="Trusted expected runner id/cwd/project/execution scope JSON.")
    migration_parser.add_argument("--policy-file", help="Existing approval policy; missing or malformed requires a decision.")
    migration_parser.add_argument("--supersedes-rollback", help="Verified rollback receipt digest for a newly authorized reapplication plan.")
    migration_parser.add_argument("--json", action="store_true")
    migration_parser.set_defaults(func=run_plan_migration, parser=migration_parser)

    verify = subparsers.add_parser("verify-migration", help="Check an externally applied migration without effects.")
    verify.add_argument("--plan-file", required=True, help="Original plan-migration JSON.")
    verify.add_argument("--runner-snapshot", required=True, help="Authoritative post-change scheduler readback.")
    verify.add_argument("--expected-revision", required=True, help="Independently observed post-change revision.")
    verify.add_argument("--policy-file", required=True)
    verify.add_argument("--json", action="store_true")
    verify.set_defaults(func=run_verify_migration, parser=verify)

    for name, help_text in (
        ("phase-preflight", "Inspect prerequisites using the shared planner."),
        ("plan-retarget", "Plan a constrained next-run target without host effects."),
        ("progress", "Start, recover or record one verifier-backed unique run."),
        ("alert", "Record a local operator alert under the progress lock."),
    ):
        subparsers.add_parser(name, help=help_text, add_help=False)

    action_parser = subparsers.add_parser("github-action", help="Run the GitHub Action companion report.")
    add_common_flags(action_parser)
    add_state_flags(action_parser)
    add_strict_flags(action_parser)
    add_validation_paths(action_parser)
    action_parser.add_argument(
        "--report-format",
        default="text",
        choices=("text", "json"),
        help="Report file format to write.",
    )
    action_parser.add_argument("--report-file", default="", help="Optional report output path.")
    action_parser.add_argument("--github-output", default="", help="Optional GitHub output file path.")
    action_parser.add_argument("--privacy-scan", action=argparse.BooleanOptionalAction, default=None,
                               help="Default to running only in the trusted framework checkout.")
    action_parser.add_argument("--adapter-check", action=argparse.BooleanOptionalAction, default=None,
                               help="Default to running only in the trusted framework checkout.")
    action_parser.add_argument("--release-check", dest="release_check", action="store_true", default=False)
    action_parser.add_argument("--no-release-check", dest="release_check", action="store_false")
    action_parser.add_argument("--review-evidence", dest="review_evidence", action="store_true", default=True)
    action_parser.add_argument("--no-review-evidence", dest="review_evidence", action="store_false")
    action_parser.add_argument("--live-host-smoke", dest="live_host_smoke", action="store_true", default=False)
    action_parser.add_argument("--live-hosts", action="append", default=[], help="Comma or newline separated live host list.")
    action_parser.set_defaults(func=run_github_action, parser=action_parser)

    scaffold_parser = subparsers.add_parser("scaffold", help="Create or plan automation scaffolding.")
    add_common_flags(scaffold_parser)
    scaffold_parser.add_argument("--roadmap-slug", required=True, help="Roadmap slug for the planned automation.")
    scaffold_parser.add_argument("--automation-id", help="Automation id to include in the plan.")
    scaffold_parser.add_argument(
        "--approval-mode",
        default="conservative",
        choices=APPROVAL_MODES,
        help="Approval mode for the generated approval_policy.json.",
    )
    scaffold_parser.add_argument(
        "--approval-operation",
        action="append",
        default=[],
        metavar="OPERATION=allow|deny",
        help="Custom operation decision for --approval-mode custom. May be repeated.",
    )
    scaffold_parser.add_argument("--initial-model", default=DEFAULT_MODEL)
    scaffold_parser.add_argument("--reasoning-effort", choices=sorted(ALLOWED_REASONING_EFFORTS), default="xhigh")
    add_setup_safety_flags(scaffold_parser)
    scaffold_parser.add_argument("--dry-run", action="store_true", help="Plan files without writing them.")
    add_strict_flags(scaffold_parser)
    scaffold_parser.set_defaults(func=run_scaffold, parser=scaffold_parser)

    wizard_parser = subparsers.add_parser("wizard", help="Plan or write repository-local setup wizard artifacts.")
    add_common_flags(wizard_parser)
    wizard_parser.add_argument("--roadmap-slug", required=True, help="Roadmap slug for generated artifacts.")
    wizard_parser.add_argument("--automation-id", help="Automation id to record in generated artifacts.")
    wizard_parser.add_argument("--roadmap-title", help="Human-readable roadmap title.")
    wizard_parser.add_argument("--roadmap-path", help="Repository-local roadmap path to create or preview.")
    wizard_parser.add_argument("--initial-phase", default="Phase 0 - Scope Confirmation", help="Initial phase name.")
    wizard_parser.add_argument(
        "--approval-mode",
        default="conservative",
        choices=APPROVAL_MODES,
        help="Approval mode for the generated approval_policy.json.",
    )
    wizard_parser.add_argument(
        "--approval-operation",
        action="append",
        default=[],
        metavar="OPERATION=allow|deny",
        help="Custom operation decision for --approval-mode custom. May be repeated.",
    )
    wizard_parser.add_argument("--initial-model", help="Initial model target. Required for non-Codex hosts.")
    wizard_parser.add_argument(
        "--reasoning-effort",
        default="xhigh",
        choices=sorted(ALLOWED_REASONING_EFFORTS),
        help="Initial reasoning effort target to record.",
    )
    wizard_parser.add_argument("--cadence", default="manual", help="Record manual delivery or pending schedule intent.")
    wizard_parser.add_argument("--project-id", help="Pin the project identity for later scheduler binding.")
    wizard_parser.add_argument("--execution-environment", default="local", help="Execution environment label to record.")
    wizard_parser.add_argument(
        "--host-target",
        default="codex",
        choices=("codex", "claude", "generic"),
        help="Host target label to record without creating a live automation.",
    )
    wizard_parser.add_argument("--branch-prefix", default="codex/", help="Phase branch prefix to record.")
    add_setup_safety_flags(wizard_parser)
    wizard_mode = wizard_parser.add_mutually_exclusive_group()
    wizard_mode.add_argument("--dry-run", action="store_true", help="Preview files without writing. This is the default.")
    wizard_mode.add_argument("--write", action="store_true", help="Write repository-local artifacts.")
    wizard_parser.add_argument("--force", action="store_true", help="Allow writing into existing artifact paths.")
    add_strict_flags(wizard_parser)
    wizard_parser.set_defaults(func=run_wizard, parser=wizard_parser)

    benchmark_parser = subparsers.add_parser("benchmark", help="Run local evidence benchmark fixture scenarios.")
    add_common_flags(benchmark_parser)
    benchmark_parser.add_argument(
        "--fixture-root",
        default="examples/demo-roadmap",
        help="Repository-local fixture root to copy for scenario runs.",
    )
    benchmark_parser.add_argument("--roadmap-slug", default="demo-roadmap", help="Fixture roadmap slug.")
    benchmark_parser.add_argument("--automation-id", default="demo-roadmap-delivery", help="Fixture automation id.")
    benchmark_parser.add_argument("--output", help="Optional path for a JSON benchmark report.")
    benchmark_parser.set_defaults(func=run_benchmark, parser=benchmark_parser)

    package_parser = subparsers.add_parser("package", help="Plan host package rendering without writing files.")
    add_common_flags(package_parser)
    add_strict_flags(package_parser)
    package_parser.add_argument("--adapter", default="codex", choices=("codex",), help="Host adapter to plan.")
    package_parser.add_argument("--dry-run", action="store_true", help="Accepted for explicit dry-run plans.")
    package_parser.set_defaults(func=run_package, parser=package_parser)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Delegate argument parsing too; helper and CLI flags cannot drift.
    if argv and argv[0] in {"phase-preflight", "plan-retarget", "progress", "alert"}:
        from .alerts import main as alert_main
        from .reports import preflight_main, retarget_main
        from .progress import main as progress_main
        routes = {"phase-preflight": preflight_main, "plan-retarget": retarget_main,
                  "progress": progress_main, "alert": alert_main}
        return routes[argv[0]](argv[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

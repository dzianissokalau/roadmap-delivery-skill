# Roadmap automation records

Start with the [delivery strategy](../roadmaps/automated-roadmap-delivery-strategy.md),
the [automation template](codex_phase_gated_delivery_automation_template.md)
and the [closeout checklist](roadmap_closeout_checklist.md). To try validation
in a fresh checkout, use the [demo](../examples/demo-roadmap/README.md).

For a small documentation or code change, follow the
[contributor guide](../CONTRIBUTING.md). The tests create their own fixtures.
You can leave this directory alone and run them without a scheduler or account.

## Historical deliveries

Each project below keeps a public summary and its own ignore rules. Its raw
state, reviews, logs and alerts stay local. A completed roadmap does not by
itself verify a live scheduler pause or authorize a release.

| Roadmap | Public record |
|---|---|
| [Autonomous Roadmap Delivery Skill](../roadmaps/delivered_autonomous-roadmap-delivery-skill-phased-roadmap.md) | [Summary](autonomous-roadmap-delivery-skill/publication_review.md) |
| [Phase Model Policy and Stall Control](../roadmaps/delivered_phase_model_policy_and_stall_control_roadmap.md) | [Summary](phase-model-policy-and-stall-control/publication_review.md) |
| [Framework Core and Release Readiness](../roadmaps/delivered_framework_core_and_release_readiness_roadmap.md) | [Summary](framework-core-and-release-readiness/publication_review.md) |
| [Multi-Host Adapter and Claude Plugin](../roadmaps/delivered_multi_host_adapter_and_claude_plugin_roadmap.md) | [Summary](multi-host-adapter-and-claude-plugin/publication_review.md) |
| [Autonomous Operation Modes and Adaptive Control](../roadmaps/delivered_autonomous_operation_modes_and_adaptive_control_roadmap.md) | [Summary](autonomous-operation-modes-and-adaptive-control/publication_review.md) |
| [Onboarding Wizard and Proof Demos](../roadmaps/delivered_onboarding_wizard_and_proof_demos_roadmap.md) | [Summary](onboarding-wizard-and-proof-demos/publication_review.md) |
| [Release, Install and Distribution Trust](../roadmaps/delivered_release_install_and_distribution_trust_roadmap.md) | [Summary](release-install-and-distribution-trust/publication_review.md) |
| [Host Validation and GitHub Action Companion](../roadmaps/delivered_host_validation_and_github_action_companion_roadmap.md) | [Summary](host-validation-and-github-action-companion/publication_review.md) |
| [Runtime Reliability and Portable Installation](../roadmaps/delivered_runtime_reliability_and_portable_installation_roadmap.md) | [Summary with pending scheduler confirmation](runtime-reliability-and-portable-installation/publication_review.md) |

Earlier Git revisions still contain historical records. Before integrating a
change that stops tracking them, back up any copies you need in other checkouts.
Git can remove previously tracked copies during an update.

## Local layout

New projects choose their own tracking rules. Each roadmap has a separate
directory. Keep operator identities, machine paths, private prompts and raw
receipts out of public commits.

```text
automation/
  README.md
  codex_phase_gated_delivery_automation_template.md
  roadmap_closeout_checklist.md
  <roadmap_slug>/
    automation_guide.md
    approval_policy.json
    delivery_state.json
    delivery_log.md
    review_fix_state.json
    review_fix_log.md
    phase_model_policy.json
    automation_run_log.jsonl
    alerts/
    reviews/
      ...
```

Do not place delivery state, automation logs, or review iteration files directly
in the project root or `../roadmaps/`.

## Migration Notes

Older automations without `approval_policy.json` remain valid in conservative
fallback mode. Add the policy file per automation, validate it, and then opt in
delegated operations only when the roadmap owner has approved that exact
surface. Inspect and validate reports show the effective autonomy mode,
approved operations, run quality, adaptive decision, and pause status so the
operator can distinguish legacy conservative behavior from malformed delegated
policy.

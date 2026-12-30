# Autonomy And Approval Policy

Roadmap delivery automation can do local delivery work without weakening the
human approval boundary for publication, destructive changes, credentials, or
repository administration. This policy defines the durable contract that later
schemas, setup UX, validation, and runtime gates must implement.

The compatibility baseline is conservative. Existing automations without an
approval policy behave as if `conservative` is selected.

## Progress And Recovery

Allocate one durable run ID before work and reuse it on retries. Count only
new verifier-backed accepted phase work, newly satisfied criteria, or verified
resolution of the original blocker. Timestamps, log hashes, review filenames,
repeat checks, activation and bookkeeping commits cannot reset stalls. Record
each completed or interrupted unique attempt once. At two consecutive outcomes
without progress, retain the actionable blocker, write a stalled alert and use
the context-authorized status-only pause. Preview signatures are diagnostics.

For interrupted closeout, resume the same `terminal_closeout` intent and effect
IDs from the saved state. The shared `resume_terminal_closeout` API revalidates
evidence, alerts and fresh host identity/settings before another effect. A CLI
without a supported host adapter emits an action request; it cannot pause the
scheduler itself. Reuse that request through the supported host tooling, then
supply authoritative receipt/readback. Do not erase journals or invent `PAUSED`.
Lost acknowledgement or stale revision is a pending result, with bounded retries
and an exact required action. Later reactivation invalidates current success;
keep the historical receipt and reconcile current status. Run/stall counts stay
unchanged during terminal recovery, and no phase work starts.

For a terminal state only, inspect/resume using fresh supported-host readback:

```bash
python3.12 -I -S "$INSTALLED_SKILL/scripts/roadmap_delivery.py" terminal-closeout \
  --repo-root . --roadmap-slug YOUR_SLUG --runner-snapshot runner-readback.json --json
```

The terminal snapshot shape is documented in [Runtime control](runtime-control-contract.md).
Only an adapter with matching, machine-readable host evidence may supply
`evidence_kind: confirmed_by_host`. A UI observation is `attested_by_operator`:
record it separately, keep the hard stop and do not repeat the update. Use the host
update action requested by this output, preserve non-status settings, obtain
fresh readback and rerun the same command to record the verified receipt. If
capability/readback fails, retain the journal, alert and specific pending result;
the next action is the supported host repair or manual pause, not a file edit.

An explicit false completion/stall flag wins over broad permissions in every
mode, including custom mode. A later explicit operator pause instruction is
separate authority. A malformed present policy cannot grant pause authority.

## Approval Modes

Approval mode is per roadmap automation. The selected mode must be stored in a
repository artifact, echoed in delivery state, and validated before any
automatic action relies on it.

| Mode | Intent | Allowed without new approval |
|---|---|---|
| `conservative` | Preserve current behavior. | Edit phase-owned files, write local state/log/review artifacts, create or switch the current phase branch, run verification, and perform terminal status-only self-pause by default. Ask before runner retargets, ordinary automation config edits, pushes, commits if not explicitly enabled, publication, promotion, installed-skill sync, external side effects, or destructive git. |
| `delegated_local` | Let the automation finish local delivery loops. | Everything in `conservative`, plus local commits for delivered phase-owned changes when state enables local commits, saved automation retargeting for model/reasoning when policy and readback agree, and saved automation pause on completion or stall threshold. |
| `delegated_delivery` | Allow routine branch publication while preserving high-risk approval gates. | Everything in `delegated_local`, plus pushing the current phase branch when the branch name, remote, and policy match, and updating saved automation config fields already covered by policy. |
| `custom` | Explicit operation map. | Only operations set to allow in the durable custom policy. Missing entries default to deny. |

An implementation must treat mode names as policy identifiers, not as prompt
advice. Missing policy uses conservative defaults. Malformed or unvalidated policy
can use fallback for reporting only and grants no execution authority.

## Choosing A Mode

Choose the lowest mode that covers the operation you want the automation to do
without another prompt:

| Need | Mode to start with | Why |
|---|---|---|
| Local phase edits and verification only | `conservative` | This is the legacy fallback and keeps saved automation config, commits, pushes, and retarget operations ask-first while allowing terminal status-only self-pause by default. |
| Unattended local delivery and closeout | `delegated_local` | Allows local commits, saved model/reasoning retargets, and completion or stall pauses when readback proves the result. |
| Routine phase branch publication | `delegated_delivery` | Adds current phase branch push approval while keeping promotion, release publication, and destructive operations forbidden. |
| A narrower exception set | `custom` | Every allowed operation is named explicitly; missing entries stay denied. |

Review `examples/autonomy-controls/approval-policy-examples.json` before
switching an existing automation. For existing roadmaps, migrate through
`conservative` first so validation can prove the effective policy before any
delegated operation is enabled.

## Operation Boundary

The following operations can be pre-approved by mode or custom policy when the
operation is phase-scoped and every readback check passes:

| Operation | Conservative | Delegated local | Delegated delivery | Required evidence |
|---|---:|---:|---:|---|
| Edit phase-owned files | yes | yes | yes | Roadmap phase owns the path. |
| Write state, logs, reviews, alerts | yes | yes | yes | Artifact path is under the current automation directory. |
| Create or switch current phase branch | yes | yes | yes | Branch name is `codex/<roadmap-slug>-phase-<n>`. |
| Run verification | yes | yes | yes | Command is roadmap-required or targeted to changed behavior. |
| Commit delivered phase locally | ask unless state enables | yes | yes | Only phase-owned files and bookkeeping are staged by explicit path. |
| Retarget saved automation model/reasoning | ask | yes | yes | Required model/reasoning come from policy and saved config reads back matching values. |
| Pause saved automation on completion or stall | yes unless explicit flag disables it | yes unless explicit flag disables it | yes unless explicit flag disables it | Completion or stall state is recorded, only status is changed, and pause readback confirms `PAUSED`. |
| Push current phase branch | ask | ask | yes | Remote, branch name, and push policy match; no force push. |

Pre-approval never removes the requirement to record evidence. State, delivery
log, review output, and inspection reports must show what was done and which
policy allowed it.

## Never-Auto Operations

These operations require explicit human approval every time, in every mode:

```text
force push
git reset --hard
delete branches or tags
merge or promote to main
publish releases or package registry artifacts
use credentials not already available to the runner
change repository visibility, secrets, permissions, or billing
install or sync global tools outside the approved scope
perform destructive filesystem operations outside phase-owned paths
```

If a phase appears to require a never-auto operation, the automation must stop,
set or keep the state blocked, classify the blocker, and ask for the missing
human action. It must not infer approval from mode name, cadence, or prior
successful delivery.

## Adaptive Model Policy

Adaptive model policy reacts to run quality by changing the next run through
the runner or saved automation config. Prompt text alone does not change the
active model.

Run quality classifications:

| Classification | Meaning | Default next-run behavior |
|---|---|---|
| `flawless` | Phase delivered with required verification and delivered review, with no fixes. | Keep current model/reasoning. Optional de-escalation can occur only after a configured streak and within policy floors. |
| `delivered_with_fixes` | Review or verification found current-phase issues that were fixed before delivery. | Escalate within policy caps or keep current settings if already at cap. |
| `verification_failed` | Required verification failed because of a phase bug. | Escalate within policy caps after recording failed command evidence. |
| `review_needs_fix` | Fresh review verdict was `needs-fix`. | Escalate within policy caps if the run stops unresolved or after fixes are delivered. |
| `blocked_local_repairable` | A stale path, branch drift, malformed bookkeeping, or generated artifact issue can be repaired locally. | Repair first when allowed; escalation is optional and should be policy-driven. |
| `blocked_human_required` | Credentials, product decision, publication, destructive git, or unapproved config mutation is required. | Do not escalate for quality. Ask for the human action. |
| `stalled` | Two consecutive unique runs lack verifier-backed semantic progress. | Pause or request pause, write an alert, and escalate only if policy says a better model can resolve local non-progress. |
| `retarget_failed` | Required next-run model/reasoning update failed or readback mismatched. | Keep blocked, write an alert, and ask for repair or approval. |
| `completion_closeout_failed` | Completion alert, pause, or final closeout could not be verified. | Keep blocked or completed-pending-pause and ask for the missing action. |

Adaptive policy must define caps for model, reasoning effort, provider, and
cost class. It must also define floors before any de-escalation is allowed.
When policy and saved config disagree, delivery stops before implementation.

## Self-Pause Policy

Self-pause is a safety operation. It prevents completed or stalled automations
from continuing to consume runs after there is no safe phase work to perform.

Self-pause is allowed only when all of these are true:

1. The durable state is `completed`, `completed_pending_pause`, or blocked by a
   stall threshold that policy says should pause.
2. The context flag is true or absent (default terminal safety pause applies).
   Explicit false overrides broad permission in every mode. A later explicit
   operator pause request is separate scoped authority.
3. A local alert file has been written with the reason and next human action.
4. The saved automation config is updated only for the pause operation.
5. Readback confirms `status = "PAUSED"` and the result is recorded in state,
   delivery log, and inspection output.

If readback fails or still shows `ACTIVE`, the automation must keep durable
evidence of the failed closeout and stop. It must not start a new phase while
completion or stall pause handling is unresolved.

## Example Artifacts

The repository includes offline examples that can be inspected without
credentials or live automation access:

- `examples/autonomy-controls/approval-policy-examples.json` compares
  conservative, delegated local, delegated delivery, and custom policies.
- `examples/autonomy-controls/adaptive-escalation-trace.json` shows a
  non-flawless run escalating the next run within policy caps.
- `examples/autonomy-controls/completion-self-pause-state.json` shows completed
  state with a completed alert and `PAUSED` readback.
- `examples/autonomy-controls/stall-self-pause-run-log.jsonl` shows the audit
  line for stall-threshold pause handling.
- `examples/demo-roadmap/scenarios/delegated-local/approval_policy.json` can be
  copied into the demo fixture to inspect delegated local decisions.

## Implementation Notes

Schemas, validators, inspectors, setup output, adapter packages, and helper
scripts consume the durable JSON artifacts directly. They must not parse prose
from this document as policy.

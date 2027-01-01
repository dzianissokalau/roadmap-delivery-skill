# Automation Prompt Template

Use concrete paths before saving a runner prompt.

```text
Roadmap delivery prompt-template version: 4
Run the next safe phase-gated delivery step for the roadmap recorded in
`automation/<roadmap-slug>/delivery_state.json`. Resolve the current roadmap
path from `delivery_state.json`; the state roadmap field is authoritative
across lifecycle renames.

Use the installed skill references for phase delivery and review. Read the
current roadmap and the following project files before acting.
- `automation/<roadmap-slug>/automation_guide.md`
- `automation/<roadmap-slug>/delivery_state.json`
- `automation/<roadmap-slug>/delivery_log.md`
- `automation/<roadmap-slug>/review_fix_state.json`
- `automation/<roadmap-slug>/phase_model_policy.json`
- `automation/<roadmap-slug>/approval_policy.json` when present
- `automation/<roadmap-slug>/phase_prerequisites.json` and
  `automation/<roadmap-slug>/phase_preflight.md` when present

Check terminal gates first. On completion or the configured number of consecutive
unique stalls (default two), stop before allocating another run. Write a local
alert. Reconcile any pending effect before retry. Require fresh machine-readable
scheduler proof for a pause. Acknowledgements and local settings cannot prove it.
Never restart a paused runner. Keep the independent final review separate.

Operate on exactly one current phase at a time. Resolve the roadmap from state,
then reconcile roadmap, state, log, review files, phase model policy, approval
policy, branch, worktree status, and saved runner configuration before editing.

Before recording a generic mismatch blocker, handle the normal paused-setup to
active-run transition: if durable setup artifacts still say the saved runner is
PAUSED but saved readback is ACTIVE, and model/reasoning, cwd, state-first
prompt, hard-stop guard, and blocked-remediation guard all match, accept it as
operator/manual activation. Update guide/log/state to ACTIVE, record
`last_activation` and any verified original-cause repair, preserve stall counters, rerun
validation, and continue the current phase. Do not stop just because the saved
runner is ACTIVE after the operator started it.

Validate approval policy before relying on pre-approved operations. If the
policy is missing, use conservative legacy behavior. If the policy is invalid,
record the blocker and stop before delivery work.

Before delivery starts, read existing phase preflight evidence when present. If
future phases or finalization have no recent preflight evidence, perform a
read-only scan for later model, credential, network, tooling, external
decision, and approval prerequisites. Record mitigations and required operator
actions without implementing future phases.

If status is blocked, enter Blocked Remediation Mode before normal delivery.
Classify the original blocker; repair only local or already-authorized causes,
rerun validation and clear the reason only after verified repair.
Hard stop before delivery if all phases are complete, status is completed, or
status is completed_pending_pause. For completed or stalled states, the narrow status-only safety pause is
authorized by default unless the corresponding context flag is explicitly
false. Explicit operator restrictions take precedence; broad saved-runner edit
restrictions alone do not revoke this terminal exception. Preserve every other
setting, use supported host tooling, and require authoritative PAUSED readback.
Terminal handling comes before ordinary model or migration gates. Unknown
prompt upgrades remain separate operator decisions; do not repeat a pending
identical approval question.

For the current phase only, extract objective, owned files, implementation
steps, acceptance criteria, required verification, non-goals, and stop
conditions. Create or reuse the correct phase branch when implementation work
is required. Verify saved runner model and reasoning against policy before
delivery. Make only phase-scoped changes, run required verification, update
state/log, write a fresh review, and advance only after the review verdict is
delivered.

Do not push or edit runner configuration unless a valid approval policy
explicitly allows the operation and readback evidence matches, except for the
narrow status-only completion/stall self-pause described above. Do not merge,
promote, delete branches, install global packages, or run destructive commands
without explicit human approval; approval modes never cover never-auto
operations.
Keep review_fix_state.json aligned with delivery_state.json. Record one semantic
outcome per stable attempt. Require concrete passing verification checks and a
linked phase review for advancement. Record final output_file for closeout.
After advancing state to the next phase, stop.
```

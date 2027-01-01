# Host Smoke Checks

This guide defines the safety contract for offline validation and optional live
host smoke checks. The Codex and Claude smoke harnesses are available as
explicit local script modes; normal repository validation remains offline.

## Default Mode

The CI definition targets Linux and macOS with Python 3.11 through 3.14.
Release checks use Python 3.12. Only macOS arm64 with CPython 3.12.16
has offline qualification evidence. Run the mandatory suite locally with

```bash
python3 -m unittest tests.test_runtime_scenarios tests.test_portable_install tests.test_terminal_closeout tests.test_runtime_migrations tests.test_host_smoke tests.test_claude_hooks tests.test_runtime_entrypoints tests.test_baseline_regressions tests.test_release_builder tests.test_quality_gates -v
```

The scenario harness extracts locally built Codex and Claude releases and loads
only their bundled runtime under `-I -S`. It exercises setup through completion
using a persistent scheduler double. Three independent temporary projects per
host check for state/configuration leaks. Blocker churn, verified repair,
duplicate run IDs, partial writes, concurrent stale plans, all policy modes,
opt-outs, legacy upgrades and reasoning floors are replayed offline. Closeout
crashes resume in new processes at every effect boundary. Six historical
regression probes detect deliberately reintroduced old behaviors. These checks
provide executable runtime and adapter-contract evidence.

Independent agent evaluation is separate. Raw project fixtures and realistic
requests live in `tests/fixtures/runtime-reliability/skill-evaluation/` and
`tests/fixtures/runtime-reliability/skill-evaluation.json`. Give a fresh evaluator
only the skill, request and project artifacts; capture actual tool actions and
artifact changes, and record evaluator/model, raw response and verdict in a
separate report. The mandatory suite explicitly skips this evaluation when no
independent evaluator is available. Runtime assertions cannot support claims
of agent-level reliability.

Repository validation is offline by default. The default path must run without
network access, repository secrets, global host installation, or a saved Codex
or Claude runner.

Offline validation may run:

- `python3 -m roadmap_delivery.cli validate`
- schema validation tests
- adapter parity checks
- release privacy checks
- `git diff --check`

Offline validation must not pretend to run a live Codex or Claude host. If a
future workflow includes live checks, their result must be reported separately
from offline validation.

## Live Check Boundary

Live host smoke checks are optional maintainer evidence. They can show that a
small supported path still loads or executes in a particular host runner, but
they cannot prove compliance, safety, marketplace readiness, or full host
parity.

Live checks must be explicitly enabled by an operator or workflow input. When
enabled, they must:

- print the selected host, mode, and prerequisites checked
- report missing prerequisites as `skipped`, not `passed`
- fail the live-check step when an enabled live check starts and then fails
- keep offline validation status separate from live host status
- avoid printing secrets, private paths, local automation logs, or transcripts
- avoid repository settings changes, secret creation, publication, promotion,
  installed package synchronization, or destructive git operations

## Codex Prerequisites

A Codex live smoke check may run only when all required prerequisites are
available to the runner:

- a Codex execution surface or binary that can run the generated skill package
- a checkout containing `skill/roadmap-delivery-skill/`
- an explicit test roadmap, state directory, and temporary or approved
  automation config
- model and reasoning readback when the smoke path exercises phase delivery
- approval policy that allows the specific local operation being tested

If a Codex binary, saved automation config, model readback, or required
filesystem permission is unavailable, the check must be marked `skipped` with a
reason. A skipped Codex live check is not a failed offline validation run and is
not evidence that Codex runtime behavior passed.

## Codex Smoke Harness

Run the optional Codex harness only when a maintainer explicitly wants live host
evidence:

```bash
python3 scripts/host_smoke.py --host codex --isolated-home --json
```

The harness always stages `skill/roadmap-delivery-skill/` and the demo roadmap
under a temporary `CODEX_HOME`. It then runs the installed helper scripts
against the demo fixture. When a `codex` binary is available, it runs
`codex --help` with that temporary home; when the binary is missing, the live
binary check is reported as `skipped`.

The JSON report separates `offline_status` from `live_status`. A missing Codex
binary produces top-level `status: "skipped"` with offline package checks still
reported as passed. A live binary failure produces `status: "failed"`.

For compatibility, `live_status` describes the binary `--help` check;
`binary_status` names that scope explicitly. The `evidence` object separates
offline package validation, binary availability, offline behavioral simulation,
real scheduler update/readback and independent agent evaluation. The smoke
harness reports simulation as `not_run`, and real scheduler and agent evaluation
as `skipped` with reasons. A successful binary help call cannot substantiate
actual scheduler stopping. The unittest scenario suite provides separate offline
simulation results. Optional real host checks require an isolated,
operator-approved runner and actual update/readback receipts; this harness
does not perform those effects.

## Claude Prerequisites

A Claude live smoke check may run only when all required prerequisites are
available to the runner:

- a Claude Code execution surface or binary that can load the local plugin
  package
- a checkout containing `dist/claude/`
- a temporary or operator-approved plugin loading path
- a test roadmap and repository-local state directory
- approval policy that allows the specific local operation being tested

Claude recurring automation is not assumed by this project. If a live Claude
check cannot prove plugin loading or required permissions, the result must be
`skipped` with a reason. Installing or syncing a global Claude plugin remains a
human-approved operation.

## Claude Smoke Harness

Run the optional Claude harness only when a maintainer explicitly wants local
Claude package evidence:

```bash
python3 scripts/host_smoke.py --host claude --isolated-home --json
```

The harness validates the generated `dist/claude/` package layout, parses the
plugin manifest, stages the plugin in a temporary directory, runs
file-backed demo roadmap validation with temporary automation readback, and
verifies that the generated hook guard asks before destructive git commands.
It does not install or sync an active Claude plugin.

When a `claude` binary is available, the harness passes the staged plugin root
to `claude --plugin-dir <plugin-root> --help`. This checks binary availability only. When the binary is missing, the live binary check is
reported as `skipped` while the offline package checks can still pass. Hook
checks are guardrails and reminders; they are not complete DLP, permission
enforcement, or marketplace certification.

## Result Semantics

Use separate status values for each validation surface:

| Surface | Missing prerequisite | Runtime failure | Successful run |
|---|---|---|---|
| Offline validation | `failed` when required files are missing | `failed` | `passed` |
| Codex live smoke | `skipped` | `failed` | `passed` |
| Claude live smoke | `skipped` | `failed` | `passed` |

Workflow summaries and reports should include counts for passed, failed,
warning, and skipped checks. A skipped live check must remain visible in logs,
reports, and action outputs.

## Opt-In Workflow Template

The repository includes `.github/workflows/host-smoke-nightly.yml` as an
opt-in maintainer workflow template. It is dispatch-only by default so adding
the file does not enable a remote schedule. A maintainer who wants recurring
nightly evidence can enable or schedule it only through a separate
human-approved repository workflow change.

The workflow accepts explicit `run_codex` and `run_claude` inputs. When a host
is selected, it runs the matching smoke harness with `--isolated-home`, writes
the raw host report under `host-smoke-reports/`, and uploads those reports as
an artifact. Missing host binaries are recorded as `skipped` in the host
report; they are not folded into offline validation success.

The workflow also writes `host-smoke-reports/host-coverage.json` from host
capability metadata. That summary records each host's live smoke support
status, offline parity boundary, skipped live checks, and fallback surface.
Capability metadata remains the source for compatibility claims; workflow
logs are evidence for a specific run only.

The current Codex and Claude smoke modes do not require repository secrets.
If a maintainer later adds authenticated host setup, secret creation and
schedule activation remain manual repository operations outside automation.

## False-Safety Limits

CI and live host smoke checks cannot prove:

- vendor service availability
- marketplace acceptance
- legal, security, or compliance approval
- model quality or deterministic future behavior
- full equivalence across Codex, Claude, and future hosts
- that local operator policies are appropriate for another repository
- that unpublished release artifacts are safe to publish

The authoritative support boundary remains the repository source, schemas,
host capability metadata, approval policy, validation output, and review
evidence.

## Disposable scheduler pilot

**Live status remains untested.** The owner must review this protocol and
approve the exact build, disposable projects, identities, scheduler,
15-minute cadence, start and end times, finite token budget and hard
three-run ceiling per trial. Request a separate operator-run pilot when an
approved environment becomes available. Keep production runners, public
repositories, secrets and real user data out of both trials.

1. Create a fresh synthetic repository and isolated host home for each
   trial. Save the exact candidate digest and sanitized runner settings.
   Run the hourly wizard with the approved pilot cadence configured at the
   host. Verify the generated prompt and binding against fresh scheduler
   readback. Keep the generated project unchanged between public CLI steps.
2. For completion, finish the sole scope phase through verified work and an
   independent phase review. Enter finalization while final review remains
   pending. Expect a single alert, one status-only update and fresh PAUSED
   evidence. Compare all other settings to the original snapshot.
3. For the stall trial, record two different unsuccessful run IDs against
   the same unresolved cause. Confirm no pause at one and a single alert
   and status-only pause at two. Check the original cause and counters.
4. For each trial observe the scheduler through one additional due time.
   Record any extra wake, repeat alert, counter change or repeated dispatch.
   Respect the three-run cap including unexpected wakes. Stop early on a
   changed identity, a limit, a failure or uncertain effects. The operator
   should secure the disposable schedule and reconcile the original intent
   before any retry.
5. Keep a redacted receipt with build, host, dates, trial, actual run count,
   settings comparison, receipt source and revision, extra due-time result,
   budget use and unresolved findings. An acknowledgement or operator
   observation leaves scheduler confirmation open. Investigate any failure
   before claiming support. Carry unverified host behavior to E3.

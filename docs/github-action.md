# GitHub Action Contract

The repository includes a local composite action at
`.github/actions/roadmap-delivery-validate`. The action makes offline
validation and review-evidence checks available from a GitHub Actions checkout
and is wired into repository CI for local validation.

The action is intentionally conservative: it delegates to the existing CLI and
helper scripts, defaults to offline validation, does not require secrets, and
does not run live host smoke checks directly. Current live-host evidence is
handled by `scripts/host_smoke.py` and the dispatch-only
`.github/workflows/host-smoke-nightly.yml` template.

## Source Of Truth

Use Python 3.12 and a trusted copy of the complete framework. The composite
runs `python3 -ISB` and loads the CLI from `$GITHUB_ACTION_PATH/../../../src`.
The consumer needs no pip install, framework scripts or custom import path.
Do not copy the action directory alone. Remote cross-repository `uses:`
certification is pending Roadmap E1.

Primary commands:

```bash
python3 -m roadmap_delivery.cli github-action
python3 -m roadmap_delivery.cli validate
python3 -m roadmap_delivery.cli inspect
python3 -m roadmap_delivery.cli package
python3 scripts/build_adapters.py --check --json
python3 scripts/build_release.py --check --json
python3 scripts/check_release_privacy.py --repo-root .
```

The default action mode is offline and must not require secrets.

## Inputs

| Input | Default | Purpose |
| --- | --- | --- |
| `repo-root` | `.` | Repository checkout to validate. |
| `roadmap-slug` | empty | Roadmap slug for validation and inspection. |
| `automation-id` | empty | Saved automation id when readback is available. |
| `roadmap-path` | from state | Select a roadmap under the consumer root. A conventional filename can supply the slug. |
| `automation-dir` | from slug | Select the directory under the consumer root containing `delivery_state.json`, logs and reviews. |
| `strict` | `false` | Treat validation warnings as blocking when not allowed. |
| `allow-warning` | empty | Comma or newline separated warning codes accepted for this run. |
| `privacy-scan` | `auto` | Scan release inputs in the framework checkout. |
| `adapter-check` | `auto` | Check adapter drift in the framework checkout. |
| `release-check` | `false` | Run local release artifact checks without publication. |
| `review-evidence` | `true` | Report review status. Disabling reporting does not relax validation. |
| `report-format` | `text` | `text` or `json` report output. |
| `report-file` | temporary | Explicit destination relative to the consumer root. |
| `live-host-smoke` | `false` | Reserved action-level opt-in. Use the host-smoke workflow for current live Codex or Claude smoke evidence. |
| `live-hosts` | empty | Reserved list such as `codex,claude`; current live smoke selection happens in the host-smoke workflow inputs. |

Strict mode is opt-in. Future live-host inputs must stay opt-in. Missing live
prerequisites must be reported as skipped, not passed.

For custom layouts, pass `roadmap-path` and `automation-dir` together. Keep
review references relative to the consumer root. Framework checks run only
when that root is the checkout supplying the Action. In a separate consumer,
`auto` reports `not-requested`; forcing a framework check with `true` fails
with `framework_check_unavailable`.

## Outputs

| Output | Meaning |
| --- | --- |
| `validation-status` | `passed`, `failed`, or `blocked`. |
| `warnings-count` | Number of warning findings reported by the CLI. |
| `errors-count` | Number of error findings reported by the CLI. |
| `review-evidence-status` | `present`, `missing`, `not_due`, `not-requested`, or `blocked`. |
| `adapter-status` | `passed`, `failed`, or `not-requested`. |
| `privacy-status` | `passed`, `failed`, or `not-requested`. |
| `release-status` | `passed`, `failed`, or `not-requested`. |
| `live-host-status` | `not-requested` or `skipped`. |
| `skipped-live-hosts` | Comma separated host names skipped with reasons in the report. |
| `report-file` | Path to the text or JSON report written by the action. |

## Failure Semantics

New deliveries without a review due report `not_due`. Once a review is due,
`last_review.file` must identify a matching Markdown review in this delivery's
`reviews/` directory. Missing required evidence returns exit 1 with
`review_artifact_missing`. Unallowed warnings block strict runs.

The action must distinguish:

- validation errors
- validation warnings
- missing review evidence
- skipped live host checks
- failed live host checks
- release or privacy guardrail failures

An enabled live check that cannot start because prerequisites are missing is
`skipped`. An enabled live check that starts and fails is `failed`. Neither
case may be folded into a generic offline validation pass.

## Workflow Shape

After checking out the consumer at `project` and a separately trusted framework
at `tools/roadmap-delivery`, use these steps with read-only contents permission.
Keep the validator outside the consumer's untrusted pull request.

```yaml
steps:
  - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5.6.0
    with:
      python-version: '3.12'
  - uses: ./tools/roadmap-delivery/.github/actions/roadmap-delivery-validate
    with:
      repo-root: project
      roadmap-slug: example-roadmap
      report-format: json
```

Repository CI uses the demo as an offline target and checks the framework separately. The
workflow allows only known local validation warnings such as missing saved
automation config, current branch mismatch, and dirty worktree evidence from
local phase delivery. This does not enable remote scheduled workflows or
publication.

## Report Contract

The action writes a report file in `text` or `json` format and exposes the
outputs listed above. The JSON report includes command results for the
underlying CLI and helper script calls so reviewers can distinguish validation
errors, warnings, review evidence, adapter drift, privacy findings, release
checks, and skipped live host requests. It also includes host coverage metadata
from `host-capabilities/` so action evidence and compatibility claims can be
reviewed together without treating skipped live smoke checks as passed.

The action behavior is also available as a local CLI command:

```bash
python3.12 -m roadmap_delivery.cli github-action \
  --repo-root examples/demo-roadmap \
  --roadmap-slug demo-roadmap \
  --report-format json --json
```

Run this example from the trusted framework root. Keep reports private.

## Non-Goals

The action must not:

- create repository secrets
- enable remote schedules
- publish a GitHub Marketplace action
- publish packages or releases
- push branches or promote to `main`
- install or sync global Codex skills or Claude plugins
- require live Codex or Claude host access for default validation
- claim CI can guarantee compliance, security, or runtime safety

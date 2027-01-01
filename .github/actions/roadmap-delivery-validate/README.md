# Roadmap Delivery Validate Action

Use Python 3.12 and a trusted checkout of the complete Action repository.
The composite loads its own source tree relative to `GITHUB_ACTION_PATH`.
Validation works offline against a separate consumer checkout without pip,
a caller import path or framework scripts. Remote cross-repository `uses:`
certification is pending Roadmap E1.

## Local checkout example

Place the consumer in `project` and a separately reviewed copy of the framework
in `tools/roadmap-delivery`. Keep the Action outside untrusted PR contents.
The example assumes these directories have already been checked out.

```yaml
permissions:
  contents: read
steps:
  - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5.6.0
    with:
      python-version: '3.12'
  - uses: ./tools/roadmap-delivery/.github/actions/roadmap-delivery-validate
    with:
      repo-root: project
      roadmap-slug: team-roadmap
      report-format: json
```

## Inputs

| Input | Default | Purpose |
| --- | --- | --- |
| `repo-root` | `.` | Consumer directory relative to the working directory. |
| `roadmap-slug` | empty | Look up a delivery in the usual automation directories. |
| `automation-id` | empty | Optional local readback ID. Without another selector, remove a trailing `-delivery` to infer the slug. |
| `roadmap-path` | from state | Explicit roadmap to read under the repository root. A conventional filename can supply the slug. |
| `automation-dir` | from slug | Directory under the repository root containing `delivery_state.json`, the log and reviews. |
| `strict` | `false` | Fail on unallowed validation warnings. |
| `allow-warning` | empty | Comma or newline separated warning codes allowed in strict mode. |
| `privacy-scan` | `auto` | Check framework release inputs. |
| `adapter-check` | `auto` | Check framework adapter generation. |
| `release-check` | `false` | Check framework release reproducibility locally. |
| `review-evidence` | `true` | Report review status. Turning reporting off still enforces validation. |
| `report-format` | `text` | Write a `text` or `json` report. |
| `report-file` | temporary | Explicit destination, resolved relative to the consumer root. |
| `live-host-smoke` | `false` | Reserved. A request reports a skip. |
| `live-hosts` | empty | Comma separated host list for the reserved input. |

Use `automation-dir` with `roadmap-path` for custom layouts. Keep review
references relative to the consumer root. Framework checks run only when
`repo-root` is the framework checkout supplying the running code. In a
consumer, auto skips these checks and an explicit true fails with
`framework_check_unavailable`. A matching filename cannot enable execution.

## Outputs

| Output | Values |
| --- | --- |
| `validation-status` | `passed`, `failed`, or `blocked` |
| `warnings-count` | Validation warning count |
| `errors-count` | Validation and unavailable check error count |
| `review-evidence-status` | `present`, `missing`, `not_due`, `not-requested`, or `blocked` |
| `adapter-status` | `passed`, `failed`, or `not-requested` |
| `privacy-status` | `passed`, `failed`, or `not-requested` |
| `release-status` | `passed`, `failed`, or `not-requested` |
| `live-host-status` | `not-requested` or `skipped` |
| `skipped-live-hosts` | Comma separated skipped live host reasons |
| `report-file` | Path to the report |

A new delivery with no review due reports `not_due`. Review or fix stages,
completed deliveries, recorded iterations, prior delivery or a recorded
review require the specific artifact in `last_review.file`. The file must be
a regular Markdown review under the selected project's `reviews/` with a
valid verdict and matching review metadata. Missing required evidence returns
exit 1 and `review_artifact_missing`. An empty directory can also produce a
warning in strict mode.

The Action writes framed values to `GITHUB_OUTPUT`. Without explicit paths
it uses runner temporary storage or private temporary directories. JSON reports
include command results and validation diagnostics. Keep them private.
For local CLI use from the trusted framework checkout, run
`python3.12 -m roadmap_delivery.cli github-action --repo-root examples/demo-roadmap --roadmap-slug demo-roadmap --json`.

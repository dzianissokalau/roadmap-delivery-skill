# Release Notes 0.3.1

This local candidate lets contributors run focused tests without a scheduler,
private run history or paid account. The CI example uses the committed demo.
The local Action checks the referenced review when one is due and loads its
own validator. See the [Action contract](github-action.md) for defaults
and an offline consumer example.

## Upgrading a checkout

Back up any historical automation records you need before updating. Git may
remove previously tracked files in another checkout. Nine historical projects
now expose summaries and per-project ignore rules. Earlier Git revisions
still contain machine paths. The current snapshot scan cannot establish
that the history is clean. No history was rewritten.

Pause receipts now require a matching host snapshot with explicit
`evidence_kind: confirmed_by_host`, source and revision. Older PAUSED receipts
need fresh readback, not a new label. Record a human UI check separately as
`attested_by_operator`. See the [runtime contract](runtime-control-contract.md).

## Release Artifacts

Each archive has the Apache-2.0 LICENSE at its root. Use the source archive
for a rebuild and a Git checkout for the test suite.

| Archive | Contents |
|---|---|
| `roadmap-delivery-0.3.1-source.tar.gz` | Build sources and direct packages |
| `roadmap-delivery-cli-0.3.1.tar.gz` | Installable Python source |
| `roadmap-delivery-codex-skill-0.3.1.tar.gz` | Codex skill and runtime |
| `roadmap-delivery-claude-plugin-0.3.1.tar.gz` | Claude plugin and runtime |
| `roadmap-delivery-generic-markdown-pack-0.3.1.tar.gz` | Documentation pack |
| `roadmap-delivery-schemas-0.3.1.tar.gz` | JSON schemas |

The builder also writes `roadmap-delivery-0.3.1-manifest.json` and
`roadmap-delivery-0.3.1-checksums.sha256`. Rebuild after any input change.

## Local Verification

Use a Git checkout and Python 3.12 with pip, setuptools 68 or later and wheel.
The editable installation needs an active virtual environment.

```bash
python3.12 -m pip install --no-index --no-deps --no-build-isolation -e .
roadmap-delivery version
python3.12 -m unittest tests.test_quality_gates tests.test_portable_install -v
python3.12 -m unittest discover -s tests -v
python3.12 scripts/build_adapters.py --check --json
python3.12 scripts/build_codex_package.py --check --json
python3.12 scripts/build_release.py --check --json
python3.12 scripts/check_release_privacy.py --repo-root . --surface tracked --exclude-fixture tests/test_privacy_sanitization.py --json
git diff --check
git status --short
python3.12 scripts/build_release.py --output-dir dist --json
(cd dist && shasum -a 256 -c roadmap-delivery-0.3.1-checksums.sha256)
```

The check builds twice. On a clean checkout, expect no Git changes. Review
the six archives separately with the bundle scanner before distribution.

## Limitations

Python 3.12 (`>=3.12,<3.13`) on a cooperative POSIX filesystem is required.
Python 3.11, 3.13 and 3.14 remain unqualified pending B5. Remote GitHub
Action certification is pending E1. Live scheduler behavior needs separate
evidence. Offline tests cannot confirm an actual pause.

Six expected failures in `tests/test_baseline_regressions.py` track open
runtime defects. Treat any additional failure or unexpected success as a
reason to investigate.

| Owner | Test | Observed limitation |
|---|---|---|
| B1 | `test_r01_b1_matching_first_activation_reconciles` | The hourly wizard can leave the runner unbound on first activation. |
| B1 | `test_r01_b1_hourly_stalls_request_pause` | A manual binding can suppress the hourly stall pause request. |
| B2 | `test_r02_b2_public_validator_rejects_all_four_by_exact_code` | Status disagreement and missing verification checks can evade validation. |
| B2 | `test_r03_b2_runtime_accepts_equivalent_demo_declarations` | The verdict parser can miss equivalent demo declarations. |
| B2 | `test_r08_b2_rejected_effort_leaves_no_partial_state` | Rejected reasoning effort can leave partial wizard output. |
| B2 | `test_r09_b2_t10_non_goals_and_examples_are_not_requests` | Preflight can mistake examples or non-goals for requests. |

The optional Codex and Claude binary help tests skip when their executables
are unavailable. The migration diagnostic requires a separate older interpreter.
The [quickstart](quickstart.md) allows six setup warnings only for a new scaffold.
Check runner binding, approval requests and verification evidence manually.

## Publication Boundary

Independent review of the final tree and a human release decision are required. These
instructions build local files only. A tag, push, upload, installed skill
update or change to a real scheduler requires separate authorization.

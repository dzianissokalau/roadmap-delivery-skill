# Release Notes 0.4.0

This local candidate changes the path from setup to completion. A cadence
creates pending intent. Use `bind-runner` with fresh host evidence before
starting scheduled work. Manual use needs no scheduler. A matching activation
preserves counters. Review and verification must agree before advancement.

## Upgrading a project

Keep your state, journal, immutable verification outputs and reviews together.
Replace each package as a unit. Review saved prompts separately using the
[migration guide](migration-guide.md). Do not overwrite older evidence.
A delivered last phase enters finalization. The safety pause is independent
of final review and promotion. Only a fresh matching scheduler observation
confirms a pause. Operator observations and acknowledgements remain separate.
After an authorized model change, keep the entire verified retarget state
update, including its binding. Preserve the digest and project-local log of
every passing command, with an explicit zero exit code. Reverify incomplete
records instead of inventing missing evidence.

## Release Artifacts

Each archive has the Apache-2.0 LICENSE at its root. Use the source archive
for a rebuild and a Git checkout for the test suite.

| Archive | Contents |
|---|---|
| `roadmap-delivery-0.4.0-source.tar.gz` | Build sources and direct packages |
| `roadmap-delivery-cli-0.4.0.tar.gz` | Installable Python source |
| `roadmap-delivery-codex-skill-0.4.0.tar.gz` | Codex skill and runtime |
| `roadmap-delivery-claude-plugin-0.4.0.tar.gz` | Claude plugin and runtime |
| `roadmap-delivery-generic-markdown-pack-0.4.0.tar.gz` | Documentation pack |
| `roadmap-delivery-schemas-0.4.0.tar.gz` | JSON schemas |

The builder also writes `roadmap-delivery-0.4.0-manifest.json` and
`roadmap-delivery-0.4.0-checksums.sha256`. Rebuild after any input change.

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
(cd dist && shasum -a 256 -c roadmap-delivery-0.4.0-checksums.sha256)
```

The check builds twice. It rejects untracked release inputs. For uncommitted
work, check an isolated Git inventory containing exactly the approved product
files, including additions. Do not stage private planning or runner records.
On a clean checkout, expect no Git changes. Review
the six archives separately with the bundle scanner before distribution.

## Limitations

The installer allows Python 3.11 through 3.14. Offline qualification covers
only macOS arm64 with CPython 3.12.16. Linux, other interpreter builds and
other architectures remain unverified. Windows path parsing does not provide
native locking. Use cooperative POSIX locks and a trusted PATH for hooks.
See the [compatibility matrix](compatibility.md) and
[Claude launch instructions](installing-claude.md).

The six historical baseline cases now run as assertions. Simulated scheduler
transitions and help output provide no live host certification. Remote Action
validation and live pause trials remain outstanding. Earlier Git history may
still contain machine paths. A clean candidate scan covers only its inputs.

## Publication Boundary

This candidate is local. It carries no authorization to publish archives,
promote a branch, tag a release, modify live schedules or sync installed
copies. Independent review and separate human approval remain outstanding.

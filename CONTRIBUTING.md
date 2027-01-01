# Make a small change

You can fix a typo, improve an example or add a regression test with Git,
Python 3.12 and a POSIX shell. No paid account, saved automation or historical
run data is required. Use a normal Git checkout for the tests.

The offline reference is macOS arm64 with CPython 3.12.16. The CI matrix
covers intended checks for Python 3.11 through 3.14 on Linux and macOS.
Only the [documented pair](docs/compatibility.md) has qualification evidence.

## First check

If you already have the checkout, start at the virtual environment step.
Cloning needs access to the repository. The focused check runs offline.

```bash
git clone https://github.com/dzianissokalau/roadmap-delivery-skill.git
cd roadmap-delivery-skill
python3.12 -m venv .venv
. .venv/bin/activate
python3.12 -m unittest tests.test_quality_gates -v
git status --short
```

Expect a passing suite and no status lines on a fresh checkout. Change one
thing and rerun the relevant check. For example, a privacy rule change needs
`python3.12 -m unittest tests.test_privacy_sanitization -v` and a synthetic
example of the case it catches. Check `git diff --check` and review the diff.

## Install the CLI or run the full suite

In the active environment, provide pip, setuptools 68 or later and wheel.
For an offline setup, point `WHEELHOUSE` at local Python 3.12 wheels including
their dependencies. Skip the first command if the build tools are installed.

```bash
python3.12 -m pip install --no-index --find-links "$WHEELHOUSE" 'setuptools>=68' wheel
python3.12 -m pip install --no-index --no-deps --no-build-isolation -e .
roadmap-delivery version
python3.12 -m unittest discover -s tests -v
git status --short
```

Expect `roadmap-delivery 0.4.0` on this candidate. Only your intended changes
should appear. All six historical regression cases must pass. Investigate
every failure and unexpected success. Optional binary help checks and the
independent skill evaluation can be skipped when unavailable. See the
[release notes](docs/release-notes-0.4.0.md) for qualification limits.

## Send a focused patch

Edit source files first. For packaged inputs, regenerate with
`python3.12 scripts/build_adapters.py --write --json`, inspect the changes
and [check the snapshots](docs/contributor-workflow.md#generated-files).
Include the commands you ran and their results in the pull request. Remove
personal paths, tokens and raw logs from examples.

Use [issue forms](https://github.com/dzianissokalau/roadmap-delivery-skill/issues/new/choose)
for installation help, bugs and documentation gaps. Response times vary.
Follow [private disclosure guidance](SECURITY.md) for security concerns.

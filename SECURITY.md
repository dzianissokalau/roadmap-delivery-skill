# Security Policy

## Supported Versions

Report issues against the current 0.3.x source line, including the 0.3.1
candidate, on Python 3.12. Include the revision you tested. Older revisions
have no separate maintenance commitment.

The tools assume a trusted workstation and cooperating writers on a POSIX
filesystem. Local locks, checksums and policy files cannot protect evidence
from another writer with the same access. Review code and hooks before use.
Keep untrusted consumer content separate from the trusted Action checkout.

## Reporting A Vulnerability

Use [private vulnerability reporting](https://github.com/dzianissokalau/roadmap-delivery-skill/security/advisories/new)
if enabled. If unavailable, use the documentation issue form to request
a private contact. Share only that request publicly. Wait for a private
channel before sending any technical details.

In private, include the following information.

- affected file paths or package versions
- impact and reproduction steps
- whether credentials, local automation state, or release artifacts are exposed
- a safe redacted example when evidence includes private data

## Unsafe Automation Surfaces

Treat these surfaces as sensitive before release or external publication:

- saved Codex automation configuration and prompts
- local `automation/<roadmap-slug>/` state, logs, alerts, and reviews
- operator-local paths, usernames, machine names, and temporary directories
- repository remotes that reveal private organization or fork names
- credentials, tokens, cookies, API keys, and private keys
- generated release bundles and any manually copied install package

Keep raw records out of release archives. Older Git revisions retain paths
from historical deliveries. A clean current snapshot does not erase them.
If a real credential appears, stop sharing the material, notify the owner
privately and arrange revocation without copying the value into a report.

## Secret Handling

Do not commit secrets to roadmaps, reviews, automation logs, tests, examples,
or generated packages. Use environment variables or the hosting platform's
secret store for credentials. Redact local paths and operator names before
copying automation evidence into issues, pull requests, or release notes.

Run the release privacy scanner before publication:

```bash
python3 scripts/check_release_privacy.py --repo-root .
python3 scripts/check_release_privacy.py --repo-root . --surface tracked \
  --exclude-fixture tests/test_privacy_sanitization.py --json
```

The second command reads the Git index and excludes only two synthetic
assertions. Inspect the proposed files and scan the final bundles separately.
The scanner detects common patterns and can miss sensitive content.

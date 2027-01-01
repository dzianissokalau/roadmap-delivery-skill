# Review Artifact Template

Use this shape for phase review files.

```markdown
# <Roadmap Name> Phase N Review - Iteration M

Reviewed at: YYYY-MM-DDTHH:MM:SSZ
Roadmap: `roadmaps/<roadmap-file>.md`
Phase: Phase N - Name
Branch: `<phase-branch>`
Reviewer context: <fresh-context-or-same-context-limitation>
Provenance: unknown

## Findings

- [P1] ...

## Missing Tests Or Checks

- ...

## Finding Disposition

- [P1] finding summary: fixed | deferred | rejected | blocked

## Verification Evidence

- `command`: passed | failed | not run

## Residual Risks

- ...

## Verdict

blocked
```

Set the final verdict to one lowercase value, `delivered`, `needs-fix` or `blocked`. Replace the example after verification.
Replace `unknown` with the exact provenance token from the verifier. Lite accepts `self_review` or
`human_review`; Strict accepts `separate_agent`, `fresh_context_dispatched`,
`human_review` or `human_waiver`. Context is explanatory prose. A label does
not replace the required independent receipt or scoped human waiver.

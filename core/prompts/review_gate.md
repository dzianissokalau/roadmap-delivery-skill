# Review Gate Prompt Fragment

After implementation and verification, write a fresh skeptical review artifact
before phase advancement. Advance only when acceptance criteria are satisfied,
required verification passed after the final change, the verdict is exactly
`delivered`, and roadmap/state/log/review evidence agree. If the verdict is
`needs-fix`, fix only current-phase findings and rerun verification. If the
verdict is `blocked`, record the blocker and stop.

Record the reviewed phase, file and verdict in delivery and review/fix state.
Use a single explicit verdict. Ignore quotes and fenced examples. Conflicting
declarations block advancement. Record each verification command and status
in last_verification.checks. Final verification also needs a local output_file.
Missing review or verification evidence must never delay the safety pause.

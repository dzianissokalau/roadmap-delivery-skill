# Network Blocker Remediation Reference

## Core Contract

Check the phase requirements, approval policy and host restrictions first.
Respect a network restriction immediately. Never bypass it or probe for
alternate access through another tool, process or execution environment.

1. Identify the required input or check. If the phase is offline, use its
   approved fixtures and run the local checks. Report any untested integration.
2. For a required external input, look for a permitted local copy with the
   expected revision and provenance. Verify it before use. A simulation cannot
   satisfy a live acceptance criterion.
3. If access is prohibited or unavailable and local evidence is insufficient,
   record a permission-gated blocker. Name the affected criterion and the
   smallest missing input or permission. Keep secrets and raw responses out of
   logs. Credentials and external account use require separate approval.
4. After a change in access or evidence, refresh preflight and repeat the
   affected check within the approved scope. Clear the original blocker only
   when the result proves it resolved. Preserve earlier failures in the log.

## Host Adapter Boundary

Report host restrictions and the approved way to request access. Leave host
configuration unchanged. A transient service failure may be retried only
within the host's rules and the phase's retry budget.

# Deployments and rollbacks

## Before touching the target

- Distinguish a plan, a status check and an instruction to change the environment. Keep planning and observation read-only. Use `neumann dial deployment` for teaching preferences. Only act within the user's request and the team's release permissions.
- Identify the service, environment, region or cluster if relevant, and immutable build ID or digest. Never guess a target from a default context or translate “latest” into a release without checking the exact artifact.
- Read the current runbook through an approved tool. Check the live target, any existing run, required tests and approvals, success criteria, stop conditions and recovery procedure. Resolve discrepancies with the owner before acting. If access is missing, give the owner the exact check or action needed.

## Follow one run

1. Use the approved release pipeline and its normal gates. Never bypass a gate. When a matching run already exists, follow it. After a timeout or an interrupted session, reconcile the run and target state before considering a retry. If acceptance is unknown, stop and report that uncertainty.
2. For an active rollout, record an approved run link, current stage and next check in the task note. Keep credentials, signed URLs, logs, metrics and user data out. Check the run again on resume. Promise background monitoring only when an approved monitor is actually running.
3. If a gate fails, report the failed stage and follow the runbook's stop or escalation procedure. A rollback needs its own authorized scope, known target revision and verification. Never retry or roll back solely because a check timed out.
4. For an execution request, verify the intended revision is serving on the requested target and that the runbook's health checks passed. Report any missing evidence. A queued job, a successful build or a successful rollback cannot establish that the requested new version is live.

## Hand off

Record the actual outcome separately from the task status. A status inquiry can be answered while the rollout remains pending. Never close an existing deployment task on that basis. Summarize the evidence, next check and responsible person. If the user expressed uncertainty about a concept such as `[[rollout-policy]]`, capture it under **Learning gaps** for the Mentor. A missing permission alone says nothing about the user's knowledge.

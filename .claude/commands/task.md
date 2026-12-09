---
description: Start a SPEC task following the repo workflow
argument-hint: <issue> <task-id> <slug>, then task-specific requirements
---
Arguments: $ARGUMENTS
The first three words are the GitHub issue number, the SPEC task id and the branch slug. Everything after them is this task's requirements.

Follow the workflow in CLAUDE.md: move the issue to In Progress, branch task/<task-id>-<slug>, PR body "Closes #<issue>", tick SPEC.md and update the matching docs/stages/stage-N-*.md in the same PR, add an ADR for any design decision, and put low-severity reviewer findings into one "[<task-id> follow-up]" checklist issue.
Read SPEC.md, CLAUDE.md, the stage doc and docs/decisions/ first, plus the code the requirements mention.
Show the plan first and write no code until I approve it.
When done, report: PR number, branch, test count, check.sh/CI result, reviewer findings with severity, and anything I must run myself.

---
description: Start or pick up an xreview spec review from any conversation, then carry your words to both reviewers at each stop.
argument-hint: <review-name> [--timeout <minutes>]
disable-model-invocation: true
allowed-tools: Bash(xreview *)
---

# Pick up a cross-model spec review

Review name: $0
Arguments: $ARGUMENTS

This picks up a review that `/xreview:spec-review` prepared, from any conversation. If no review name was passed to this command, ask the user for it and stop. The only option, after the review name, is `--timeout <minutes>`. If the arguments hold anything else, tell the user that, and stop.

First run `xreview prompt --template shared/protocol` and follow it. Then run `xreview prompt $0 --template shared/messenger` and follow it for the rest of this review, starting with `xreview run $0`, plus `--timeout <minutes>` if it was passed. That command starts the review, picks it up where it stopped, or reports the stop it's at.

---
description: Session A. Run a Claude and Codex review of the commits after a base commit, then carry your words to both reviewers at each stop.
argument-hint: <base-commit> [--test-plan <path>] [--no-decision-rounds] [--claude-model <model>] [--claude-effort <level>] [--timeout <minutes>]
disable-model-invocation: true
allowed-tools: Bash(xreview *)
---

# Cross-model code review (Session A)

Base commit: $0
Arguments: $ARGUMENTS

You are the session that wrote the code under review. The review covers the commits after the base commit, through HEAD. If no base commit was passed to this command, ask the user for one and stop. There is no default. The options, after the base commit, are `--test-plan <path>`, `--no-decision-rounds`, `--claude-model <model>`, `--claude-effort <level>` and `--timeout <minutes>`. If the arguments hold anything else, tell the user that, and stop.

First run `xreview prompt --template shared/protocol` and follow it.

1. Find this work's test plan, the file recording how it was tested. If `--test-plan` was passed, use its path and go to step 2. Otherwise tell the user: "Looking for this work's test plan before the review starts. If I need you, I'll ask momentarily." Then look, in this order: a path the spec names, if the work was built from a spec; what you know from writing the work; the project's instruction files; and, only if the work was built from a spec, a search by file name that includes git-ignored files (test plans often are), with your Glob tool if you have it or else `find`, leaving out `.reviews/`, `.git/` and dependency folders. Don't assume a folder. Use a plan only if it belongs to this work: it names this work's spec, as a tdd plan's title does, or, for a plan in another format, the spec or the code these commits change. If more than one plan fits, list them for the user and ask which to use. If the work was built from a spec, the project's process calls for a test plan, and you found none, tell the user where you looked and ask for the plan's path or whether to continue without one. In either case, if you have PushNotification, load it if needed and send a one-line push saying the review is waiting for an answer about its test plan. Then stop until the user answers, and go on to step 2 with the path they give, or without one.
2. Run `xreview prepare $0`, adding `--test-plan "<path>"` if you have a test plan's path. If it fails, show the error and stop. Otherwise show the user its summary, without asking for confirmation. The summary's heading gives the review name, `<name>`.
3. Run `xreview prompt <name> --template code/reviewer-prompt-guide` and follow it. Write the prompt to `.reviews/<name>/reviewer-prompt.md`. The file contains only the prompt, with no preamble.
4. Run `xreview prompt <name> --template code/claude-handoff-guide` and follow it. Write the handoff to `.reviews/<name>/claude-handoff.md`.
5. Run `xreview check <name>`. If the prompt check fails, rewrite `reviewer-prompt.md` so it contains the Simplification block word for word, and run the check again. If it still fails, or another check fails, show the failure and stop.
6. Run `xreview prompt <name> --template shared/messenger` and follow it for the rest of this review, starting the review with `xreview run <name>`, plus any of those options that were passed other than `--test-plan`.

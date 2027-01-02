# Changelog

All notable changes to this project will be documented in this file.

The format is based on **Keep a Changelog** (https://keepachangelog.com/en/1.1.0/),
and this project adheres to **Semantic Versioning** (https://semver.org/).

## [0.8.1] - 2027-01-01

### Fixed

- **Other sessions' scratchpads**: Claude Code 2.1.358 keeps interactive and VS Code sessions' scratchpads in one shared folder, which Session B could read, Session A's included. Session B now can't, unless the handoff or your messages name a file or folder there.
- **Session A's variables**: Four more variables that Claude Code 2.1.358 sets in Session A no longer reach Session B or Codex. One of them made Session B register itself with Session A.

## [0.8.0] - 2026-12-29

### Added

- **A folder Codex can write to, on macOS** — Codex runs under a permission profile, `xreview-codex-reviewer`, that lets it write only to its own folder for the review, in `~/Library/Caches/xreview-codex-reviewer/`. It can now run the tests and the riskiest wrong versions of the code itself, in a copy of the commit, instead of labeling them not run. The repo stays read-only, and Codex's shell has no network access.
- **Codex's sandbox checks** — At the first Codex call of each `xreview` command, `xreview` checks, with no model call, that Codex's sandbox refuses a write to the repo and that no config file has added write rules to its profile or reopened a path it denies. If either fails, the run stops with exit 3: retrying after a fix gives Codex its folder, and retrying as is finishes the review with Codex read-only and without its read limits, which `xreview` reports.
- **`task check-codex`** — Checks the real `codex` against a stand-in model, with no credits, for use after a Codex update.

### Changed

- **What Codex can read, on macOS** — Codex can't read `.reviews/`, other reviews' Codex folders, Claude Code's records, Codex's other sessions, your temp folder, or common credential files, unless the handoff, your messages or Codex's prompt name a file.
- **Session B and credential files** — Session B can't read or write Codex's folders, blocks more credential files for both its shell commands and its file tools, and refuses the usual Keychain and `gh` token commands.
- **Codex's environment** — It no longer includes the variables of the Claude session that started the review.
- **Paths with spaces** — A path in backticks is shared whole, spaces included, and an unquoted path followed by a space and more of a path isn't shared, so a file whose name merely starts the same is no longer shared by mistake.
- **A push when a call fails** — With PushNotification, Session A sends one push when a command stops with exit 3.
- **Read-only Codex where it was** — Reviews prepared before 0.8.0, and every review on Linux, run Codex read-only as before.

### Removed

- **Opening a reviewer at your desk** — `xreview status` no longer lists commands that open Session B or Codex directly at a stop.

## [0.7.0] - 2026-12-25

### Added

- **`--test-plan <path>`** — Gives a code review the work's test plan, on `/xreview:code-review` and `xreview prepare`. `prepare` refuses a path that isn't a file, and its summary shows the plan, or "none".
- **Test-plan checks for both reviewers** — In a code review, both reviewers try the riskiest wrong versions of the code against the tests, and check one expected value in the tests guarding them against a source independent of the code. With a test plan, they challenge an accepted gap only when the changes introduce or alter its consequences, and only with a concrete consequence, report open owed checks that concern the changes, and report tests the reviewed commits changed since their latest recorded state. A proposed fix strengthens an existing test first, and a new test must name the mistake no existing test can catch. Any plan format works. If your project's own instructions ask reviewers to check a test plan's accepted gaps or owed checks, remove that part, so the reviewers don't get two versions.

### Changed

- **Session A looks for the test plan first** — Before preparing a code review, Session A looks for the work's test plan and passes what it finds, using a plan only if it names this work's spec or changed code. If more than one fits, or the work came from a spec, your project's process calls for a test plan and none turns up, it asks you before starting. While the review runs, it leaves the test plan alone; during `/xreview:code-implement`, it notes in the plan any gap a fix closes, owed check it settles or test it changes.
- **Codex's first message has a second part** — The runner adds the test-plan checks after the prompt Session A wrote, so `reviewer-prompt.md` no longer holds the whole message; the transcript does.

## [0.6.0] - 2026-12-13

### Added

- **`--timeout <minutes>`** — Sets how long each reviewer call may run, from 1 to 240 minutes, on `xreview run`, `ask-claude`, `ask-codex`, `rank` and `finalize`, and in `/xreview:code-review`, `/xreview:spec-review` and both resume skills. The review keeps it for its later calls, and giving it again, as on a retry, changes it. At a stop, say "retry with 90 minutes".

### Changed

- **Reviewer calls get 60 minutes** — Up from 40, for both Session B and Codex.
- **A timed-out call says how to give it more time** — Its message names `--timeout`, and for Session B's turns after its first, says that a retry resumes Session B's conversation.
- **Status shows the limit** — While a reviewer works, `xreview status` shows its time limit beside the time so far.

## [0.5.0] - 2026-12-02

### Changed

- **Session B reviews on its own first** — In code and spec reviews, Session B's first turn looks for problems on its own, from the handoff, while Codex reviews. Neither sees the other's review until both are done; then Session B rebuts Codex's review in its second turn. A code review's first message to Session B changed on purpose.
- **One failed first review keeps the other** — If Codex's review or Session B's own review fails, the other finishes and is kept, and a retry sends only the one that failed.
- **Status shows both reviewers** — While Codex and Session B review side by side, `xreview status` shows each one's time, tool count and last actions.

### Fixed

- **Stash advice in spec reviews** — When other tracked files have uncommitted changes, a spec review names only those files to stash, so a plain `git stash` can't take the spec's own edits with it.
- **A failed Codex turn is failed, not uncertain** — When Codex reports that its turn failed, the call exits 3, and a plain rerun retries it.
- **Codex's error is shown** — A failed Codex call's message ends with the last error Codex reported, which it may not print on stderr.

## [0.4.0] - 2026-11-28

### Added

- **Spec review** — `/xreview:spec-review <spec-path>` runs the Claude and Codex debate on one spec, against the code it builds on, with the developer's spec review prompts. The spec can be tracked or untracked, in the repo or in another folder or repo. A copy saved at the start is what the review covers, and a change to the spec, HEAD or a tracked file ends its stops.
- **`/xreview:spec-resume <review-name>`** — Picks up a spec review from any conversation.
- **`/xreview:spec-revise <review-name>`** — Makes the Decided Plan's edits to the spec, adds its deferred items, and records Final Changes. It never stages or commits.
- **`xreview prepare --spec <path>`** — Starts a spec review from the command line.

### Changed

- **Reviews record their type** — `state.json` has a `type`. A review started on 0.3.0 has none and runs as a code review.

## [0.3.0] - 2026-11-18

### Added

- **One-session review** — `/xreview:code-review <base-commit>` runs the whole review from the session that wrote the code, through `xreview run` in the background: Codex's review, a sandboxed headless Claude session's rebuttal, Codex's response, Claude's plan and a first ranking round. At each stop, the session only carries the developer's exact words to both reviewers.
- **`/xreview:code-resume <review-name>`** — Picks up a review from any conversation.
- **Stop commands** — `xreview status`, `ask-claude`, `ask-codex [--decisions]`, `rank` and `finalize`.
- **`--claude-model` and `--claude-effort`** — Set the second Claude session's model and effort.
- **Recovery** — A rerun after an interruption waits for a live reviewer or reuses a finished answer. A call that may have run (exit code 4) is sent again only with `--retry-uncertain`.

### Changed

- **BREAKING** — **Install name is now `xreview@xreview`** — The repo and its marketplace are renamed `xreview`. Remove the `cross-model-review-loop` marketplace, add `betsyhcamp/xreview`, and install `xreview@xreview`.
- **BREAKING** — **The second Claude session needs Claude Code's sandbox and Auto mode** — It has only read, shell and web tools and can't write to the repo. Without the sandbox or Auto mode, the review stops before calling Codex (exit code 3).
- **Blind ranking is enforced** — Codex ranks first, and Claude's ranking turn can't read Codex's ranking.
- **The plugin has a version** — GitHub installs update only when a release raises it.
- **`code-implement` commit subjects** — Each group's title follows the repo's prefix, with no review labels.

### Removed

- **BREAKING** — **`code-prepare` skill** — `/xreview:code-review` now does its work and takes a base commit, not a review name.
- **BREAKING** — **`xreview start` and `xreview continue`** — Replaced by `xreview run` and the stop commands.

## [0.2.0] - 2026-11-08

### Added

- **`--no-decision-rounds`** — Skips Codex's ranking; the plan ends with Claude's own ranked options.
- **Find out first** — Both models read code, run harmless checks or search public sources before asking the developer.
- **Blocked decisions** — Options name what only the developer knows. An unanswered blocked decision is deferred unchanged.

### Changed

- **The first ranking round runs automatically** — After the plan, both models rank options for every open decision. Later rounds run on request.
- **Merged options replace the top-pick comparison** — Claude merges both rankings into one ranked set, each option tagged by source, with pros, cons and a recommendation.
- **The open-decision list has no options** — It describes each decision without hints, so Codex proposes its own options.
- **Finalizing** — Unanswered decisions take the latest recommendation.

## [0.1.0] - 2026-10-10

### Added

- **xreview plugin** — Codex reviews the committed changes, a fresh Claude session rebuts, Codex responds, and Claude writes a plan. After the developer decides the open items, Claude implements it as one commit per group. The repo is its own marketplace.
- **Skills** — `code-prepare` writes Codex's prompt and a handoff; `code-review` runs the review, optional decision rounds and the Decided Plan; `code-implement` makes one commit per plan group, then runs the tests.
- **Runner** — `bin/xreview` (Python 3.10+, standard library only) with `prepare`, `check`, `start`, `continue`, `prompt` and `append`. Each review keeps an append-only Markdown transcript in `.reviews/<name>/`.
- **Codex adapter** — Read-only sandbox, one resumed session for every exchange. A response is rejected if its event stream is malformed, it comes from a different session, or HEAD or a tracked file changed during it.

<!--
Guidelines:
- Keep entries user-facing: what changed, not how.
- Group changes under Added/Changed/Deprecated/Removed/Fixed/Security, and mark breaking changes **BREAKING**.
- Every merge to main is a release: the PR adds its version section, with the date it merges, and bumps "version" in .claude-plugin/plugin.json.
-->

[0.1.0]: https://github.com/betsyhcamp/xreview/releases/tag/v0.1.0
[0.2.0]: https://github.com/betsyhcamp/xreview/releases/tag/v0.2.0
[0.3.0]: https://github.com/betsyhcamp/xreview/releases/tag/v0.3.0
[0.4.0]: https://github.com/betsyhcamp/xreview/releases/tag/v0.4.0
[0.5.0]: https://github.com/betsyhcamp/xreview/releases/tag/v0.5.0
[0.6.0]: https://github.com/betsyhcamp/xreview/releases/tag/v0.6.0
[0.7.0]: https://github.com/betsyhcamp/xreview/releases/tag/v0.7.0
[0.8.0]: https://github.com/betsyhcamp/xreview/releases/tag/v0.8.0
[0.8.1]: https://github.com/betsyhcamp/xreview/releases/tag/v0.8.1

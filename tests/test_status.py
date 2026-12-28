"""Tests for xreview status: one screen, from prepared to a stop."""

from __future__ import annotations

import json

import pytest

from test_runner import (
    CONNECTED,
    MISSING_REVIEWS,
    SESSION,
    Review,
    folder_review,
    with_decisions,
)


SCREEN = 16  # lines: "about 15"


def status(review) -> list[str]:
    result = review.xreview("status", review.name)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert len(lines) <= SCREEN, lines
    return lines


def test_a_prepared_review_isnt_started(repo):
    review = Review(repo)
    assert status(review)[0] == f"Review {review.name}: prepared, not started."


def test_while_a_step_runs_it_shows_the_step_and_the_reviewers_progress(
    repo,
):
    import re

    review = Review(repo)
    runner = review.background(
        "--timeout",
        "20",
        FAKE_CODEX_CASE="commands",
        FAKE_CODEX_SLEEPS=json.dumps({"codex-response": 3}),
    )
    review.wait_for_reviewer("run:codex-response")
    lines = status(review)
    runner.wait(timeout=30)
    assert re.fullmatch(
        rf"Review {re.escape(review.name)}: working on Step 4 — Codex "
        r"response, \d+s so far, of a 20-minute limit\.",
        lines[0],
    ), lines[0]
    assert lines[1] == "Codex: 0 commands run. Last: none yet"
    assert "  Step 2 — Codex review, 0s" in lines
    assert not any("claude --resume" in line for line in lines)


def test_at_a_stop_it_shows_decisions_and_refusals_and_no_commands(repo):
    """Catches status still listing, or writing settings for, the commands
    that opened a reviewer directly at a stop."""
    review = Review(repo)
    env = with_decisions(review)
    cases = {"FAKE_CODEX_CASE": "commands"}
    claude_cases = {"FAKE_CLAUDE_CASES": json.dumps({"plan": "refused_tools"})}
    assert review.run(**env, **cases, **claude_cases).returncode == 0
    lines = status(review)
    assert (
        lines[0] == f"Review {review.name}: at a stop, with 2 open decisions."
    )
    assert lines[1] == "Finished (latest 5 of 10):"
    assert lines[2].startswith("  Step 5 — Claude final plan, ")
    assert lines[6].startswith("  Decision round 1 — Claude merged options, ")
    assert (
        "Permission refusals: Claude 2, Codex 3. Other failed commands: "
        "Claude 1, Codex 3." in lines
    )
    assert (
        "Session B runs on fake-default-model, the effort your Claude Code "
        "settings set." in lines
    )
    # Both reviewers have a session, so the old commands would have shown.
    assert review.run_state()["claude_started"]
    state = json.loads((review.path / "state.json").read_text())
    assert state["reviewer_session_id"] == SESSION
    assert not any("resume" in line or "desk" in line for line in lines)
    assert not (review.path / "session-b-settings.json").exists()


def test_an_uncertain_step_says_what_to_say(repo):
    review = Review(repo)
    cases = json.dumps({"plan": "error_after_work"})
    assert review.run(FAKE_CLAUDE_CASES=cases).returncode == 4
    lines = status(review)
    assert lines[0] == (
        f'Review {review.name}: stopped before finishing. Say "continue" to '
        "pick it up."
    )
    assert (
        'Uncertain: Step 5 — Claude final plan may have run. Say "retry" to '
        "send it again." in lines
    )
    assert not any("--resume" in line for line in lines)


def test_a_failed_step_says_what_to_say(repo):
    review = Review(repo)
    cases = json.dumps({"plan": "startup_fail"})
    assert review.run(FAKE_CLAUDE_CASES=cases).returncode == 3
    assert (
        'Failed: Step 5 — Claude final plan. Say "retry" to try it again.'
        in status(review)
    )


@pytest.mark.parametrize("saved, limit", [(None, 60), (90, 90)])
def test_two_running_steps_each_show_their_own_time_and_progress(
    repo, saved, limit
):
    import os
    import re
    import time

    from xreview import procs

    review = Review(repo)
    now = time.time()
    codex_run = review.path / "runs" / "02-step-2-codex-review"
    claude_run = review.path / "runs" / "03-claude-own-review"
    for folder in (codex_run, claude_run):
        folder.mkdir(parents=True)
    commands = [
        {"command": "/bin/zsh -lc 'rg -n retry'", "exit_code": 0},
        {"command": "/bin/zsh -lc 'ls'", "exit_code": 0},
    ]
    (codex_run / "events.jsonl").write_text(
        "".join(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "command_execution", **c},
                }
            )
            + "\n"
            for c in commands
        )
    )
    read = {
        "type": "tool_use",
        "name": "Read",
        "input": {"file_path": "a.txt"},
    }
    (claude_run / "events.jsonl").write_text(
        json.dumps({"type": "assistant", "message": {"content": [read]}})
        + "\n"
    )
    steps = {
        "run:codex-review": {
            "key": "run:codex-review",
            "status": "launched",
            "provider": "codex",
            "label": "Step 2 — Codex review",
            "run": "runs/02-step-2-codex-review",
            "began": now - 100,
        },
        "run:own-review": {
            "key": "run:own-review",
            "status": "launched",
            "provider": "claude",
            "label": "Step 2 — Claude's own review",
            "run": "runs/03-claude-own-review",
            "began": now - 10,
        },
    }
    state = {
        "claude_session": None,
        "claude_started": False,
        "steps": steps,
        "op": {"kind": "run"},
        "stopped": False,
        "decisions": {},
        "counters": {},
        "dropped": [],
        "held": None,
    }
    if saved:
        state["timeout"] = saved
    (review.path / "run-state.json").write_text(json.dumps(state))
    me = {"pid": os.getpid(), "started": procs.identity(os.getpid())}
    (review.path / "run.lock").write_text(json.dumps(me))
    lines = status(review)
    assert lines[0] == f"Review {review.name}: working on 2 steps."
    assert re.fullmatch(
        r"  Step 2 — Codex review, 1m 4\ds so far, of a "
        rf"{limit}-minute limit\. Codex: 2 commands run\. Last: rg -n retry; "
        r"ls",
        lines[1],
    ), lines[1]
    assert re.fullmatch(
        r"  Step 2 — Claude's own review, 1\ds so far, of a "
        rf"{limit}-minute limit\. Claude: 1 tool calls\. Last: Read a\.txt",
        lines[2],
    ), lines[2]


def test_a_held_own_review_is_marked_while_codex_works(repo):
    import re

    from test_runner import wait_for

    review = Review(repo)
    runner = review.background(
        FAKE_CODEX_SLEEPS=json.dumps({"codex-review": 3})
    )
    wait_for(lambda: review.step("run:own-review").get("held"))
    lines = status(review)
    runner.wait(timeout=60)
    assert lines[0].startswith(
        f"Review {review.name}: working on Step 2 — Codex review, "
    )
    assert lines[1] == "Codex: 0 commands run. Last: none yet"
    assert any(
        re.fullmatch(
            r"  Step 2 — Claude's own review, \d+s, held until Codex's review "
            r"is accepted",
            line,
        )
        for line in lines
    ), lines
    assert not any("held until" in line for line in status(review))


def test_status_shows_a_waiting_offer_then_the_read_only_fallback(repo):
    """Catches a waiting offer, or Codex left read-only, missing from
    status."""
    review = folder_review(repo)
    assert review.run(FAKE_CODEX_SANDBOX="connected").returncode == 3
    assert (
        f"Codex's sandbox check failed: {CONNECTED} Retrying after a fix "
        "gives Codex its folder; retrying as is finishes this review with "
        "Codex read-only, without the limits on what it can read."
    ) in status(review)
    assert review.run(FAKE_CODEX_PROFILE="missing_deny").returncode == 0
    reason = MISSING_REVIEWS.replace(
        "{reviews}", str(repo.path.resolve() / ".reviews")
    )
    lines = status(review)
    assert (
        "Codex is read-only for the rest of this review, without the limits "
        f"on what it can read: its sandbox check failed. {reason}"
    ) in lines
    assert not any("Retrying after a fix" in line for line in lines)

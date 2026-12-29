# Portions adapted from claudex-loop
# (https://github.com/chaseai-yt/claudex-loop @ 8cf5e2c), Copyright (c) 2026
# Chase AI, MIT License. See THIRD_PARTY_NOTICES.md.
"""Tests for the Codex adapter, run in-process against the fake codex."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import time

import pytest

from xreview.providers import claude, codex

SESSION = "01a11457-66e5-73e3-8c89-991f3b54c198"
RESPONSE = "Finding 1: nothing real.\n\nFAKE-RESPONSE-BODY\n"


@pytest.fixture
def run_dir(repo) -> Path:
    path = repo.tmp / "run"
    path.mkdir()
    return path


@pytest.fixture
def call(repo, run_dir, monkeypatch):
    """Run codex.start, or codex.resume given a session, in run_dir.

    The fake codex logs each call to codex-calls.jsonl in the test's folder.
    """

    def run(
        case: str = "ok",
        session: str | None = None,
        prompt: str = "Review this.\n",
        minutes: int | None = None,
        sandbox: codex.Sandbox | None = None,
        **env: str,
    ):
        env = {
            "PATH": repo.env["PATH"],
            "FAKE_CODEX_CASE": case,
            "FAKE_CODEX_LOG": str(repo.tmp / "codex-calls.jsonl"),
            **env,
        }
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        limit = {} if minutes is None else {"minutes": minutes}
        if sandbox:
            limit["sandbox"] = sandbox
        if session:
            return codex.resume(session, prompt, repo.path, run_dir, **limit)
        return codex.start(prompt, repo.path, run_dir, **limit)

    return run


def last_call(repo) -> dict:
    log = repo.tmp / "codex-calls.jsonl"
    return json.loads(log.read_text().splitlines()[-1])


def test_start_sends_stdin_read_only_and_returns_session(repo, run_dir, call):
    assert call(prompt="Line 1\nLine 2\n") == (SESSION, RESPONSE)
    logged = last_call(repo)
    assert logged["argv"] == [
        "exec",
        "-s",
        "read-only",
        "-c",
        'approval_policy="never"',
        "--json",
        "-o",
        str(run_dir / "response.md"),
        "-",
    ]
    assert logged["stdin"] == "Line 1\nLine 2\n"
    assert Path(logged["cwd"]) == repo.path


def test_resume_keeps_read_only_and_the_explicit_session(repo, run_dir, call):
    assert call(session=SESSION) == RESPONSE
    logged = last_call(repo)
    assert logged["argv"] == [
        "exec",
        "resume",
        SESSION,
        "-c",
        'sandbox_mode="read-only"',
        "-c",
        'approval_policy="never"',
        "--json",
        "-o",
        str(run_dir / "response.md"),
        "-",
    ]
    assert Path(logged["cwd"]) == repo.path


LEAKED = (*claude.INHERITED, "CLAUDE_CODE_MESSAGING_TOKEN")
KEPT = {"CLAUDE_CODE_USE_BEDROCK": "0", "XREVIEW_TEST_KEPT": "kept"}


@pytest.mark.parametrize("platform", ["darwin", "linux"])
@pytest.mark.parametrize("which", ["start", "resume", "version"])
def test_codex_never_gets_the_launching_claude_sessions_variables(
    repo, call, monkeypatch, platform, which
):
    """Catches Session A's variables, such as its messaging token, reaching
    Codex on any platform, for a review call or `codex --version`."""
    monkeypatch.setattr(sys, "platform", platform)
    env = {name: "leak" for name in LEAKED} | KEPT
    side_log = repo.tmp / "codex-side.jsonl"
    if which == "version":
        for key, value in {**env, "PATH": repo.env["PATH"]}.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setenv("FAKE_CODEX_SIDE_LOG", str(side_log))
        codex.version()
        logged = json.loads(side_log.read_text().splitlines()[-1])
        assert logged["argv"] == ["--version"]
    else:
        call(session=SESSION if which == "resume" else None, **env)
        logged = last_call(repo)
    got = logged["env"]
    assert [name for name in LEAKED if name in got] == []
    assert {k: got.get(k) for k in KEPT} == KEPT


@pytest.fixture(params=["broken", "hanging"])
def unusable_codex(repo, monkeypatch, request) -> str:
    """A codex on PATH whose interpreter is missing, or that never answers;
    returns the expected error."""
    folder = repo.tmp / "unusable-bin"
    folder.mkdir()
    shim = folder / "codex"
    if request.param == "broken":
        shim.write_text("#!/nonexistent/interpreter\n")
        expected = "`codex --version` failed: .*No such file"
    else:
        shim.write_text("#!/bin/sh\nexec /bin/sleep 5\n")
        monkeypatch.setattr(codex, "CHECK_SECONDS", 0.2)
        expected = "`codex --version` failed: timed out after 0.2 seconds"
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(folder))
    return expected


def test_an_unusable_codex_version_is_a_failed_call(unusable_codex):
    """Catches a codex that can't start escaping as a traceback, or one that
    hangs holding up the run."""
    with pytest.raises(codex.CallFailed, match=unusable_codex):
        codex.version()


def test_an_unusable_codex_has_an_unknown_version(repo, unusable_codex):
    assert codex.known_version(repo.tmp) == "version unknown"


# --- Codex's folder (macOS) -------------------------------------------------

DEFAULT = 'default_permissions="xreview-codex-reviewer"'
APPROVAL = 'approval_policy="never"'
CREDENTIALS = (
    ".ssh",
    ".aws",
    ".gnupg",
    ".netrc",
    ".git-credentials",
    ".config/gh",
    ".config/gcloud",
    ".docker/config.json",
    ".kube",
    ".npmrc",
    ".claude.json",
)


@pytest.mark.parametrize("session", [None, SESSION], ids=["start", "resume"])
def test_a_folder_review_sends_the_profile_and_its_environment(
    repo, run_dir, call, session
):
    """Catches `-s read-only` kept on start, the profile left off the
    resume, and the folder's environment not set."""
    folder = repo.tmp / "folder"
    rules = {str(folder): "write", "/x/.reviews": "deny", "/x/a b.md": "read"}
    call(session=session, sandbox=codex.Sandbox(folder, rules))
    logged = last_call(repo)
    profile = (
        'permissions.xreview-codex-reviewer={extends=":read-only", '
        f'filesystem={{"{folder}"="write", "/x/.reviews"="deny", '
        '"/x/a b.md"="read"}, network={enabled=false}}'
    )
    resume = ["resume", SESSION] if session else []
    assert logged["argv"] == [
        "exec",
        *resume,
        "-c",
        DEFAULT,
        "-c",
        profile,
        "-c",
        APPROVAL,
        "--json",
        "-o",
        str(run_dir / "response.md"),
        "-",
    ]
    env = logged["env"]
    assert {
        k: env.get(k) for k in ("TMPDIR", "TMPPREFIX", "UV_CACHE_DIR")
    } == {
        "TMPDIR": str(folder),
        "TMPPREFIX": f"{folder}/zsh",
        "UV_CACHE_DIR": f"{folder}/uv-cache",
    }
    assert env["UV_NO_SYNC"] == "1"
    assert Path(logged["cwd"]) == repo.path


@pytest.fixture
def places(repo, monkeypatch):
    """The test's home, Claude Code folders and user temp folder, which
    holds the repo, as Codex's rules find them."""
    tmp = repo.tmp.resolve()
    found = {
        "HOME": tmp / "home",
        "CLAUDE_CONFIG_DIR": tmp / "claude-config",
        "CLAUDE_CODE_TMPDIR": tmp / "claude-tmp",
        "XREVIEW_TEST_USER_TEMP": tmp,
    }
    for key, value in found.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    return found


def denied_by_a1(repo, places) -> list[Path]:
    """A.1's deny list, from the test's folders."""
    home = places["HOME"]
    codex_home = home / ".codex"
    return [
        repo.path.resolve() / ".reviews",
        places["CLAUDE_CONFIG_DIR"],
        places["CLAUDE_CODE_TMPDIR"] / f"claude-{os.getuid()}",
        codex_home / "sessions",
        codex_home / "archived_sessions",
        codex_home / "history.jsonl",
        places["XREVIEW_TEST_USER_TEMP"],
        *(home / name for name in CREDENTIALS),
        codex_home / "auth.json",
        home / "Library" / "Keychains",
    ]


def test_the_profile_denies_records_and_credentials_and_reopens_the_rest(
    repo, places, monkeypatch
):
    """Catches a rule dropped, added or misplaced, such as a named folder
    reopened, and a write rule beating a deny for the same path."""
    scratch = (
        places["CLAUDE_CODE_TMPDIR"] / f"claude-{os.getuid()}" / "-p" / "s"
    )
    scratch.mkdir(parents=True)
    named = scratch / "notes.md"
    named.write_text("x\n")
    netrc = places["HOME"] / ".netrc"
    netrc.parent.mkdir(parents=True, exist_ok=True)
    netrc.write_text("x\n")
    folder = places["XREVIEW_TEST_USER_TEMP"] / "xreview-codex-reviewer" / "r"
    rules = codex.rules(
        folder, repo.path, [named, scratch, netrc, scratch / "nope.md", named]
    )
    expected = {str(folder): "write"}
    expected |= {str(path): "deny" for path in denied_by_a1(repo, places)}
    expected |= {
        str(repo.path.resolve()): "read",
        str(repo.path.resolve() / ".git"): "read",
        str(named): "read",
    }
    assert rules == expected
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(folder))
    assert codex.rules(folder, repo.path, [])[str(folder)] == "deny"


def test_other_reviews_folders_are_denied_and_this_ones_isnt(repo, places):
    """Catches other reviews' Codex folders left readable, and this one's
    denied with them."""
    parent = places["HOME"] / "Library" / "Caches" / "xreview-codex-reviewer"
    folder, other = parent / "this-1234abcd", parent / "other-repo-y-0123abcd"
    for path in (folder, other):
        path.mkdir(parents=True)
    rules = codex.rules(folder, repo.path, [])
    assert (rules[str(folder)], rules[str(other)]) == ("write", "deny")


def test_a_temp_folder_lost_between_lookups_stops_the_call(
    repo, places, monkeypatch
):
    """Catches the user temp folder's deny dropped when a second lookup
    fails, leaving Session B's scratch folders readable."""
    found = iter([[str(places["XREVIEW_TEST_USER_TEMP"])], []])
    monkeypatch.setattr(claude, "user_temp", lambda: next(found))
    folder = Path(claude.user_temp()[0]) / "xreview-codex-reviewer" / "r"
    with pytest.raises(codex.SandboxProblem, match="find your temp folder"):
        codex.rules(folder, repo.path, [])


def test_git_folders_outside_a_linked_worktree_are_reopened(repo, places):
    worktree = places["XREVIEW_TEST_USER_TEMP"] / "worktree"
    repo.git("worktree", "add", "-q", str(worktree), "-b", "side")
    folder = places["XREVIEW_TEST_USER_TEMP"] / "xreview-codex-reviewer" / "w"
    rules = codex.rules(folder, worktree, [])
    git = repo.path.resolve() / ".git"
    assert {path for path, access in rules.items() if access == "read"} == {
        str(worktree),
        str(git / "worktrees" / "worktree"),
        str(git),
    }


def test_odd_paths_in_the_profile_still_parse_as_toml():
    """Catches a quote left unescaped, or an emoji written as a surrogate
    pair escape, which TOML rejects."""
    tomllib = pytest.importorskip("tomllib")
    folder = Path('/t/a "q" b')
    rules = {str(folder): "write", "/t/\U0001f600 x": "deny", "/t/é": "read"}
    settings = codex.settings(codex.Sandbox(folder, rules))
    assert settings[0::2] == ["-c", "-c", "-c"]
    assert [settings[1], settings[5]] == [DEFAULT, APPROVAL]
    key, _, table = settings[3].partition("=")
    assert key == "permissions.xreview-codex-reviewer"
    assert tomllib.loads(f"x = {table}")["x"] == {
        "extends": ":read-only",
        "filesystem": rules,
        "network": {"enabled": False},
    }


def test_wrong_session_is_refused_as_uncertain(call):
    with pytest.raises(codex.CallUncertain, match="different session"):
        call("wrong_thread", session=SESSION)


@pytest.mark.parametrize(
    "case, message",
    [
        ("no_thread", "0 thread.started"),
        ("bad_uuid", "valid session UUID"),
        ("dup_thread", "2 thread.started"),
        ("dup_completed", "2 turn.completed"),
        ("incomplete", "0 turn.completed"),
        ("nonjson", "isn't JSON"),
        ("empty", "empty response"),
    ],
)
def test_a_missing_or_unreadable_result_is_uncertain(
    run_dir, call, case, message
):
    with pytest.raises(codex.CallUncertain, match=message):
        call(case)
    assert (run_dir / "events.jsonl").exists()


def test_a_turn_codex_reports_as_failed_is_failed(call):
    with pytest.raises(codex.CallFailed, match="failed turn: quota exceeded"):
        call("turn_failed")


def test_error_event_followed_by_completion_is_accepted(call):
    assert call("nonfatal_error") == (SESSION, RESPONSE)


def test_nonzero_exit_before_the_turn_is_failed_with_the_stderr_tail(call):
    with pytest.raises(codex.CallFailed) as caught:
        call("exit")
    lines = str(caught.value).splitlines()
    assert "Codex exited with code 7. Last lines of stderr:" in lines
    assert lines[-20:-18] == ["stderr line 7", "stderr line 8"]
    assert lines[-1] == "Authentication failed"
    assert "stderr line 6" not in lines


def test_nonzero_exit_after_the_turn_started_is_uncertain(call):
    with pytest.raises(codex.CallUncertain, match="started the turn"):
        call("exit_after_start")


def test_a_refused_second_writer_is_failed(call):
    with pytest.raises(codex.CallFailed, match="another Codex process"):
        call("active_writer", session=SESSION)


@pytest.mark.parametrize(
    "session, minutes, words",
    [(None, 1, "1 minute"), (None, 2, "2 minutes"), (SESSION, 1, "1 minute")],
    ids=["start-1", "start-2", "resume-1"],
)
def test_a_timeout_at_the_calls_limit_kills_the_process_group(
    repo, call, monkeypatch, process_gone, session, minutes, words
):
    pids = repo.tmp / "pids"
    monkeypatch.setenv("XREVIEW_TEST_MINUTE_SECONDS", "0.25")
    began = time.monotonic()
    with pytest.raises(codex.CallUncertain) as caught:
        call(
            "timeout",
            session=session,
            minutes=minutes,
            FAKE_CODEX_PIDS=str(pids),
        )
    # The fake sleeps 60 seconds.
    assert time.monotonic() - began < 10
    assert str(caught.value) == (
        f"Codex timed out after {words} and was killed. It may have "
        "finished its turn first."
    )
    for pid in map(int, pids.read_text().split()):
        assert process_gone(pid), f"process {pid} survived"


def test_a_call_given_no_limit_gets_60_minutes(call, monkeypatch):
    monkeypatch.setenv("XREVIEW_TEST_MINUTE_SECONDS", "0.02")
    began = time.monotonic()
    with pytest.raises(codex.CallUncertain, match="after 60 minutes "):
        call("timeout")
    assert time.monotonic() - began >= 1.2


def test_progress_lines_show_only_time_and_commands_run(
    call, monkeypatch, capsys
):
    monkeypatch.setattr(codex, "PROGRESS_SECONDS", 0.25)
    assert call("slow") == (SESSION, RESPONSE)
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) >= 2, lines
    for line in lines:
        assert re.search(
            r"^xreview: Codex still working — 0m \ds, "
            r"(0 commands|1 command) run$",
            line,
        ), line
    assert lines[-1].endswith(", 1 command run")


def test_codex_missing_is_failed(repo, call):
    with pytest.raises(codex.CallFailed, match="not found"):
        call(PATH=str(repo.tools))


def test_codex_that_cant_be_started_is_failed(repo, call):
    broken = repo.tmp / "broken-bin"
    broken.mkdir()
    (broken / "codex").write_text("#!/nonexistent/interpreter\n")
    (broken / "codex").chmod(0o755)
    with pytest.raises(codex.CallFailed, match="couldn't be started"):
        call(PATH=f"{broken}:{repo.tools}")


# --- the start and finish halves ---------------------------------------------


@pytest.mark.parametrize(
    "case, error, message",
    [
        ("ok", None, None),
        ("exit", codex.CallFailed, "exited with code 7"),
        ("exit_after_start", codex.CallUncertain, "started the turn"),
        ("timeout", codex.CallUncertain, "timed out after"),
    ],
)
def test_the_finish_half_reads_how_the_call_ended(
    repo, run_dir, monkeypatch, case, error, message
):
    from xreview import procs

    monkeypatch.setenv("XREVIEW_TEST_MINUTE_SECONDS", "1")
    monkeypatch.setenv("PATH", repo.env["PATH"])
    monkeypatch.setenv("FAKE_CODEX_CASE", case)
    with procs.Calls() as calls:
        started = codex.launch(
            calls, "Review this.\n", repo.path, run_dir, minutes=1
        )
        calls.wait()
    if error is None:
        assert codex.finish(started, run_dir) == (SESSION, RESPONSE)
        return
    with pytest.raises(error, match=message):
        codex.finish(started, run_dir)


def test_a_turn_reported_as_failed_is_failed_whatever_the_exit_code(call):
    # codex-cli 0.160.1 exits 1 after reporting turn.failed.
    with pytest.raises(codex.CallFailed, match="reported a failed turn"):
        call("turn_failed_exit")


def test_a_turn_that_also_completed_isnt_taken_as_failed(run_dir):
    events = [
        {"type": "turn.started"},
        {"type": "turn.failed", "error": {"message": "x"}},
        {"type": "turn.completed"},
    ]
    (run_dir / "events.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events)
    )
    assert codex.failed_turn(run_dir) is None


REFUSED = (
    "The 'gpt-6.2-sol' model is not supported when using Codex with a "
    "ChatGPT account."
)


def test_a_failed_turn_gives_the_apis_own_words(call):
    with pytest.raises(codex.CallFailed) as caught:
        call("turn_failed_exit")
    assert str(caught.value) == f"Codex reported a failed turn: {REFUSED}"


def test_a_silent_exit_shows_codexs_last_reported_error(call):
    with pytest.raises(codex.CallFailed) as caught:
        call("silent_error")
    assert str(caught.value) == (
        "Codex exited with code 1. Last lines of stderr: (none)\n"
        "Codex's last reported error: Something went wrong."
    )


def test_the_last_reported_error_follows_the_stderr_tail(call):
    with pytest.raises(codex.CallFailed) as caught:
        call("exit_with_errors")
    assert str(caught.value).splitlines() == [
        "Codex exited with code 7. Last lines of stderr:",
        "stderr line 1",
        "stderr line 2",
        "Codex's last reported error: Something went wrong.",
    ]


@pytest.mark.parametrize(
    "given, shown",
    [
        ('{"type":"error","error":{"message":"No model."}}', "No model."),
        ('{"message":"Rate limited."}', "Rate limited."),
        ("Plain words.", "Plain words."),
        ('["not", "an object"]', '["not", "an object"]'),
    ],
)
def test_an_api_error_in_json_is_cut_down_to_its_message(given, shown):
    assert codex.plain(given) == shown


def test_a_config_warning_isnt_shown_as_the_error(call):
    with pytest.raises(codex.CallFailed) as caught:
        call("only_warning")
    assert str(caught.value) == (
        "Codex exited with code 1. Last lines of stderr: (none)"
    )

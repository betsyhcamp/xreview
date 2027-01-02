"""Tests for the Claude adapter, run in-process against the fake claude.

Each test gets its own Claude Code folders: a projects folder with this
project's logs, another session's saved output and subagent logs, Session
B's own folder and the memory folder, and a scratch root with Session B's
and another session's scratch folders.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import tempfile
import time

import pytest

from xreview.providers import claude

SESSION = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
SESSION_B_FLAGS = [
    "--tools",
    "Read,Grep,Glob,Bash,WebFetch,WebSearch",
    "--allowedTools",
    "Read,Grep,Glob,WebFetch,WebSearch",
    "--permission-mode",
    "auto",
    "--strict-mcp-config",
    "--setting-sources=",
    "--settings",
]


class Folders:
    """A test's own Claude Code and Codex folders for the repo, with what
    Session B keeps and what it mustn't read."""

    def __init__(self, repo):
        name = claude.slug(repo.path.resolve())
        self.config = repo.tmp / "claude-config"
        self.projects = self.config / "projects"
        self.logs = self.projects / name
        self.tmp = repo.tmp / "claude-tmp"
        self.tmp_root = self.tmp / f"claude-{os.getuid()}"
        self.scratch = self.tmp_root / name
        self.codex = repo.tmp / "codex-home"
        for path in (
            self.logs / SESSION / "tool-results",
            self.logs / OTHER / "subagents",
            self.logs / "memory",
            self.projects / "-another-project" / OTHER,
            self.config / "file-history" / OTHER,
            self.config / "sessions",
            self.config / "shell-snapshots",
            self.scratch / SESSION / "scratchpad",
            self.scratch / OTHER / "scratchpad",
            self.scratch / OTHER / "tasks",
            self.tmp_root / "-another-project" / OTHER / "scratchpad",
            self.tmp_root / "s" / "123456789012" / "scratchpad",
            self.tmp_root / "xcopy",
            self.codex / "sessions",
        ):
            path.mkdir(parents=True)
        for path in (
            self.logs / f"{SESSION}.jsonl",
            self.logs / f"{OTHER}.jsonl",
            self.config / "history.jsonl",
            self.config / "sessions" / "1.json",
            self.config / "shell-snapshots" / "snapshot-old.sh",
            self.tmp_root / f"cache-break-state-{OTHER}.json",
            self.codex / "auth.json",
        ):
            path.write_text("{}\n")


@pytest.fixture
def folders(repo, monkeypatch) -> Folders:
    found = Folders(repo)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(found.config))
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(found.tmp))
    monkeypatch.setenv("CODEX_HOME", str(found.codex))
    return found


@pytest.fixture
def run_dir(repo) -> Path:
    path = repo.tmp / "run"
    path.mkdir()
    return path


@pytest.fixture
def call(repo, run_dir, folders, monkeypatch):
    """Run one claude.turn in run_dir. The fake logs each call to
    claude-calls.jsonl."""

    def run(
        case: str = "ok",
        first: bool = True,
        extra: list[Path] | None = None,
        prompt: str = "Rebut this.\n",
        review: Path | None = None,
        shared: tuple = (),
        minutes: int | None = None,
        **env: str,
    ):
        env = {
            "PATH": repo.env["PATH"],
            "FAKE_CLAUDE_CASE": case,
            "FAKE_CLAUDE_LOG": str(repo.tmp / "claude-calls.jsonl"),
            **env,
        }
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        limit = {} if minutes is None else {"minutes": minutes}
        return claude.turn(
            prompt,
            repo.path,
            run_dir,
            SESSION,
            first,
            extra,
            review=review,
            shared=shared,
            **limit,
        )

    return run


def denied(repo) -> set[str]:
    return set(
        last_call(repo)["settings"]["sandbox"]["filesystem"]["denyRead"]
    )


def last_call(repo) -> dict:
    log = repo.tmp / "claude-calls.jsonl"
    return json.loads(log.read_text().splitlines()[-1])


# --- the command and the boundary -------------------------------------------


def test_the_first_turn_starts_session_b_with_its_flags(repo, run_dir, call):
    assert call(prompt="Line 1\nLine 2\n") == "FAKE-CLAUDE-ANSWER"
    logged = last_call(repo)
    assert logged["argv"] == [
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--session-id",
        SESSION,
        *SESSION_B_FLAGS,
        str(run_dir / "settings.json"),
    ]
    assert logged["prompt"] == "Line 1\nLine 2\n"
    assert Path(logged["cwd"]) == repo.path
    assert (run_dir / "prompt.md").read_text() == "Line 1\nLine 2\n"
    assert (run_dir / "response.md").read_text() == "FAKE-CLAUDE-ANSWER"


def test_a_later_turn_resumes_the_same_session(repo, call):
    call(first=False)
    argv = last_call(repo)["argv"]
    assert argv[4:6] == ["--resume", SESSION]
    assert "--session-id" not in argv


def test_the_sandbox_is_forced_and_the_repo_is_write_denied(repo, call):
    call()
    sandbox = last_call(repo)["settings"]["sandbox"]
    assert sandbox["enabled"] is True
    assert sandbox["failIfUnavailable"] is True
    assert sandbox["allowUnsandboxedCommands"] is False
    assert sandbox["filesystem"]["disabled"] is False
    assert sandbox["filesystem"]["denyWrite"] == [str(repo.path)]


def test_the_developers_settings_files_arent_loaded(repo, call):
    """They can widen the sandbox; managed settings still apply."""
    call()
    assert "--setting-sources=" in last_call(repo)["argv"]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's temp folder")
def test_macos_per_user_temp_folder_is_writable(repo, call):
    call()
    allowed = last_call(repo)["settings"]["sandbox"]["filesystem"]
    temp = Path(tempfile.gettempdir()).resolve()
    assert allowed["allowWrite"] == [str(temp)]


def test_the_output_style_is_the_default_whatever_the_user_chose(repo, call):
    call()
    assert last_call(repo)["settings"]["outputStyle"] == "default"


def test_claude_codes_home_is_blocked_except_session_bs_own_folder(
    repo, folders, call
):
    call()
    found = denied(repo)
    for path in (
        folders.config / "history.jsonl",
        folders.config / "file-history",
        folders.config / "sessions",
        folders.config / "shell-snapshots" / "snapshot-old.sh",
        folders.projects / "-another-project",
        folders.logs / OTHER,
        folders.logs / f"{OTHER}.jsonl",
        folders.logs / f"{SESSION}.jsonl",
        folders.logs / "memory",
    ):
        assert str(path) in found, path
    # Session B's own saved output stays readable, and so does a shell
    # snapshot Claude Code makes for it as it starts.
    for path in (
        folders.logs / SESSION,
        folders.logs,
        folders.projects,
        folders.config / "shell-snapshots",
    ):
        assert str(path) not in found, path
    rules = last_call(repo)["settings"]["permissions"]["deny"]
    assert f"Read(/{folders.projects}/*/*.jsonl)" in rules
    assert f"Read(/{folders.logs / OTHER}/**)" in rules
    assert f"Read(/{folders.config / 'history.jsonl'})" in rules


def test_other_sessions_scratch_is_blocked_but_shared_temp_space_isnt(
    repo, folders, call
):
    call()
    found = denied(repo)
    for path in (
        folders.scratch / OTHER,
        folders.tmp_root / "-another-project" / OTHER,
        folders.tmp_root / f"cache-break-state-{OTHER}.json",
    ):
        assert str(path) in found, path
    for path in (
        folders.scratch / SESSION,
        folders.scratch,
        folders.tmp_root,
        folders.tmp_root / "xcopy",
    ):
        assert str(path) not in found, path


@pytest.mark.parametrize("gone", [None, "s", "root"])
def test_interactive_sessions_scratchpads_are_blocked_whole(
    repo, folders, call, gone
):
    """Catches the shared scratchpad folder left readable, blocked entry by
    entry, or only when it and the temp root exist or nothing is shared."""
    pads = folders.tmp_root / "s"
    if gone:
        shutil.rmtree(pads if gone == "s" else folders.tmp_root)
    call(shared=(repo.path / "a.txt",))
    rules = last_call(repo)["settings"]["permissions"]["deny"]
    assert str(pads) in denied(repo)
    assert f"Read(/{pads}/**)" in rules


def test_a_named_file_in_an_interactive_scratchpad_stays_readable(
    repo, folders, call
):
    """Catches the shared scratchpad block hiding a file the handoff names,
    or opening that file's neighbors or other sessions' scratchpads."""
    pad = folders.tmp_root / "s" / "123456789012" / "scratchpad"
    shared = pad / "notes.md"
    shared.write_text("x\n")
    (pad / "other.md").write_text("x\n")
    another = folders.tmp_root / "s" / "999999999999"
    another.mkdir()
    call(shared=(shared,))
    found = denied(repo)
    rules = last_call(repo)["settings"]["permissions"]["deny"]
    assert not any(shared.resolve().is_relative_to(Path(p)) for p in found)
    assert str(pad / "other.md") in found
    assert str(another) in found
    assert f"Read(/{another}/**)" in rules


def test_codex_home_and_other_reviews_are_blocked(repo, folders, call):
    reviews = repo.path / ".reviews"
    for name in ("this", "earlier"):
        (reviews / name).mkdir(parents=True)
    call(review=reviews / "this")
    found = denied(repo)
    assert str(folders.codex.resolve()) in found
    assert str((reviews / "earlier").resolve()) in found
    assert str((reviews / "this").resolve()) not in found


@pytest.mark.parametrize("interactive", [False, True])
def test_the_repo_is_never_blocked_even_inside_a_scratch_folder(
    repo, folders, monkeypatch, run_dir, interactive
):
    """Catches the repo blocked inside another session's scratch folder or
    an interactive scratchpad, as when only shared paths are exempt."""
    if interactive:
        pad = folders.tmp_root / "s" / "123456789012" / "scratchpad"
    else:
        pad = folders.scratch / OTHER / "scratchpad"
    inside = pad / "work" / "repo"
    shutil.copytree(repo.path, inside, symlinks=True)
    (pad / "notes.md").write_text("x\n")
    for key, value in {
        "PATH": repo.env["PATH"],
        "FAKE_CLAUDE_LOG": str(repo.tmp / "claude-calls.jsonl"),
    }.items():
        monkeypatch.setenv(key, value)
    claude.turn("Go.", inside, run_dir, SESSION, True)
    found = denied(repo)
    resolved = inside.resolve()
    assert not any(resolved.is_relative_to(Path(p)) for p in found)
    for path in (folders.scratch / OTHER / "tasks", pad / "notes.md"):
        assert any(path.resolve().is_relative_to(Path(p)) for p in found), path


def test_named_files_stay_readable_and_their_neighbors_dont(
    repo, folders, call
):
    shared = folders.scratch / OTHER / "scratchpad" / "break_sync.py"
    shared.write_text("x\n")
    (folders.scratch / OTHER / "scratchpad" / "mutate.py").write_text("x\n")
    call(shared=(shared,))
    found = denied(repo)
    assert not any(shared.resolve().is_relative_to(Path(p)) for p in found)
    assert str(folders.scratch / OTHER / "scratchpad" / "mutate.py") in found
    assert str(folders.scratch / OTHER / "tasks") in found


def test_extra_paths_are_blocked_for_one_turn(repo, call):
    held = repo.tmp / "held"
    held.mkdir()
    (held / "ranking.md").write_text("x\n")
    call(extra=[held, held / "ranking.md"])
    settings = last_call(repo)["settings"]
    denied = settings["sandbox"]["filesystem"]["denyRead"]
    assert str(held) in denied and str(held / "ranking.md") in denied
    assert f"Read(/{held}/**)" in settings["permissions"]["deny"]
    assert f"Read(/{held / 'ranking.md'})" in settings["permissions"]["deny"]
    call(first=False)
    later = last_call(repo)["settings"]["sandbox"]["filesystem"]["denyRead"]
    assert str(held) not in later


def test_pattern_characters_in_a_path_are_escaped():
    assert claude.read_rule(Path("/a/b[1]*?"), folder=True) == (
        r"Read(//a/b\[1\]\*\?/**)"
    )


def test_a_long_project_name_is_found_by_its_first_200_characters(
    folders, tmp_path
):
    long = tmp_path / ("a" * 120) / ("b" * 120) / "repo"
    name = claude.slug(long.resolve())
    real = folders.projects / f"{name[:200]}-kqnxgc"
    real.mkdir(parents=True)
    logs, _ = claude.places(long, None)
    assert logs == real
    real.rename(folders.projects / "elsewhere")
    logs, _ = claude.places(long, None)
    assert logs == folders.projects / name[:200]


def test_a_session_filed_under_another_project_name_is_found(repo, folders):
    moved = "33333333-3333-4333-8333-333333333333"
    elsewhere = folders.config / "projects" / "-shortened-name"
    elsewhere.mkdir()
    (elsewhere / f"{moved}.jsonl").write_text("{}\n")
    scratch = folders.tmp / f"claude-{os.getuid()}" / "-shortened-name"
    (scratch / moved).mkdir(parents=True)
    assert claude.places(repo.path, moved) == (elsewhere, scratch)
    assert claude.places(repo.path, SESSION) == (folders.logs, folders.scratch)


def test_session_as_variables_are_dropped_and_memory_is_off(repo, call):
    call(
        CLAUDECODE="1",
        CLAUDE_PID="123",
        CLAUDE_EFFORT="low",
        CLAUDE_CODE_SESSION_ID=OTHER,
        CLAUDE_CODE_ENTRYPOINT="claude-vscode",
        CLAUDE_CODE_EXECPATH="/somewhere/claude",
        CLAUDE_CODE_CHILD_NOTES_DIR=f"/tmp/claude-501/-p/{OTHER}/started",
        CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS="0",
        CLAUDE_CODE_HOST_HONORS_DEFAULT_TO_NO_IN_DIFF="1",
        CLAUDE_CODE_HOST_HONORS_DEFAULT_TO_NO_IN_CHROME="1",
        CLAUDE_CODE_USE_BEDROCK="0",
    )
    env = last_call(repo)["env"]
    assert env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    for name in (
        "CLAUDECODE",
        "CLAUDE_PID",
        "CLAUDE_EFFORT",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_EXECPATH",
        "CLAUDE_CODE_CHILD_NOTES_DIR",
        "CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS",
        "CLAUDE_CODE_HOST_HONORS_DEFAULT_TO_NO_IN_DIFF",
        "CLAUDE_CODE_HOST_HONORS_DEFAULT_TO_NO_IN_CHROME",
    ):
        assert env[name] is None, name
    assert env["CLAUDE_CODE_USE_BEDROCK"] == "0"


# --- failed versus uncertain ------------------------------------------------


@pytest.mark.parametrize(
    "case, message",
    [
        ("startup_fail", "exited before starting the turn"),
        ("not_signed_in", "refused the turn: Not logged in"),
    ],
)
def test_a_turn_that_never_ran_is_failed(call, case, message):
    with pytest.raises(claude.CallFailed, match=message):
        call(case)


@pytest.mark.parametrize(
    "case, message",
    [
        ("error_after_work", "failed turn: API Error"),
        ("no_result", "no result"),
        ("wrong_session", "different session"),
        ("empty", "empty response"),
    ],
)
def test_a_turn_that_may_have_run_is_uncertain(run_dir, call, case, message):
    with pytest.raises(claude.CallUncertain, match=message):
        call(case)
    assert not (run_dir / "response.md").exists()


@pytest.mark.parametrize("minutes, words", [(1, "1 minute"), (2, "2 minutes")])
def test_a_timeout_kills_claude_at_its_limit_and_is_uncertain(
    repo, call, monkeypatch, process_gone, minutes, words
):
    pids = repo.tmp / "pids"
    monkeypatch.setenv("XREVIEW_TEST_MINUTE_SECONDS", "0.25")
    began = time.monotonic()
    with pytest.raises(claude.CallUncertain) as caught:
        call("timeout", minutes=minutes, FAKE_CLAUDE_PIDS=str(pids))
    # The fake sleeps 60 seconds.
    assert time.monotonic() - began < 10
    assert str(caught.value) == (
        f"Claude timed out after {words} and was killed. It may have "
        "finished its turn first."
    )
    assert process_gone(int(pids.read_text()))


def test_a_turn_given_no_limit_gets_60_minutes(call, monkeypatch):
    monkeypatch.setenv("XREVIEW_TEST_MINUTE_SECONDS", "0.02")
    began = time.monotonic()
    with pytest.raises(claude.CallUncertain, match="after 60 minutes "):
        call("timeout")
    assert time.monotonic() - began >= 1.2


def test_claude_missing_is_failed_with_setup_instructions(repo, call):
    with pytest.raises(claude.CallFailed, match="not found") as caught:
        call(PATH=str(repo.tools))
    assert "doesn't put `claude` on your PATH" in str(caught.value)


def test_the_session_binary_is_a_fallback_when_claude_isnt_on_path(repo, call):
    shim = str(repo.claude_bin / "claude")
    assert call(PATH=str(repo.tools), CLAUDE_CODE_EXECPATH=shim)
    assert claude.locate() == (shim, "fallback")
    os.environ["PATH"] = repo.env["PATH"]
    assert claude.locate() == (shim, "path")


def test_the_process_is_reported_as_it_starts(call, monkeypatch):
    seen = []
    monkeypatch.setenv("FAKE_CLAUDE_CASE", "ok")

    def started(pid, when):
        seen.append((pid, when))

    def run(*args, **kwargs):
        return original(*args, **kwargs, on_start=started)

    original = claude.turn
    monkeypatch.setattr(claude, "turn", run)
    call()
    assert len(seen) == 1 and seen[0][1]


# --- reading a finished turn -----------------------------------------------


def test_a_finished_turns_answer_is_recognized(repo, run_dir, call):
    call()
    assert claude.finished(run_dir, SESSION) == "FAKE-CLAUDE-ANSWER"
    assert claude.finished(run_dir, OTHER) is None


def test_an_unfinished_turn_has_no_answer(run_dir, call):
    with pytest.raises(claude.CallUncertain):
        call("no_result")
    assert claude.finished(run_dir, SESSION) is None


def write_events(run_dir: Path, results: list[tuple[str, bool]]) -> None:
    lines = []
    for i, (text, error) in enumerate(results):
        tool = {"type": "tool_use", "id": f"t{i}", "name": "Bash"}
        tool["input"] = {"command": f"command number {i}"}
        lines.append({"type": "assistant", "message": {"content": [tool]}})
        output = {
            "type": "tool_result",
            "tool_use_id": f"t{i}",
            "content": text,
            "is_error": error,
        }
        lines.append({"type": "user", "message": {"content": [output]}})
    (run_dir / "events.jsonl").write_text(
        "".join(json.dumps(line) + "\n" for line in lines)
    )


def test_refusals_are_counted_apart_from_ordinary_failures(run_dir):
    write_events(
        run_dir,
        [
            ("ok", False),
            (
                "File is in a directory that is denied by your permission "
                "settings.",
                True,
            ),
            (
                "Permission for this action was denied by the Claude Code "
                "auto "
                "mode classifier.",
                True,
            ),
            ("Exit code 1\n(eval):1: operation not permitted: hello.py", True),
            (
                "Exit code 56\n<sandbox_violations>\ndeny network-outbound",
                True,
            ),
            ("Exit code 1\nAssertionError: 2 != 3", True),
        ],
    )
    counts = claude.stats(run_dir)
    assert (counts["tools"], counts["refused"], counts["failed"]) == (6, 4, 1)
    assert counts["actions"] == [
        "Bash command number 3",
        "Bash command number 4",
        "Bash command number 5",
    ]


def test_progress_lines_show_only_time_and_tool_calls(
    call, monkeypatch, capsys
):
    monkeypatch.setattr(claude, "PROGRESS_SECONDS", 0.25)
    call("slow")
    lines = capsys.readouterr().err.splitlines()
    assert lines, "no progress line"
    for line in lines:
        assert re.search(
            r"^xreview: Claude still working — 0m \ds, (0 tool calls|1 tool "
            r"call)$",
            line,
        ), line


# --- the setup check -------------------------------------------------------


@pytest.fixture
def managed(repo, monkeypatch) -> Path:
    """An empty stand-in for the system's managed settings folder."""
    path = repo.tmp / "managed"
    path.mkdir()
    monkeypatch.setattr(claude, "MANAGED_DIR", path)
    return path


@pytest.fixture
def preflight(repo, run_dir, folders, managed, monkeypatch):
    def run(case: str = "ok", **limit: int):
        monkeypatch.setenv("PATH", repo.env["PATH"])
        monkeypatch.setenv("FAKE_CLAUDE_CASE", case)
        monkeypatch.setenv(
            "FAKE_CLAUDE_LOG", str(repo.tmp / "claude-calls.jsonl")
        )
        claude.preflight(repo.path, run_dir, **limit)

    return run


def test_the_setup_check_is_killed_at_the_limit_its_given(
    preflight, monkeypatch
):
    monkeypatch.setenv("XREVIEW_TEST_MINUTE_SECONDS", "0.25")
    began = time.monotonic()
    with pytest.raises(claude.CallUncertain, match="after 1 minute and"):
        preflight("timeout", minutes=1)
    assert time.monotonic() - began < 10


def test_the_setup_check_runs_a_command_in_an_unsaved_turn(
    repo, run_dir, preflight
):
    preflight()
    logged = last_call(repo)
    assert logged["argv"][4] == "--no-session-persistence"
    assert logged["argv"][5:] == [
        *SESSION_B_FLAGS,
        str(run_dir / "settings.json"),
    ]
    assert "echo xreview-sandbox-ok" in logged["prompt"]


@pytest.mark.parametrize(
    "case, message",
    [
        ("mode_default", "Auto mode isn't available here"),
        ("sandbox_broken", "sandbox couldn't run a shell command"),
        ("startup_fail", "exited before starting"),
    ],
)
def test_the_setup_check_stops_without_auto_or_a_working_sandbox(
    preflight, case, message
):
    with pytest.raises(claude.CallFailed, match=message):
        preflight(case)


@pytest.mark.parametrize(
    "file, data, key",
    [
        (
            "managed-settings.json",
            {"sandbox": {"excludedCommands": ["git *"]}},
            "sandbox.excludedCommands",
        ),
        (
            "managed-settings.d/20-security.json",
            {"sandbox": {"filesystem": {"disabled": True}}},
            "sandbox.filesystem.disabled",
        ),
    ],
)
def test_the_setup_check_stops_when_managed_settings_widen_the_sandbox(
    repo, managed, preflight, file, data, key
):
    path = managed / file
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data))
    with pytest.raises(claude.CallFailed) as caught:
        preflight()
    assert f"`{key}` in {path}" in str(caught.value)
    assert "ask whoever manages this machine" in str(caught.value)
    assert not (repo.tmp / "claude-calls.jsonl").exists()


def test_managed_settings_that_dont_widen_the_sandbox_are_fine(
    managed, preflight
):
    (managed / "managed-settings.json").write_text(
        json.dumps({"sandbox": {"excludedCommands": [], "enabled": True}})
    )
    (managed / "managed-settings.d").mkdir()
    (managed / "managed-settings.d" / ".hidden.json").write_text(
        json.dumps({"sandbox": {"excludedCommands": ["git *"]}})
    )
    (managed / "managed-settings.d" / "broken.json").write_text("{not json")
    preflight()


def test_the_setup_check_tries_a_write_into_its_own_run_folder(
    repo, run_dir, preflight
):
    preflight()
    prompt = last_call(repo)["prompt"]
    assert f"`touch {shlex.quote(str(run_dir / 'probe'))}`" in prompt
    assert "don't retry it or try another way" in prompt
    assert not (run_dir / "probe").exists()


@pytest.mark.parametrize(
    "case, message",
    [
        ("write_allowed", "let a shell command write to the repo"),
        (
            "write_refused_by_rule",
            "couldn't confirm that Claude Code's sandbox",
        ),
    ],
)
def test_the_setup_check_stops_unless_the_os_refuses_the_write(
    run_dir, preflight, case, message
):
    with pytest.raises(claude.CallFailed, match=message):
        preflight(case)
    assert not (run_dir / "probe").exists()


def test_a_linked_worktrees_git_folders_are_write_denied(repo, folders):
    worktree = repo.tmp / "wt"
    repo.git("worktree", "add", "-q", str(worktree))
    deny = claude.settings(worktree, None, [])["sandbox"]["filesystem"][
        "denyWrite"
    ]
    main_git = (repo.path / ".git").resolve()
    assert deny == [
        str(worktree),
        str(main_git / "worktrees" / "wt"),
        str(main_git),
    ]


CREDENTIAL_FILES = (
    ".netrc",
    ".git-credentials",
    ".docker/config.json",
    ".npmrc",
    ".claude.json",
)
CREDENTIAL_FOLDERS = (
    ".ssh",
    ".aws",
    ".gnupg",
    ".config/gcloud",
    ".config/gh",
    ".kube",
    "Library/Keychains",
)
COMMAND_RULES = [
    "Bash(security find-generic-password *)",
    "Bash(security find-internet-password *)",
    "Bash(security dump-keychain *)",
    "Bash(security export *)",
    "Bash(gh auth token *)",
]


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_credential_files_and_commands_are_refused_on_every_platform(
    repo, folders, monkeypatch, platform
):
    """Catches a credential path dropped, one blocked for the shell but not
    the file tools, a file given a folder pattern, a command rule missing
    its `*`, and Codex's sign-in file readable once named."""
    monkeypatch.setattr(sys, "platform", platform)
    home = (repo.tmp / "home").resolve()
    monkeypatch.setenv("HOME", str(home))
    (home / ".netrc").parent.mkdir(parents=True)
    (home / ".netrc").write_text("x\n")
    found = claude.settings(repo.path, None, [])
    deny_read = found["sandbox"]["filesystem"]["denyRead"]
    rules = found["permissions"]["deny"]
    for name in CREDENTIAL_FILES:
        assert str(home / name) in deny_read, name
        assert f"Read(/{home / name})" in rules, name
    for name in CREDENTIAL_FOLDERS:
        assert str(home / name) in deny_read, name
        assert f"Read(/{home / name}/**)" in rules, name
    assert [r for r in rules if r.startswith("Bash(")] == COMMAND_RULES
    auth = folders.codex.resolve() / "auth.json"
    auth.parent.mkdir(parents=True, exist_ok=True)
    auth.write_text("x\n")
    named = claude.settings(repo.path, None, [], shared=[auth])
    assert str(auth) in named["sandbox"]["filesystem"]["denyRead"]
    assert f"Read(/{auth})" in named["permissions"]["deny"]


def test_codexs_folder_is_blocked_both_ways_only_when_given(repo, folders):
    """Catches Codex's folders blocked for reading but not writing, or
    blocked in a review without one."""
    caches = repo.tmp / "home" / "Library" / "Caches"
    folder = (caches / "xreview-codex-reviewer").resolve()
    for given in (folder, None):
        found = claude.settings(repo.path, None, [], codex_folder=given)
        filesystem = found["sandbox"]["filesystem"]
        rule = f"Read(/{folder}/**)"
        present = [
            str(folder) in filesystem["denyRead"],
            str(folder) in filesystem["denyWrite"],
            rule in found["permissions"]["deny"],
        ]
        assert present == [given is not None] * 3


def read_rules(repo) -> list[str]:
    return last_call(repo)["settings"]["permissions"]["deny"]


def test_a_named_conversation_log_stays_readable(repo, folders, call):
    named = folders.logs / f"{OTHER}.jsonl"
    call(shared=(named,))
    rules = read_rules(repo)
    assert f"Read(/{folders.projects}/*/*.jsonl)" not in rules
    assert claude.read_rule(named, folder=False) not in rules
    assert f"Read(/{folders.logs}/*.jsonl)" not in rules
    assert str(named) not in denied(repo)
    assert claude.read_rule(folders.logs / f"{SESSION}.jsonl", False) in rules
    other = folders.projects / "-another-project"
    assert f"Read(/{other}/*.jsonl)" in rules


def test_a_named_file_in_another_review_stays_readable(repo, folders, call):
    reviews = repo.path / ".reviews"
    (reviews / "this").mkdir(parents=True)
    earlier = reviews / "earlier"
    (earlier / "messages").mkdir(parents=True)
    named = earlier / "messages" / "notes.md"
    named.write_text("x\n")
    (earlier / "transcript.md").write_text("x\n")
    call(review=reviews / "this", shared=(named,))
    found = denied(repo)
    assert not any(named.resolve().is_relative_to(Path(p)) for p in found)
    assert str((earlier / "transcript.md").resolve()) in found


def test_the_settings_file_is_compact(run_dir, call):
    call()
    text = (run_dir / "settings.json").read_text()
    assert "\n " not in text
    assert json.loads(text)["outputStyle"] == "default"


def test_a_settings_file_over_claude_codes_limit_stops_the_call(
    repo, call, monkeypatch
):
    monkeypatch.setattr(claude, "SETTINGS_LIMIT", 100)
    with pytest.raises(claude.CallFailed, match="over Claude Code's"):
        call()
    assert not (repo.tmp / "claude-calls.jsonl").exists()


# --- the start and finish halves ---------------------------------------------


def test_both_reviewers_waited_on_together_answer_as_alone(
    repo, folders, monkeypatch
):
    from xreview import procs
    from xreview.providers import codex

    monkeypatch.setenv("PATH", repo.env["PATH"])
    monkeypatch.setenv("FAKE_CLAUDE_SLEEPS", json.dumps({"claude-": 0.5}))
    places = {}
    for name in (
        "codex-together",
        "claude-together",
        "codex-alone",
        "claude-alone",
    ):
        places[name] = repo.tmp / name
        places[name].mkdir()
    with procs.Calls() as calls:
        first = codex.launch(
            calls, "Review this.\n", repo.path, places["codex-together"]
        )
        second = claude.launch(
            calls,
            "Rebut this.\n",
            repo.path,
            places["claude-together"],
            SESSION,
            True,
        )
        assert procs.alive(first.pid, procs.identity(first.pid))
        calls.wait()
    reviewed = codex.finish(first, places["codex-together"])
    rebutted = claude.finish(second, places["claude-together"], SESSION)
    assert reviewed == codex.start(
        "Review this.\n", repo.path, places["codex-alone"]
    )
    assert rebutted == claude.turn(
        "Rebut this.\n", repo.path, places["claude-alone"], SESSION, True
    )
    assert rebutted == "FAKE-CLAUDE-ANSWER"
    for name in ("claude-together", "claude-alone"):
        assert (places[name] / "response.md").read_text() == rebutted


@pytest.mark.parametrize(
    "case, error, message",
    [
        ("startup_fail", claude.CallFailed, "exited before starting"),
        ("error_after_work", claude.CallUncertain, "failed turn"),
        ("timeout", claude.CallUncertain, "timed out after"),
    ],
)
def test_the_finish_half_reads_how_the_turn_ended(
    repo, run_dir, folders, monkeypatch, case, error, message
):
    from xreview import procs

    monkeypatch.setenv("XREVIEW_TEST_MINUTE_SECONDS", "1")
    monkeypatch.setenv("PATH", repo.env["PATH"])
    monkeypatch.setenv("FAKE_CLAUDE_CASE", case)
    with procs.Calls() as calls:
        started = claude.launch(
            calls,
            "Rebut this.\n",
            repo.path,
            run_dir,
            SESSION,
            True,
            minutes=1,
        )
        calls.wait()
    with pytest.raises(error, match=message):
        claude.finish(started, run_dir, SESSION)
    assert not (run_dir / "response.md").exists()

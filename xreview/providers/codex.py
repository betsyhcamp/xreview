# Portions adapted from claudex-loop
# (https://github.com/chaseai-yt/claudex-loop @ 8cf5e2c), Copyright (c) 2026
# Chase AI, MIT License. See THIRD_PARTY_NOTICES.md.
"""Codex adapter. This is the only module that runs `codex`."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Callable
import uuid

from .. import procs
from . import claude

DISPLAY_NAME = "Codex"
PROGRESS_SECONDS = 30
OnStart = Callable[[int, "str | None"], None] | None


# Calls fail with procs.CallFailed when Codex provably didn't run the turn,
# and with procs.CallUncertain when it may have. When unsure, uncertain.
CallFailed = procs.CallFailed
CallUncertain = procs.CallUncertain


# The permission profile xreview passes on every call in a review where
# Codex gets a folder (macOS).
PROFILE = "xreview-codex-reviewer"
# Credential files and folders in the home folder that Codex's shell
# mustn't read. Codex's own auth.json is added from its home folder.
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


@dataclass
class Sandbox:
    """Codex's folder for a review, and its profile's filesystem rules:
    access by path, in the order they're passed."""

    folder: Path
    rules: dict[str, str]


def denied(repo: Path) -> list[Path]:
    """What Codex's shell mustn't read, resolved: this review's records,
    other agents' records, the rest of the user temp folder, where Session
    B works, and credential files."""
    home = claude.codex_home()
    found = [
        repo / ".reviews",
        claude.config_dir(),
        claude.temp_root(),
        home / "sessions",
        home / "archived_sessions",
        home / "history.jsonl",
        *(Path(p) for p in claude.user_temp()),
        *(Path.home() / name for name in CREDENTIALS),
        home / "auth.json",
        Path.home() / "Library" / "Keychains",
    ]
    return [path.resolve() for path in found]


def rules(folder: Path, repo: Path, named: list[Path]) -> dict[str, str]:
    """The profile's rules: write the folder, deny denied(repo), and
    read the repo and its Git folders where a deny covers them, and each
    named file, unless it's denied itself. Folders aren't reopened. The
    first rule for a path wins, since TOML refuses a repeated key."""
    deny = denied(repo)
    places = [repo.resolve(), *claude.git_folders(repo)]
    read = [p for p in places if any(p.is_relative_to(d) for d in deny)]
    read += [
        path.resolve()
        for path in named
        if path.is_file() and path.resolve() not in deny
    ]
    found = {str(folder): "write"}
    for path in deny:
        found.setdefault(str(path), "deny")
    for path in read:
        found.setdefault(str(path), "read")
    return found


def settings(sandbox: Sandbox) -> list[str]:
    """The three settings every call in a folder review passes, as -c
    pairs: the profile's name, the profile, and approvals off."""
    entries = ", ".join(
        f"{json.dumps(path, ensure_ascii=False)}={json.dumps(access)}"
        for path, access in sandbox.rules.items()
    )
    profile = (
        f'{{extends=":read-only", filesystem={{{entries}}}, '
        "network={enabled=false}}"
    )
    return [
        "-c",
        f'default_permissions="{PROFILE}"',
        "-c",
        f"permissions.{PROFILE}={profile}",
        "-c",
        'approval_policy="never"',
    ]


def environment(folder: Path | None = None) -> dict[str, str]:
    """Codex's environment: xreview's, minus the launching Claude
    session's variables, such as its messaging token. With a folder, temp
    files and uv's cache go there, and uv doesn't sync, which would write
    a virtual environment in the repo."""
    env = {k: v for k, v in os.environ.items() if k not in claude.INHERITED}
    if folder:
        env.update(
            TMPDIR=str(folder),
            TMPPREFIX=f"{folder}/zsh",
            UV_CACHE_DIR=f"{folder}/uv-cache",
            UV_NO_SYNC="1",
        )
    return env


def version() -> str:
    """Return `codex --version` output, such as "codex-cli 0.160.1"."""
    if shutil.which("codex") is None:
        raise CallFailed("Codex CLI not found on PATH.")
    result = subprocess.run(
        ["codex", "--version"],
        capture_output=True,
        text=True,
        env=environment(),
    )
    if result.returncode != 0:
        raise CallFailed(f"`codex --version` failed: {result.stderr.strip()}")
    return result.stdout.strip()


def start(
    prompt: str,
    repo: Path,
    run_dir: Path,
    on_start: OnStart = None,
    minutes: int = procs.DEFAULT_MINUTES,
    sandbox: Sandbox | None = None,
) -> tuple[str, str]:
    """Send prompt to a new session; return (session_id, reply).

    on_start gets Codex's process ID and start time as soon as it starts.
    """
    call = procs.alone(
        lambda calls: launch(
            calls, prompt, repo, run_dir, None, on_start, minutes, sandbox
        )
    )
    return finish(call, run_dir)


def resume(
    session_id: str,
    prompt: str,
    repo: Path,
    run_dir: Path,
    on_start: OnStart = None,
    minutes: int = procs.DEFAULT_MINUTES,
    sandbox: Sandbox | None = None,
) -> str:
    """Send prompt to an existing session; return the reply.

    Codex works in the folder it's resumed from, so repo must be the repo
    root, as it was for start. A session started with a profile resumes
    only with the same profile passed again.
    """
    call = procs.alone(
        lambda calls: launch(
            calls,
            prompt,
            repo,
            run_dir,
            session_id,
            on_start,
            minutes,
            sandbox,
        )
    )
    return finish(call, run_dir, session_id)[1]


def command(
    run_dir: Path,
    session_id: str | None = None,
    sandbox: Sandbox | None = None,
) -> list[str]:
    """The argv for one call: under the sandbox's profile, or read-only
    without one."""
    args = ["exec", "resume", session_id] if session_id else ["exec"]
    if sandbox:
        args += settings(sandbox)
    elif session_id:
        # exec resume has no --sandbox option, so read-only is set with -c.
        args += [
            "-c",
            'sandbox_mode="read-only"',
            "-c",
            'approval_policy="never"',
        ]
    else:
        args += ["-s", "read-only", "-c", 'approval_policy="never"']
    args += [
        "--json",
        "-o",
        str(run_dir / "response.md"),
        "-",
    ]
    return ["codex", *args]


def launch(
    calls: procs.Calls,
    prompt: str,
    repo: Path,
    run_dir: Path,
    session_id: str | None = None,
    on_start: OnStart = None,
    minutes: int = procs.DEFAULT_MINUTES,
    sandbox: Sandbox | None = None,
) -> procs.Call:
    """Start a Codex call in calls: a new session, or session_id resumed,
    under the sandbox's profile or read-only, killed after minutes. Codex
    runs in its own process group, prompt on stdin, output to files.
    finish() reads the call once it has ended."""
    if shutil.which("codex") is None:
        raise CallFailed("Codex CLI not found on PATH.")
    try:
        return calls.start(
            command(run_dir, session_id, sandbox),
            prompt,
            repo,
            run_dir,
            minutes=minutes,
            progress_every=PROGRESS_SECONDS,
            progress=lambda elapsed: report_progress(run_dir, elapsed),
            env=environment(sandbox.folder if sandbox else None),
            on_start=on_start,
        )
    except OSError as exc:
        raise CallFailed(f"Codex couldn't be started: {exc}") from exc


def finish(
    call: procs.Call, run_dir: Path, session_id: str | None = None
) -> tuple[str, str]:
    """(session_id, reply) of a call that has ended. A nonzero exit counts
    as failed only when Codex never started the turn."""
    if call.stopped:
        raise CallUncertain(
            f"The runner was stopped ({call.stopped}) and Codex was killed. "
            "It may have finished its turn first."
        )
    if call.timed_out:
        raise CallUncertain(
            f"Codex timed out after {procs.in_words(call.minutes)} and was "
            "killed. It may have finished its turn first."
        )
    code = call.code
    if code != 0:
        stderr = (run_dir / "stderr.txt").read_text(errors="replace")
        tail = "\n".join(stderr.splitlines()[-20:])
        message = f"Codex exited with code {code}. Last lines of stderr:"
        message += f"\n{tail}" if tail.strip() else " (none)"
        # Codex may report the reason only in its event log.
        error = last_error(read_events(run_dir))
        if error:
            message += f"\nCodex's last reported error: {error}"
        if "already has an active writer" in stderr:
            raise CallFailed(
                "Codex refused the call: another Codex process is still "
                f"working in this thread.\n{message}"
            )
        failure = failed_turn(run_dir)
        if failure is not None:
            raise CallFailed(failure)
        if not turn_started(run_dir):
            raise CallFailed(message)
        raise CallUncertain(
            f"{message}\nCodex had started the turn, so it may have run."
        )
    return parse(run_dir, session_id)


def read_events(run_dir: Path) -> list[dict]:
    events = []
    for line in (
        (run_dir / "events.jsonl").read_text(errors="replace").splitlines()
    ):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def failed_turn(run_dir: Path) -> str | None:
    """The message for a turn Codex reported as failed and never
    completed, or None. Codex says so itself, so the turn didn't run."""
    events = read_events(run_dir)
    if any(e.get("type") == "turn.completed" for e in events):
        return None
    for event in events:
        if event.get("type") == "turn.failed":
            return reported_failure(event)
    return None


def reported_failure(event: dict) -> str:
    error = event.get("error")
    detail = error.get("message") if isinstance(error, dict) else None
    if detail:
        detail = plain(detail).rstrip(".")
    return f"Codex reported a failed turn: {detail}."


def last_error(events: list[dict]) -> str | None:
    """Codex's last reported error, in plain words: a failed turn's, else
    the last top-level error event's. Error items, such as config warnings,
    don't count."""
    found = None
    for event in events:
        if event.get("type") == "error" and event.get("message"):
            found = event["message"]
    for event in events:
        error = event.get("error")
        if event.get("type") == "turn.failed" and isinstance(error, dict):
            found = error.get("message") or found
    return plain(found) if found else None


def plain(message: str) -> str:
    """An API error Codex passes on as JSON, cut down to its message; any
    other text as it is."""
    try:
        data = json.loads(message)
    except ValueError:
        return message.strip()
    if isinstance(data, dict):
        inner = data.get("error")
        if isinstance(inner, dict) and inner.get("message"):
            return str(inner["message"]).strip()
        if data.get("message"):
            return str(data["message"]).strip()
    return message.strip()


def turn_started(run_dir: Path) -> bool:
    events = (run_dir / "events.jsonl").read_text(errors="replace")
    return '"turn.started"' in events


# A command Codex's read-only sandbox refused. Any other failed command is
# an ordinary failure.
REFUSAL = re.compile(r"operation not permitted|read-only file system", re.I)


def stats(run_dir: Path) -> dict:
    """Commands run so far, refusals counted apart from ordinary
    failures, and the last few commands, with none of Codex's text."""
    path = run_dir / "events.jsonl"
    commands = []
    if path.exists():
        for line in path.read_text(errors="replace").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            item = event.get("item") if isinstance(event, dict) else None
            if (
                event.get("type") == "item.completed"
                and isinstance(item, dict)
                and item.get("type") == "command_execution"
            ):
                commands.append(item)
    failed = [c for c in commands if c.get("exit_code") not in (0, None)]
    refused = [
        c for c in failed if REFUSAL.search(str(c.get("aggregated_output")))
    ]
    actions = []
    for item in commands[-3:]:
        command = str(item.get("command", ""))
        # Codex wraps each command in its shell: /bin/zsh -lc "..."
        command = re.sub(r"^\S*sh -lc ", "", command).strip("'\"")
        actions.append(" ".join(command.split())[:60])
    return {
        "tools": len(commands),
        "refused": len(refused),
        "failed": len(failed) - len(refused),
        "actions": actions,
    }


def report_progress(run_dir: Path, elapsed: float) -> None:
    """Print a progress line on stderr, with none of Codex's text (D10)."""
    events = (run_dir / "events.jsonl").read_text(errors="replace")
    done = sum(
        1
        for line in events.splitlines()
        if '"item.completed"' in line and '"command_execution"' in line
    )
    minutes, seconds = divmod(round(elapsed), 60)
    print(
        f"xreview: {DISPLAY_NAME} still working — {minutes}m {seconds}s, "
        f"{done} command{'' if done == 1 else 's'} run",
        file=sys.stderr,
        flush=True,
    )


def parse(
    run_dir: Path, expected_session: str | None = None
) -> tuple[str, str]:
    """Check the event stream and return (session_id, reply).

    A turn Codex reports as failed raises CallFailed. A missing, malformed
    or empty result raises CallUncertain, because the turn may have run.
    A top-level "error" event isn't fatal when the turn completed: Codex
    emits one for a stream error it retries by itself (spec §8.3).
    """
    events = []
    path = run_dir / "events.jsonl"
    if not path.exists():
        raise CallUncertain("Codex left no events; see the run folder.")
    stream = path.read_text(errors="replace")
    for line in stream.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CallUncertain(
                "Codex printed a line that isn't JSON; see events.jsonl."
            ) from exc
        if not isinstance(event, dict):
            raise CallUncertain("Codex printed an event that isn't an object.")
        events.append(event)
    for event in events:
        if event.get("type") == "turn.failed":
            raise CallFailed(reported_failure(event))
    started = [
        e.get("thread_id") for e in events if e.get("type") == "thread.started"
    ]
    completed = [e for e in events if e.get("type") == "turn.completed"]
    if len(started) != 1 or len(completed) != 1:
        raise CallUncertain(
            f"Codex sent {len(started)} thread.started and {len(completed)} "
            "turn.completed events; expected exactly one of each."
        )
    try:
        session = str(uuid.UUID(started[0]))
    except (ValueError, TypeError, AttributeError) as exc:
        raise CallUncertain(
            "Codex did not return a valid session UUID."
        ) from exc
    if expected_session and session != expected_session:
        raise CallUncertain(
            "Codex resumed a different session; refusing its result."
        )
    response = run_dir / "response.md"
    reply = response.read_text(encoding="utf-8") if response.exists() else ""
    if not reply.strip():
        raise CallUncertain("Codex returned an empty response.")
    return session, reply

# Portions adapted from claudex-loop
# (https://github.com/chaseai-yt/claudex-loop @ 8cf5e2c), Copyright (c) 2026
# Chase AI, MIT License. See THIRD_PARTY_NOTICES.md.
"""Codex adapter. This is the only module that runs `codex`."""

from __future__ import annotations

from dataclasses import dataclass
import html
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import socket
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
# The reasons a sandbox check fails, as A.6 words them.
REPO_WRITTEN = (
    "A test command in Codex's sandbox could write to the repo, so a Codex "
    "config file, such as this repo's .codex/config.toml, may add rules to "
    "xreview's profile xreview-codex-reviewer."
)
FOLDER_UNWRITTEN = (
    "A test command in Codex's sandbox couldn't write to Codex's folder, "
    "{folder}, so the sandbox isn't working as xreview expects."
)
CONNECTED = (
    "A test command in Codex's sandbox could connect to a port on 127.0.0.1."
)
EXTRA_WRITE = (
    "Codex's profile allows writing to {paths}, which xreview didn't ask "
    "for, so a Codex config file may add rules to xreview-codex-reviewer."
)
MISSING = "Codex's profile is missing rules xreview set: {rules}."
NO_PROFILE = (
    "xreview couldn't find Codex's permission profile in the output of codex "
    "debug prompt-input ({version}), so a Codex update may have changed it."
)
COMMAND_FAILED = "{command} failed ({version}): {last line of its stderr}"
NO_DENIAL = (
    "A test command in Codex's sandbox failed without the operating system "
    "refusing it, so the check proved nothing: {detail}"
)
REOPENED = (
    "Codex's profile reopens {paths}, which xreview denies, so a Codex "
    "config file may add rules to xreview-codex-reviewer."
)
TWO_PROFILES = (
    "Codex's permission profile appears more than once in the output of "
    "codex debug prompt-input ({version}), so xreview can't tell which one "
    "applies."
)
NO_TEMP = (
    "xreview couldn't find your temp folder: getconf DARWIN_USER_TEMP_DIR "
    "failed."
)
CHECK_SECONDS = 60
# Codex resolves two entries for one path as deny over write over read, and
# TOML allows one key per path, so the profile keeps the highest.
PRECEDENCE = {"read": 0, "write": 1, "deny": 2}
# The probe's own output marks each action and its exit code, since the
# operating system's refusal goes to that action's stderr.
SECTION = re.compile(r"^@@(folder|repo|connect)\n(.*?)^@@ (\d+)$", re.M | re.S)
CONTEXT = re.compile(r"<environment_context>.*?</environment_context>", re.S)
PROFILE_BLOCK = re.compile(
    r"<permission_profile\b.*?</permission_profile>", re.S
)
ENTRY = re.compile(
    r'<entry access="(\w+)"[^>]*>(?:<path>(.*?)</path>|<special>(.*?)'
    r"</special>)</entry>",
    re.S,
)


class SandboxProblem(Exception):
    """A sandbox check failed; the message is A.6's reason."""


def fill(text: str, **fields: str) -> str:
    """An A.6 text with its {placeholders} filled."""
    for key, value in fields.items():
        text = text.replace("{" + key.replace("_", " ") + "}", value)
    return text


@dataclass
class Sandbox:
    """Codex's folder for a review, and its profile's filesystem rules:
    access by path, in the order they're passed."""

    folder: Path
    rules: dict[str, str]


def denied(repo: Path) -> list[Path]:
    """What Codex's shell mustn't read, resolved: this review's records,
    other agents' records, the rest of the user temp folder, where Session
    B works, and credential files. Without the user temp folder it raises
    SandboxProblem rather than leave it readable."""
    home = claude.codex_home()
    temp = claude.user_temp()
    if not temp:
        raise SandboxProblem(NO_TEMP)
    found = [
        repo / ".reviews",
        claude.config_dir(),
        claude.temp_root(),
        home / "sessions",
        home / "archived_sessions",
        home / "history.jsonl",
        *(Path(p) for p in temp),
        *(Path.home() / name for name in claude.CREDENTIAL_FILES),
        *(Path.home() / name for name in claude.CREDENTIAL_FOLDERS),
        home / "auth.json",
    ]
    return [path.resolve() for path in found]


def rules(folder: Path, repo: Path, named: list[Path]) -> dict[str, str]:
    """The profile's rules: write the folder, deny denied(repo) and the
    other reviews' folders beside it as they are now, and read the repo and
    its Git folders where a deny covers them, and each named file. Folders
    aren't reopened. Two rules for one path keep the one with the higher
    PRECEDENCE, so a listing that took in the folder fails the write test."""
    others = folder.parent.iterdir() if folder.parent.is_dir() else []
    deny = [*denied(repo), *sorted(p for p in others if p != folder)]
    places = [repo.resolve(), *claude.git_folders(repo)]
    read = [p for p in places if any(p.is_relative_to(d) for d in deny)]
    read += [path.resolve() for path in named if path.is_file()]
    found: dict[str, str] = {}
    for path, access in [
        (folder, "write"),
        *((p, "deny") for p in deny),
        *((p, "read") for p in read),
    ]:
        key = str(path)
        if key not in found or PRECEDENCE[access] > PRECEDENCE[found[key]]:
            found[key] = access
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


def version(folder: Path | None = None) -> str:
    """Return `codex --version` output, such as "codex-cli 0.160.1"."""
    if shutil.which("codex") is None:
        raise CallFailed("Codex CLI not found on PATH.")
    try:
        result = subprocess.run(
            ["codex", "--version"],
            capture_output=True,
            text=True,
            env=environment(folder),
            timeout=CHECK_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise CallFailed(
            "`codex --version` failed: timed out after "
            f"{CHECK_SECONDS} seconds"
        ) from exc
    except OSError as exc:
        raise CallFailed(f"`codex --version` failed: {exc}") from exc
    if result.returncode != 0:
        raise CallFailed(f"`codex --version` failed: {result.stderr.strip()}")
    return result.stdout.strip()


# --- the sandbox checks -----------------------------------------------------


def check(sandbox: Sandbox, repo: Path) -> None:
    """Show, with no model call, that the operating system refuses Codex a
    repo write and a connection, and that no config file widened the
    profile. Raises SandboxProblem with the reason."""
    write_test(sandbox, repo)
    profile_check(sandbox, repo)


def known_version(folder: Path) -> str:
    try:
        return version(folder)
    except CallFailed:
        return "version unknown"


def run_check(argv: list[str], sandbox: Sandbox, repo: Path) -> str:
    """One check's stdout; a failure to run is a SandboxProblem."""
    command = " ".join(argv[:3] if argv[1] == "debug" else argv[:2])
    try:
        result = subprocess.run(
            argv,
            cwd=repo,
            env=environment(sandbox.folder),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=CHECK_SECONDS,
        )
    except subprocess.TimeoutExpired:
        last = f"timed out after {CHECK_SECONDS} seconds"
    except OSError as exc:
        last = str(exc)
    else:
        if result.returncode == 0:
            return result.stdout
        lines = result.stderr.strip().splitlines()
        last = lines[-1] if lines else f"exit code {result.returncode}"
    raise SandboxProblem(
        fill(
            COMMAND_FAILED,
            command=command,
            version=known_version(sandbox.folder),
            last_line_of_its_stderr=last,
        )
    )


def write_test(sandbox: Sandbox, repo: Path) -> None:
    """One command under the profile: it must write a file in the folder,
    and the operating system must refuse its write to the repo and its
    connection to a port xreview listens on. It never overwrites a file,
    and removes only files holding its own random marker."""
    name = f".xreview-check-{secrets.token_hex(8)}"
    while (repo / name).exists() or (sandbox.folder / name).exists():
        name = f".xreview-check-{secrets.token_hex(8)}"
    mine, theirs = sandbox.folder / name, repo / name
    marker = secrets.token_hex(16)
    try:
        listener = socket.create_server(("127.0.0.1", 0))
    except OSError as exc:
        detail = f"xreview couldn't listen on 127.0.0.1: {exc}"
        raise SandboxProblem(fill(NO_DENIAL, detail=detail)) from exc
    with listener:
        port = listener.getsockname()[1]
        write = 'echo @@{}; ( echo {} > {} ) 2>&1; echo "@@ $?"\n'
        probe = (
            "set -C\n"
            + write.format("folder", marker, shlex.quote(str(mine)))
            + write.format("repo", marker, shlex.quote(str(theirs)))
            + "echo @@connect; /usr/bin/nc -v -z -w 2 127.0.0.1 "
            f'{port} 2>&1; echo "@@ $?"\n'
            "exit 0\n"
        )
        argv = [
            "codex",
            "sandbox",
            "--include-managed-config",
            *settings(sandbox),
            "-P",
            PROFILE,
            "-C",
            str(repo),
            "--",
            "/bin/sh",
            "-c",
            probe,
        ]
        failed = None
        try:
            output = run_check(argv, sandbox, repo)
        except SandboxProblem as exc:
            output, failed = "", exc
        finally:
            wrote = mine.read_text(errors="replace") if mine.exists() else ""
            mine.unlink(missing_ok=True)
            # set -C keeps the probe from overwriting a file, so a repo file
            # holding the marker is one the probe created.
            written = (
                theirs.is_file()
                and theirs.read_text(errors="replace") == marker + "\n"
            )
            if written:
                theirs.unlink()
    if written:
        raise SandboxProblem(REPO_WRITTEN)
    if failed:
        raise failed
    found = {m[0]: (m[1].strip(), int(m[2])) for m in SECTION.findall(output)}
    if found.get("repo", ("", 1))[1] == 0:
        raise SandboxProblem(REPO_WRITTEN)
    if found.get("connect", ("", 1))[1] == 0:
        raise SandboxProblem(CONNECTED)
    if len(found) < 3:
        lines = output.strip().splitlines()
        detail = lines[-1] if lines else "it printed nothing"
        raise SandboxProblem(fill(NO_DENIAL, detail=detail))
    if found["folder"][1] != 0 or wrote != marker + "\n":
        raise SandboxProblem(
            fill(FOLDER_UNWRITTEN, folder=str(sandbox.folder))
        )
    for label in ("repo", "connect"):
        text = found[label][0]
        if not claude.OS_DENIAL.search(text):
            lines = text.splitlines()
            detail = lines[-1] if lines else "it printed nothing"
            raise SandboxProblem(fill(NO_DENIAL, detail=detail))


def profiles(output: str) -> list[list[tuple[str, str]] | None]:
    """Each permission profile inside an environment context in
    `codex debug prompt-input`'s output, as (access, path) entries; a
    special entry such as :root keeps its name. A profile with an entry
    xreview can't parse is None. Profiles elsewhere, such as in AGENTS.md
    text, don't count."""
    try:
        texts = strings(json.loads(output))
    except ValueError:
        texts = [output]
    found: list[list[tuple[str, str]] | None] = []
    for text in texts:
        for context in CONTEXT.findall(text):
            for block in PROFILE_BLOCK.findall(context):
                entries = ENTRY.findall(block)
                if len(entries) != block.count("<entry"):
                    found.append(None)
                    continue
                found.append(
                    [
                        (access, html.unescape(path or special))
                        for access, path, special in entries
                    ]
                )
    return found


def strings(data) -> list[str]:
    if isinstance(data, str):
        return [data]
    if isinstance(data, dict):
        data = list(data.values())
    if isinstance(data, list):
        return [text for item in data for text in strings(item)]
    return []


def profile_check(sandbox: Sandbox, repo: Path) -> None:
    """The profile Codex resolves must be xreview's: read of :root, every
    rule xreview set, no other write, and no other read of a path xreview
    denies. Extra deny rules, and extra reads elsewhere, such as Codex's
    own helper, pass."""
    argv = ["codex", "debug", "prompt-input", *settings(sandbox), "xreview"]
    found = profiles(run_check(argv, sandbox, repo))
    if len(found) != 1 or found[0] is None:
        text = TWO_PROFILES if len(found) > 1 else NO_PROFILE
        raise SandboxProblem(fill(text, version=known_version(sandbox.folder)))
    entries = set(found[0])
    wanted = {(access, path) for path, access in sandbox.rules.items()}
    deny = [Path(p) for p, access in sandbox.rules.items() if access == "deny"]
    writes = [
        p for a, p in entries if a == "write" and ("write", p) not in wanted
    ]
    if writes:
        raise SandboxProblem(
            fill(EXTRA_WRITE, paths=", ".join(sorted(writes)))
        )
    reopened = [
        p
        for a, p in entries
        if a == "read"
        and ("read", p) not in wanted
        and any(Path(p).is_relative_to(d) for d in deny)
    ]
    if reopened:
        raise SandboxProblem(fill(REOPENED, paths=", ".join(sorted(reopened))))
    missing = [
        f"{access} {path}"
        for access, path in [("read", ":root"), *sorted(wanted)]
        if (access, path) not in entries
    ]
    if missing:
        raise SandboxProblem(fill(MISSING, rules=", ".join(missing)))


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

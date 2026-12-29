# Portions adapted from claudex-loop
# (https://github.com/chaseai-yt/claudex-loop @ 8cf5e2c), Copyright (c) 2026
# Chase AI, MIT License. See THIRD_PARTY_NOTICES.md.
"""Fake `codex` for the tests, run through a `codex` shim on PATH.

FAKE_CODEX_CASE selects the behavior: ok | exit | timeout | no_thread |
wrong_thread | bad_uuid | dup_thread | dup_completed | turn_failed |
incomplete | nonfatal_error | nonjson | empty | edit_tracked |
edit_then_exit (edits a tracked file, then fails) | commit | create_untracked
| slow (runs one command, then takes a second to finish) | active_writer
(refuses a second writer, as codex-cli 0.160.1 does) | exit_after_start
(starts the turn, then exits nonzero) | commands (runs a command that
works, one the sandbox refuses and one that fails) | turn_failed_exit (as
codex-cli 0.160.1 when the API refuses the model: a config warning, the
turn started, error events, turn.failed with the API's JSON, exit 1 and
nothing on stderr) | silent_error (an error event, exit 1 with nothing on
stderr) | exit_with_errors (two error events and stderr lines, exit 7) |
only_warning (a config-warning item, exit 1 with nothing on stderr).

`codex sandbox` and `codex debug prompt-input` act as codex-cli 0.177.4's
do for xreview's sandbox checks. FAKE_CODEX_SANDBOX picks the repo-write
test's outcome: pass | repo_written | repo_written_failed (then exits 1) |
repo_exists (the target appears first, then the probe's own set -C and
repo write run) | folder_unwritten | connected | no_denial | failed.
FAKE_CODEX_PROFILE picks the profile's: pass | extra_write |
extra_read_outside | extra_read_inside | missing_deny | two_profiles |
no_profile | unknown_entry (a write entry with its attributes in another
order) | failed.

Per call, FAKE_CODEX_CASES and FAKE_CODEX_ANSWERS are JSON objects mapping
part of the run folder's name (from the -o path) to a case or a response,
and FAKE_CODEX_SLEEPS to seconds to wait before responding, so a test can
kill the runner while Codex works.

FAKE_CODEX_LOG, if set, gets one JSON line per reviewer call with the argv,
stdin, working folder and the environment variables the tests look at.
FAKE_CODEX_SIDE_LOG gets the same for every other call, such as
`codex --version`, so reviewer call counts hold. With CODEX_HOME set, each
response is also kept in CODEX_HOME/sessions/rollout.jsonl, as real Codex
keeps its sessions there.
FAKE_CODEX_PIDS, if set, gets the pids of this process and of a child it
starts (timeout case), so tests can check both were killed.
Events follow the shape of real codex-cli 0.160.1 output.
"""

import html
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import time

SESSION = "01a11457-66e5-73e3-8c89-991f3b54c198"
OTHER_SESSION = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
RESPONSE = "Finding 1: nothing real.\n\nFAKE-RESPONSE-BODY\n"


def for_call(variable, default):
    """The value for this call from a JSON object keyed by part of the run
    folder's name."""
    choices = json.loads(os.environ.get(variable) or "{}")
    folder = ""
    if "-o" in sys.argv:
        folder = Path(sys.argv[sys.argv.index("-o") + 1]).parent.name
    # The longest part that matches wins, so "fix-up-decision" beats
    # "decision" for a folder named claude-fix-up-decision-copy.
    matches = [part for part in choices if part in folder]
    return choices[max(matches, key=len)] if matches else default


# Logged besides every CLAUDE* variable, so a test sees any of Session A's
# that leaked, and every XREVIEW_* one, a test's own markers.
WATCHED = ("TMPDIR", "TMPPREFIX", "UV_CACHE_DIR", "UV_NO_SYNC")


def watched() -> dict:
    return {
        k: v
        for k, v in os.environ.items()
        if k.startswith("CLAUDE") or k in WATCHED or k.startswith("XREVIEW_")
    }


def log(variable: str, call: dict) -> None:
    if os.environ.get(variable):
        call = {**call, "cwd": os.getcwd(), "env": watched()}
        with open(os.environ[variable], "a") as f:
            f.write(json.dumps(call) + "\n")


case = for_call("FAKE_CODEX_CASES", os.environ.get("FAKE_CODEX_CASE", "ok"))
if "--version" in sys.argv:
    log("FAKE_CODEX_SIDE_LOG", {"argv": sys.argv[1:]})
    if case == "exit":
        print("codex: broken install", file=sys.stderr)
        sys.exit(7)
    print("codex-cli 0.0.0-fake")
    sys.exit(0)

DENIED = "Operation not permitted"
RULE = re.compile(r'("(?:[^"\\]|\\.)*")=("read"|"write"|"deny")')


def sandbox(case: str) -> int:
    """The repo-write test: the probe's marker, folder file, repo file and
    port come from the script xreview sends."""
    script = sys.argv[sys.argv.index("--") + 3]
    words = shlex.split(script)
    mine, theirs = [words[i + 1] for i, w in enumerate(words) if w == ">"]
    marker = words[words.index(">") - 1]
    port = int(words[words.index("127.0.0.1") + 1])
    if case == "failed":
        print("error: unexpected argument '-P' found", file=sys.stderr)
        return 2
    if case == "folder_unwritten":
        folder = ("folder", f"/bin/sh: {mine}: {DENIED}", 1)
    else:
        Path(mine).write_text(marker + "\n")
        folder = ("folder", "", 0)
    repo = ("repo", f"/bin/sh: {theirs}: {DENIED}", 1)
    if case in ("repo_written", "repo_written_failed"):
        with open(theirs, "x") as f:
            f.write(marker + "\n")
        repo = ("repo", "", 0)
        if case == "repo_written_failed":
            print("error: the sandbox stopped", file=sys.stderr)
            return 1
    elif case == "repo_exists":
        # The probe's own lines run, so its set -C decides whether the
        # planted file is overwritten.
        Path(theirs).write_text("someone else's\n")
        lines = [
            line
            for line in script.splitlines()
            if line == "set -C" or line.startswith("echo @@repo")
        ]
        ran = subprocess.run(
            ["/bin/sh", "-c", "\n".join(lines)], capture_output=True, text=True
        )
        found = re.search(r"@@repo\n(.*?)@@ (\d+)", ran.stdout, re.S)
        repo = ("repo", found[1].strip(), int(found[2]))
    elif case == "no_denial":
        repo = (
            "repo",
            "/bin/sh: cannot create the file: Permission denied",
            1,
        )
    connect = (
        "connect",
        f"nc: connectx to 127.0.0.1 port {port} (tcp) failed: {DENIED}",
        1,
    )
    if case == "connected":
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
        connect = (
            "connect",
            f"Connection to 127.0.0.1 port {port} [tcp/*] succeeded!",
            0,
        )
    for label, text, code in (folder, repo, connect):
        print(f"@@{label}")
        if text:
            print(text)
        print(f"@@ {code}")
    return 0


def entry(path: str, access: str) -> str:
    if path == ":root":
        return f'<entry access="{access}"><special>:root</special></entry>'
    extra = ' escalatable="false"' if access == "deny" else ""
    return (
        f'<entry access="{access}"{extra}><path>{html.escape(path)}</path>'
        "</entry>"
    )


def prompt_input(case: str) -> int:
    """The model's input, with the profile xreview passed, as codex-cli
    0.177.4 renders it, and AGENTS.md text holding a stray profile."""
    if case == "failed":
        print("Error: unknown command 'prompt-input'", file=sys.stderr)
        return 1
    settings = [sys.argv[i + 1] for i, a in enumerate(sys.argv) if a == "-c"]
    profile = next(s for s in settings if s.startswith("permissions."))
    rules = [(json.loads(k), json.loads(v)) for k, v in RULE.findall(profile)]
    reviews = next(p for p, a in rules if p.endswith("/.reviews"))
    if case == "missing_deny":
        rules.remove((reviews, "deny"))
    if case == "extra_write":
        rules.append(("/Users", "write"))
    if case == "extra_read_outside":
        rules.append(("/usr/libexec/codex-helper", "read"))
    if case == "extra_read_inside":
        rules.append((f"{reviews}/inside", "read"))
    rules.append((":root", "read"))
    entries = "".join(entry(path, access) for path, access in sorted(rules))
    if case == "unknown_entry":
        entries += (
            '<entry escalatable="true" access="write"><path>/Users</path>'
            "</entry>"
        )
    found = (
        '<permission_profile type="managed"><file_system type="restricted">'
        f"{entries}</file_system></permission_profile>"
    )
    context = (
        f"<environment_context>\n  <cwd>{os.getcwd()}</cwd>\n  <filesystem>"
        f"{'' if case == 'no_profile' else found}</filesystem>\n"
        "</environment_context>"
    )
    agents = (
        "# AGENTS.md\n\nAn example: <permission_profile><entry access="
        '"write"><path>/</path></entry></permission_profile>'
    )
    texts = [agents, context] + ([context] if case == "two_profiles" else [])
    items = [
        {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": text}],
        }
        for text in texts
    ]
    print(json.dumps(items))
    return 0


if sys.argv[1:2] == ["sandbox"]:
    log("FAKE_CODEX_SIDE_LOG", {"argv": sys.argv[1:]})
    sys.exit(sandbox(os.environ.get("FAKE_CODEX_SANDBOX", "pass")))
if sys.argv[1:3] == ["debug", "prompt-input"]:
    log("FAKE_CODEX_SIDE_LOG", {"argv": sys.argv[1:]})
    sys.exit(prompt_input(os.environ.get("FAKE_CODEX_PROFILE", "pass")))

prompt = sys.stdin.read()
log("FAKE_CODEX_LOG", {"argv": sys.argv[1:], "stdin": prompt})


def emit(event: dict) -> None:
    print(json.dumps(event), flush=True)


REFUSED = json.dumps(
    {
        "type": "error",
        "status": 400,
        "error": {
            "type": "invalid_request_error",
            "message": "The 'gpt-6.2-sol' model is not supported when using "
            "Codex with a ChatGPT account.",
            "code": "model_not_found",
        },
    }
)
if case == "turn_failed_exit":
    emit({"type": "thread.started", "thread_id": SESSION})
    emit(
        {
            "type": "item.completed",
            "item": {
                "id": "item_0",
                "type": "error",
                "message": "Codex is ignoring 1 unrecognized configuration "
                "setting.",
            },
        }
    )
    emit({"type": "turn.started"})
    emit({"type": "error", "message": "Reconnecting... 1/5"})
    emit({"type": "error", "message": REFUSED})
    emit({"type": "turn.failed", "error": {"message": REFUSED}})
    sys.exit(1)
if case == "only_warning":
    emit({"type": "thread.started", "thread_id": SESSION})
    emit(
        {
            "type": "item.completed",
            "item": {"id": "item_0", "type": "error", "message": "A warning."},
        }
    )
    sys.exit(1)
if case in ("silent_error", "exit_with_errors"):
    emit({"type": "thread.started", "thread_id": SESSION})
    if case == "exit_with_errors":
        emit({"type": "error", "message": "Reconnecting... 1/5"})
        print("stderr line 1\nstderr line 2", file=sys.stderr)
    emit({"type": "error", "message": "Something went wrong."})
    sys.exit(1 if case == "silent_error" else 7)
if case == "active_writer":
    thread = "01a1c369-80f1-7912-9b6d-2e554b06f31b"
    print(
        "ERROR codex_core::session: Failed to create session: thread-store "
        f"conflict: thread {thread} already has an active writer\n"
        f"Error: thread/resume: thread/resume failed: thread {thread} already "
        "has an active writer (code -32600)",
        file=sys.stderr,
    )
    sys.exit(1)
if case == "exit":
    for i in range(1, 26):
        print(f"stderr line {i}", file=sys.stderr)
    print("Authentication failed", file=sys.stderr)
    sys.exit(7)
if case == "timeout":
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"]
    )
    if os.environ.get("FAKE_CODEX_PIDS"):
        Path(os.environ["FAKE_CODEX_PIDS"]).write_text(
            f"{os.getpid()} {child.pid}\n"
        )
    time.sleep(60)
if case in ("edit_tracked", "edit_then_exit"):
    Path("a.txt").write_text("changed by the reviewer\n")
if case == "edit_then_exit":
    print("Codex crashed after editing", file=sys.stderr)
    sys.exit(7)
if case == "commit":
    subprocess.run(
        ["git", "commit", "-q", "--allow-empty", "-m", "Reviewer commit"],
        check=True,
    )
if case == "create_untracked":
    Path("reviewer-scratch.txt").write_text("scratch\n")

session = SESSION
if "resume" in sys.argv:
    session = sys.argv[sys.argv.index("resume") + 1]
if case == "wrong_thread":
    session = OTHER_SESSION
if case == "bad_uuid":
    session = "not-a-uuid"
time.sleep(float(for_call("FAKE_CODEX_SLEEPS", 0)))
output = Path(sys.argv[sys.argv.index("-o") + 1])
response = for_call("FAKE_CODEX_ANSWERS", RESPONSE)
output.write_text("" if case == "empty" else response)
if os.environ.get("CODEX_HOME"):
    sessions = Path(os.environ["CODEX_HOME"]) / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    with (sessions / "rollout.jsonl").open("a") as rollout:
        rollout.write(json.dumps({"response": response}) + "\n")

if case == "nonjson":
    print("Reading prompt from stdin...")
threads = {"no_thread": 0, "dup_thread": 2}.get(case, 1)
for _ in range(threads):
    emit({"type": "thread.started", "thread_id": session})
emit({"type": "turn.started"})
if case == "commands":
    for i, (command, code, output) in enumerate(
        [
            ("/bin/zsh -lc 'rg -n retry sync.py'", 0, "12: retry"),
            ("/bin/zsh -lc 'touch x'", 1, "touch: x: Operation not permitted"),
            ("/bin/zsh -lc 'pytest -q'", 1, "1 failed"),
        ]
    ):
        emit(
            {
                "type": "item.completed",
                "item": {
                    "id": f"cmd_{i}",
                    "type": "command_execution",
                    "command": command,
                    "exit_code": code,
                    "aggregated_output": output,
                    "status": "completed",
                },
            }
        )
if case == "exit_after_start":
    print("stream disconnected", file=sys.stderr)
    sys.exit(1)
if case == "slow":
    emit(
        {
            "type": "item.completed",
            "item": {
                "id": "item_1",
                "type": "command_execution",
                "command": "ls",
                "exit_code": 0,
                "status": "completed",
            },
        }
    )
    time.sleep(1)
if case == "nonfatal_error":
    emit({"type": "error", "message": "Reconnecting... 1/5"})
emit(
    {
        "type": "item.completed",
        "item": {"id": "item_0", "type": "agent_message", "text": response},
    }
)
if case == "turn_failed":
    emit({"type": "turn.failed", "error": {"message": "quota exceeded"}})
completions = {"turn_failed": 0, "incomplete": 0, "dup_completed": 2}
for _ in range(completions.get(case, 1)):
    emit(
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }
    )

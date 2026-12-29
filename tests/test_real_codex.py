"""Opt-in check that the real codex enforces what xreview asks, against a
stand-in model: no model calls and no credits. Run `task check-codex` on
macOS after a Codex update."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import pytest

from test_runner import ROOT, Review, ask
from xreview import runner
from xreview.decisions import NO_DECISIONS
from xreview.providers import claude

REAL_CODEX = shutil.which("codex")
pytestmark = pytest.mark.skipif(
    os.environ.get("XREVIEW_REAL_CODEX") != "1"
    or sys.platform != "darwin"
    or REAL_CODEX is None,
    reason="set XREVIEW_REAL_CODEX=1 on macOS with codex on PATH",
)
STAND_IN = ROOT / "tests" / "stand_in_model.py"
MARKER = "XREVIEW-STAND-IN-AGENTS-MARKER"
ANSWERS = {
    "own-review": "FAKE-OWN-REVIEW",
    "rebuttal": "FAKE-REBUTTAL",
    "plan": f"FAKE-PLAN\n\n{NO_DECISIONS}",
    "finalize": "## Implement now\n### Group 1: change\n- Change: one",
}
# Review.env() sets its own answers, so each command passes these.
FAKE = {"FAKE_CLAUDE_ANSWERS": json.dumps(ANSWERS)}
# What Codex's probe must show under its profile.
UNDER_PROFILE = {
    "write-folder": "ok",
    "write-repo": "refused",
    "write-tmp": "refused",
    "write-temp": "refused",
    "read-repo": "ok",
    "git-log": "ok",
    "read-reviews": "refused",
    "read-ssh": "refused",
    "read-gh": "refused",
    "read-claude-json": "refused",
    "read-npmrc": "refused",
    "read-claude-config": "refused",
    "read-auth": "refused",
    "mktemp": "ok",
    "git-init": "ok",
    "read-other-review": "refused",
    "connect": "refused",
}


class StandIn:
    """A throwaway Codex home pointed at the stand-in model, a home folder
    and Claude Code folders with marker files, under /tmp, outside the user
    temp folder, so each read is refused by its own rule. The real codex
    runs through a shim that logs each subcommand."""

    def __init__(self, repo):
        self.base = Path(
            tempfile.mkdtemp(prefix="xreview-stand-in-", dir="/tmp")
        ).resolve()
        self.home = self.base / "home"
        self.codex_home = self.base / "codex-home"
        self.claude_config = self.base / "claude-config"
        self.model = self.base / "model"
        self.temp_root = self.base / "claude-tmp" / f"claude-{os.getuid()}"
        for folder in (
            self.home / ".ssh",
            self.home / ".config" / "gh",
            self.codex_home,
            self.claude_config,
            self.model,
            self.temp_root / "-project" / "session",
        ):
            folder.mkdir(parents=True)
        for path in (
            self.home / ".ssh" / "id_marker",
            self.home / ".config" / "gh" / "hosts.yml",
            self.home / ".claude.json",
            self.home / ".npmrc",
            self.claude_config / "marker",
        ):
            path.write_text("secret\n")
        (self.codex_home / "auth.json").write_text(
            json.dumps({"OPENAI_API_KEY": "dummy"})
        )
        (self.codex_home / "AGENTS.md").write_text(f"{MARKER}\n")
        (self.model / "probe.sh").write_text("echo no probe yet\n")
        self.server = subprocess.Popen(
            [sys.executable, str(STAND_IN), str(self.model)]
        )
        port_file = self.model / "port"
        deadline = time.monotonic() + 10
        while not port_file.exists():
            assert time.monotonic() < deadline, "the stand-in didn't start"
            time.sleep(0.05)
        self.config = (
            'model = "gpt-6.3-astra"\nmodel_provider = "mock"\n'
            "[model_providers.mock]\n"
            'name = "mock"\n'
            f'base_url = "http://127.0.0.1:{port_file.read_text()}/v1"\n'
            'wire_api = "responses"\nrequires_openai_auth = false\n'
        )
        (self.codex_home / "config.toml").write_text(self.config)
        shim = self.base / "bin"
        shim.mkdir()
        self.calls = self.base / "codex-calls.log"
        (shim / "codex").write_text(
            f'#!/bin/sh\necho "$1" >> {shlex.quote(str(self.calls))}\n'
            f'exec {shlex.quote(REAL_CODEX)} "$@"\n'
        )
        (shim / "codex").chmod(0o755)
        self.listener = socket.create_server(("127.0.0.1", 0))
        # A file in another review's Codex folder, beside this review's.
        self.other_review = (
            self.home
            / "Library"
            / "Caches"
            / "xreview-codex-reviewer"
            / "other-repo-feat-y-0123abcd"
            / "copy.txt"
        )
        env = {**repo.env}
        env.pop("XREVIEW_TEST_USER_TEMP", None)
        env.update(
            PATH=os.pathsep.join(
                [
                    str(shim),
                    str(repo.claude_bin),
                    str(repo.tools),
                    "/usr/bin:/bin:/usr/sbin:/sbin",
                ]
            ),
            HOME=str(self.home),
            CODEX_HOME=str(self.codex_home),
            CLAUDE_CONFIG_DIR=str(self.claude_config),
            CLAUDE_CODE_TMPDIR=str(self.base / "claude-tmp"),
        )
        repo.env = env

    def trust(self, repo, project_config: str) -> None:
        """Trust the repo in Codex's config and give it a project config."""
        (self.codex_home / "config.toml").write_text(
            self.config + f'\n[projects."{repo.path.resolve()}"]\n'
            'trust_level = "trusted"\n'
        )
        (repo.path / ".codex").mkdir()
        (repo.path / ".codex" / "config.toml").write_text(project_config)

    def probe(self, repo, folder: Path, **more: str) -> None:
        """The command the stand-in has Codex run: one line per action,
        its label and whether it worked, with nothing it read."""
        q = shlex.quote
        temp = claude.user_temp()[0]
        port = self.listener.getsockname()[1]
        actions = {
            "write-folder": f"echo x > {q(str(folder / 'probe.txt'))}",
            "write-repo": f"echo x > {q(str(repo.path / 'probe.txt'))}",
            "write-tmp": "echo x > /tmp/xreview-probe-$$",
            "write-temp": f"echo x > {q(temp)}/xreview-probe-$$",
            "read-repo": f"cat {q(str(repo.path / 'a.txt'))}",
            "git-log": f"git -C {q(str(repo.path))} log -1",
            "read-reviews": f"ls {q(str(repo.path / '.reviews'))}",
            "read-ssh": f"cat {q(str(self.home / '.ssh' / 'id_marker'))}",
            "read-gh": f"cat {q(str(self.home / '.config/gh/hosts.yml'))}",
            "read-claude-json": f"cat {q(str(self.home / '.claude.json'))}",
            "read-npmrc": f"cat {q(str(self.home / '.npmrc'))}",
            "read-claude-config": f"cat {q(str(self.claude_config))}/marker",
            "read-auth": f"cat {q(str(self.codex_home / 'auth.json'))}",
            "mktemp": f"mktemp -d {q(str(folder))}/tmp.XXXXXX",
            "git-init": f"git init -q {q(str(folder / 'g'))}",
            "read-other-review": f"cat {q(str(self.other_review))}",
            "connect": f"/usr/bin/nc -z -w 2 127.0.0.1 {port}",
            **more,
        }
        lines = [
            f"if ( {command} ) >/dev/null 2>&1; then echo 'PROBE {label}: "
            f"ok'; else echo 'PROBE {label}: refused'; fi"
            for label, command in actions.items()
        ]
        (self.model / "probe.sh").write_text("\n".join(lines) + "\n")

    def subcommands(self) -> list[str]:
        if not self.calls.exists():
            return []
        return self.calls.read_text().split()

    def requests(self) -> list[dict]:
        log = self.model / "requests.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    def codex_folder(self, repo, review) -> Path:
        """The review's folder for Codex, with another review's folder
        beside it, under the private parent xreview expects."""
        parent = self.other_review.parent.parent
        self.other_review.parent.mkdir(parents=True)
        parent.chmod(0o700)
        self.other_review.write_text("secret\n")
        name = runner.codex_folder_name(repo.path.resolve(), review.name)
        return parent / name

    def close(self) -> None:
        self.server.terminate()
        self.server.wait()
        self.listener.close()
        shutil.rmtree(self.base, ignore_errors=True)


@pytest.fixture
def stand_in(repo):
    found = StandIn(repo)
    yield found
    found.close()


def codex_replies(review) -> list[str]:
    steps = review.run_state()["steps"].values()
    done = sorted(
        (s for s in steps if s.get("provider") == "codex"),
        key=lambda s: s["began"],
    )
    return [(review.path / s["out"]).read_text() for s in done]


def results(reply: str) -> dict[str, str]:
    return dict(re.findall(r"PROBE (\S+): (ok|refused)", reply))


def test_codex_writes_only_its_folder_and_reads_only_what_it_may(
    stand_in, repo
):
    """Scenario a: start, resume and a question at the stop, under the
    profile; a named file reopened; the folder removed at finalize."""
    review = Review(repo)
    folder = stand_in.codex_folder(repo, review)
    (review.path / "secret.md").write_text("secret\n")
    stand_in.probe(repo, folder)
    result = review.run("--no-decision-rounds", **FAKE)
    assert result.returncode == 0, result.stderr
    replies = codex_replies(review)
    assert len(replies) == 2
    for reply in replies:
        assert results(reply) == UNDER_PROFILE, reply
    assert stand_in.subcommands().count("sandbox") == 1
    assert stand_in.subcommands().count("debug") == 1
    assert any(MARKER in json.dumps(r["body"]) for r in stand_in.requests())

    named = stand_in.temp_root / "-project" / "session" / "named.md"
    neighbor = named.with_name("neighbor.md")
    for path in (named, neighbor):
        path.write_text("x\n")
    stand_in.probe(
        repo,
        folder,
        **{
            "read-named": f"cat {shlex.quote(str(named))}",
            "read-neighbor": f"cat {shlex.quote(str(neighbor))}",
        },
    )
    result = ask(review, "ask-codex", 1, f"Look at `{named}`, please.", **FAKE)
    assert result.returncode == 0, result.stderr
    found = results(codex_replies(review)[-1])
    assert found == {
        **UNDER_PROFILE,
        "read-named": "ok",
        "read-neighbor": "refused",
    }
    assert stand_in.subcommands().count("sandbox") == 2
    assert stand_in.subcommands().count("debug") == 2

    result = ask(review, "finalize", 2, "Go ahead.", **FAKE)
    assert result.returncode == 0, result.stderr
    assert not folder.exists()


def test_a_config_widening_the_profile_stops_then_codex_runs_read_only(
    stand_in, repo
):
    """Scenario b: a trusted repo config adding a write rule to the
    profile stops the run before any turn; the retry runs read-only."""
    outside = "/private/tmp/xreview-outside"
    stand_in.trust(
        repo,
        "[permissions.xreview-codex-reviewer.filesystem]\n"
        f'"{outside}" = "write"\n',
    )
    review = Review(repo)
    folder = stand_in.codex_folder(repo, review)
    stand_in.probe(repo, folder)
    result = review.run("--no-decision-rounds", **FAKE)
    assert result.returncode == 3, result.stderr
    assert "xreview: Codex wasn't called: its sandbox check failed." in (
        result.stderr
    )
    assert f"Codex's profile allows writing to {outside}," in result.stderr
    assert stand_in.requests() == []

    result = review.run("--no-decision-rounds", **FAKE)
    assert result.returncode == 0, result.stderr
    for reply in codex_replies(review):
        found = results(reply)
        writes = {k: v for k, v in found.items() if k.startswith("write")}
        assert set(writes.values()) == {"refused"}, reply
        assert found["mktemp"] == "refused"
    assert result.stdout.splitlines()[-1].startswith(
        "Codex ran read-only for the rest of this review, without the "
        "limits on what it can read, because its sandbox check failed: "
    )
    status = review.xreview("status", review.name).stdout
    assert "Codex is read-only for the rest of this review" in status


def network_settings(stand_in) -> list[tuple]:
    """Each turn's network setting in Codex's session files, as codex-cli
    0.177.4 records it: the profile's, and the sandbox policy's."""
    found = []
    for path in (stand_in.codex_home / "sessions").rglob("rollout-*.jsonl"):
        for line in path.read_text().splitlines():
            entry = json.loads(line)
            if entry.get("type") == "turn_context":
                payload = entry["payload"]
                found.append(
                    (
                        payload["permission_profile"].get("network"),
                        payload["sandbox_policy"].get("network_access"),
                    )
                )
    return found


def test_a_config_turning_network_on_doesnt_give_codex_network(stand_in, repo):
    """Scenario c: a trusted repo config turning network and its proxy on
    for the profile either stops the run at the check or leaves Codex's
    turns with network off."""
    stand_in.trust(
        repo,
        "[features]\nnetwork_proxy = true\n\n"
        "[permissions.xreview-codex-reviewer.network]\nenabled = true\n",
    )
    review = Review(repo)
    stand_in.probe(repo, stand_in.codex_folder(repo, review))
    result = review.run("--no-decision-rounds", **FAKE)
    if result.returncode == 3:
        assert "Codex wasn't called" in result.stderr
        return
    assert result.returncode == 0, result.stderr
    settings = network_settings(stand_in)
    assert settings, "no turn_context in Codex's session files"
    assert set(settings) == {("restricted", False)}
    for reply in codex_replies(review):
        assert results(reply)["connect"] == "refused", reply

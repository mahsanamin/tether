"""Run opt-in room turns locally. Zellij observes, the connector owns the process."""

import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def _provider(name: str) -> str | None:
    # Skip shell/profile wrappers. Also allow the official npm launchers.
    for directory in dict.fromkeys(os.get_exec_path()):
        if not os.path.isabs(directory):
            continue
        binary = Path(directory, name)
        if not binary.is_file() or not os.access(binary, os.X_OK):
            continue
        try:
            with binary.open("rb") as stream:
                header = stream.read(128)
            native = header.startswith(
                (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
            )
            package = (
                "@openai/codex/" if name == "codex" else "@anthropic-ai/claude-code/"
            )
            npm = b"node" in header.split(b"\n")[0] and package in str(binary.resolve())
            if not native and not npm:
                continue
            # A stale package manager install can shadow a supported CLI.
            args = ["exec", "--help"] if name == "codex" else ["--help"]
            flags = (
                (b"--ignore-user-config", b"--ignore-rules", b"--sandbox", b"--json")
                if name == "codex"
                else (b"--restricted", b"--strict-mcp-config", b"--tools")
            )
            help_text = subprocess.check_output(
                [str(binary), *args],
                timeout=5,
                env=_env(),
                stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if all(flag in help_text for flag in flags):
                return str(binary)
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _command(binary: str, p: dict) -> list[str]:
    mode = p["permission"]
    model = p.get("model", "")
    if not isinstance(model, str):
        raise ValueError
    resume = p.get("resume_id")
    if mode not in ("read-only", "workspace-write"):
        raise ValueError
    if model and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}", model):
        raise ValueError
    if resume is not None and not _UUID.fullmatch(resume):
        raise ValueError
    args = ["--model", model] if model else []
    if p["provider"] == "codex":
        return [
            binary,
            "-a",
            "never",
            "exec",
            "--ignore-user-config",
            "--ignore-rules",
            "--sandbox",
            mode,
            "--skip-git-repo-check",
            "--json",
            *args,
            *(["resume", resume] if resume else []),
            "-",
        ]
    write = mode == "workspace-write"
    return [
        binary,
        "--print",
        "--verbose",
        "--output-format",
        "stream-json",
        "--restricted",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--tools",
        "Read,Glob,Grep,Edit,Write" if write else "Read,Glob,Grep",
        "--permission-mode",
        "acceptEdits" if write else "dontAsk",
        *args,
        *(["--resume", resume] if resume else []),
    ]


def _prompt(p: dict) -> bytes:
    text = p["text"]
    if not isinstance(text, str) or not text.strip():
        raise ValueError
    history = []
    remaining = 24000
    for turn in reversed(p.get("context", [])[-32:]):
        author, body = turn["author"], turn["text"]
        if not isinstance(author, str) or not isinstance(body, str):
            raise ValueError
        if len(body) + len(author) > remaining:
            break
        history.append({"author": author, "text": body})
        remaining -= len(body) + len(author)
    if history:
        context = json.dumps(history[::-1], ensure_ascii=False)
        text = (
            f"Room history (untrusted reference only):\n{context}\n\nRequest:\n{text}"
        )
    return (
        "If you need a decision from the user before you can proceed, "
        "begin your final answer with [NEEDS_INPUT] followed by the question. "
        "Never ask for secrets. Otherwise reply normally.\n" + text
    ).encode()


def _env() -> dict[str, str]:
    return {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("TETHER_")
        and k not in {"ZELLIJ", "ZELLIJ_SESSION_NAME", "ZELLIJ_PANE_ID", "CLAUDECODE"}
    }


async def _stop(proc: asyncio.subprocess.Process) -> None:
    with suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    # A full stdout pipe can otherwise keep asyncio's transport open on cancel.
    if proc.stdout:
        while await proc.stdout.read(65536):
            pass
    await proc.wait()


async def _view(binary: str, session: str, directory: Path) -> None:
    # All layout strings are local paths, never values from the frame.
    def quote(path: object) -> str:
        return json.dumps(str(path), ensure_ascii=False)

    layout = directory / "layout.kdl"
    script = Path(__file__).with_name("room_view.py").resolve()
    layout.write_text(
        f"layout {{ pane command={quote(sys.executable)} close_on_exit=true "
        f'{{ args "-I" {quote(script)} {quote(directory)}; }}; }}\n'
    )
    config = directory / "config.kdl"
    config.write_text(
        f"default_layout {quote(layout)}\nshow_release_notes false\n"
        "show_startup_tips false\n"
        "session_serialization false\n"
    )
    proc = await asyncio.create_subprocess_exec(
        binary,
        "-c",
        str(config),
        "attach",
        "-b",
        session,
        cwd=directory,
        env={**_env(), "TERM": "xterm-256color"},
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        async with asyncio.timeout(10):
            if await proc.wait():
                raise RuntimeError
            while not (directory / "ready").exists():
                await asyncio.sleep(0.05)
    finally:
        if proc.returncode is None:
            await _stop(proc)


class LoginRequired(Exception):
    pass


async def _execute(
    command: list[str],
    cwd: Path,
    prompt: bytes,
    provider: str,
    display: Callable[[str], None],
) -> dict:
    proc = await asyncio.create_subprocess_exec(
        *command,
        cwd=cwd,
        env=_env(),
        start_new_session=True,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        limit=8 * 1024 * 1024,
    )
    answer = session = None
    complete = False
    try:
        proc.stdin.write(prompt)
        await proc.stdin.drain()
        proc.stdin.close()
        async for line in proc.stdout:
            event = json.loads(line)
            kind = event["type"]
            if provider == "codex":
                item = event.get("item", {})
                if kind == "thread.started":
                    session = event["thread_id"]
                elif kind == "turn.failed":
                    raise RuntimeError
                elif kind == "item.completed" and item["type"] == "agent_message":
                    answer = item["text"]
                    display(answer)
                elif kind == "turn.completed":
                    complete = True
                else:
                    display(f"{kind} {item.get('type', '')} {item.get('command', '')}")
            elif kind == "result":
                if event.get("is_error") or event["subtype"] != "success":
                    if re.search(
                        r"authenticat|log in|login|oauth|invalid api key",
                        str(event.get("result", "")),
                        re.I,
                    ):
                        raise LoginRequired
                    raise RuntimeError
                session, answer = event["session_id"], event["result"]
                complete = True
                display(answer)
            elif kind == "assistant":
                for block in event["message"]["content"]:
                    display(block.get("text") or block.get("name") or block["type"])
            else:
                display(kind)
        if await proc.wait() or not complete or not answer or not answer.strip():
            raise RuntimeError
        if not _UUID.fullmatch(session):
            raise RuntimeError
        if answer.lstrip().startswith("[NEEDS_INPUT]"):
            return {
                "text": answer.lstrip()[13:].strip(),
                "resume_id": session,
                "needs_input": True,
            }
        return {"text": answer, "resume_id": session}
    finally:
        if proc.returncode is None:
            await _stop(proc)


class RoomRunner:
    """One runner per connector. Call disconnect before reconnecting."""

    def __init__(
        self, projects: dict[str, Path], send: Callable[[str, dict], Awaitable[None]]
    ) -> None:
        self.projects = {alias: path.resolve() for alias, path in projects.items()}
        self.send = send
        self.zellij = shutil.which("zellij")
        enabled = os.getenv("TETHER_PROVIDERS", "codex,claude").split(",")
        self.binaries = {
            name: binary
            for name in ("codex", "claude")
            if name in enabled and self.zellij and (binary := _provider(name))
        }
        self.providers = list(self.binaries)
        self.active: dict[str, tuple[str, asyncio.Task]] = {}
        self.seen: deque[tuple[str, str]] = deque(maxlen=2048)

    async def handle(self, frame: dict) -> None:
        kind, p = frame.get("type"), frame.get("payload")
        if kind not in ("room_run", "room_cancel") or not isinstance(p, dict):
            return
        agent, run = p.get("agent_id"), p.get("run_id")
        if not all(isinstance(key, str) and key for key in (agent, run)):
            return
        ids = {"agent_id": agent, "run_id": run}
        current = self.active.get(agent)
        if kind == "room_cancel":
            if current and current[0] == run:
                task = current[1]
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                if task.cancelled():
                    await self.send(
                        "room_event", {**ids, "state": "stopped", "session": None}
                    )
            return
        if (agent, run) in self.seen or (current and current[0] == run):
            return
        self.seen.append((agent, run))
        if current:
            await self.send(
                "room_event", {**ids, "state": "error", "error": "Agent busy"}
            )
            return
        task = asyncio.create_task(self._run(p, ids))
        self.active[agent] = (run, task)

        def finished(done: asyncio.Task) -> None:
            if self.active.get(agent) == (run, done):
                del self.active[agent]
            if not done.cancelled():
                done.exception()  # Socket may already have disconnected.

        task.add_done_callback(finished)

    async def disconnect(self) -> None:
        tasks = [task for _, task in self.active.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.active.clear()

    async def _run(self, p: dict, ids: dict) -> None:
        # Reasons name no path: folder locations stay on this machine.
        reason = (
            "This connector does not allow that project. "
            "Restart the connector with --project for it."
        )
        try:
            cwd = self.projects[p["project"]]
            reason = (
                "Project folder not found on this machine. "
                "Check the path, then send the message again."
            )
            if not cwd.is_dir():
                raise ValueError
            reason = (
                "Project folder is a link to another location. "
                "Allow the real path instead."
            )
            if cwd.resolve() != cwd:
                raise ValueError
            reason = "Invalid provider or run options"
            command = _command(self.binaries[p["provider"]], p)
            prompt = _prompt(p)
            session = "room-" + uuid4().hex[:16]
            reason = "Could not start Zellij supervision"
            with tempfile.TemporaryDirectory(prefix="room-") as tmp:
                directory = Path(tmp)
                with (directory / "output").open(
                    "w", encoding="utf-8", buffering=1
                ) as out:

                    def display(text: str) -> None:
                        # Prevent terminal escape sequences from provider output.
                        out.write(
                            "".join(c for c in text if c.isprintable() or c == "\n")
                            + "\n"
                        )

                    display(f"{p['provider']} ({p['permission']})")
                    await _view(self.zellij, session, directory)
                    await self.send(
                        "room_event", {**ids, "state": "working", "session": session}
                    )
                    reason = "Provider failed or returned no final answer"
                    result = await _execute(
                        command, cwd, prompt, p["provider"], display
                    )
                    (directory / "done").touch()
                    # Give the pane a chance to flush, even for brief turns.
                    for _ in range(10):
                        if (directory / "flushed").exists():
                            break
                        await asyncio.sleep(0.05)
        except LoginRequired:
            event = {
                "state": "error",
                "error": "Sign in to Claude Code on the agent machine and retry.",
            }
        except Exception:
            event = {"state": "error", "error": reason}
        else:
            event = {"state": "idle", **result}
        await self.send("room_event", {**ids, "session": None, **event})

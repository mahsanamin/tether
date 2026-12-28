"""Open one agent display in an existing, verified local Zellij session."""

from __future__ import annotations

import asyncio
import contextlib
import sys
import tempfile
from pathlib import Path

from cli.room_runner import _stop
from cli.zellij_focus import _copy
from cli.zellij_new_tab import Source


def executable(path: Path, module: str) -> None:
    """Only local, self-contained Python programs. No shell or command text."""
    python = Path(sys.executable).resolve()
    if not python.is_absolute() or any(c.isspace() for c in str(python)):
        raise ValueError("Cannot launch an isolated display")
    with path.open("xb") as out:
        out.write(f"#!{python} -I\n".encode())
        out.write(Path(__file__).with_name(module).read_bytes())
    path.chmod(0o700)


async def launch(
    source: Source, binary: str, helper: str, title: str, launcher: Path
) -> None:
    """Only a live connection to the original listener can receive a mutation."""
    clients = set()

    async def forward(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        clients.add(task)
        try:
            async with contextlib.AsyncExitStack() as stack:
                stack.callback(writer.close)
                path = source.directory.client(source.session).path
                upstream, remote = await asyncio.open_unix_connection(path)
                stack.callback(remote.close)
                # Check after connecting, before forwarding any bytes. A new
                # listener at the old path must never receive the tab action.
                if (
                    await asyncio.to_thread(
                        Source.capture, source.directory, source.session
                    )
                    != source
                ):
                    return
                await asyncio.gather(_copy(reader, remote), _copy(upstream, writer))
        except OSError:
            pass
        finally:
            clients.discard(task)

    # The CLI can only discover our proxy. An empty home has no serialized
    # sessions to resurrect. The helper's normal create/delete paths are denied.
    with tempfile.TemporaryDirectory(prefix="ta.", dir="/tmp") as tmp:
        root = Path(tmp)
        sockets = root / source.directory.sockets.name
        sockets.mkdir(mode=0o700)
        executable(root / "zellij", "zellij_agent_guard.py")
        (root / "python3").symlink_to(sys.executable)
        env = dict(
            HOME=tmp,
            TMPDIR=tmp,
            TERM="xterm-256color",
            LANG="en_US.UTF-8",
            PATH=f"{tmp}:/usr/bin:/bin",
            ZELLIJ_SOCKET_DIR=tmp,
            TETHER_TAB_SESSION=source.session,
            TETHER_TAB_BINARY=binary,
        )
        async with await asyncio.start_unix_server(
            forward, path=sockets / source.session
        ):
            proc = await asyncio.create_subprocess_exec(
                helper,
                source.session,
                title,
                "--launcher",
                str(launcher),
                "--close-on-exit",
                "--no-focus",
                env=env,
                cwd=tmp,
                start_new_session=True,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                if await proc.wait() or not (root / "issued").is_file():
                    raise ValueError("Zellij did not confirm a new tab")
            finally:
                if proc.returncode is None:
                    await _stop(proc)
                for task in clients:
                    task.cancel()
                await asyncio.gather(*clients, return_exceptions=True)

"""Create one shell tab on the standalone viewer's original Zellij socket."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Callable
from dataclasses import dataclass

from cli import zellij_contract as modern
from cli.zellij_tabs import Directory, Layout, _layout
from server import protocol as P

VERIFY_SECONDS = 8.0


class Unconfirmed(Exception):
    """The one mutation may have reached Zellij. Never send it again."""


@dataclass(frozen=True)
class Source:
    directory: Directory
    session: str
    identity: str

    @classmethod
    def capture(cls, directory: Directory, session: str) -> Source | None:
        """Bind before attaching. An unverified stream can still be viewed."""
        try:
            identity, _ = directory.metadata_for(session)
        except (ValueError, OSError):
            return None
        return cls(directory, session, identity)

    def _read(self, names: list[str]) -> Layout | None:
        try:
            identity, text = self.directory.metadata_for(self.session)
        except (ValueError, OSError):
            # Zellij truncates the file in place before rewriting it.
            return None
        if identity != self.identity:
            raise ValueError("Zellij session changed")
        try:
            return _layout(
                text,
                identity,
                names,
                require_tab_id=self.directory.socket_id is not None,
            )
        except (ValueError, KeyError, IndexError, TypeError, RecursionError):
            return None

    async def create(
        self, sessions: list[dict], live: Callable[[], bool]
    ) -> tuple[dict, dict]:
        """Check, mutate once, then poll only the live inventory and metadata."""
        bound = await asyncio.to_thread(self.directory.bind, sessions)
        if bound.get(self.session) != self.directory:
            raise ValueError("Unverified socket")
        [row] = [s for s in sessions if s["name"] == self.session]
        expected = P.session_tabs(row)
        if not expected or len(expected) >= P.MAX_SESSION_TABS:
            raise ValueError("Incomplete or full tab list")
        if (
            await asyncio.to_thread(Source.capture, self.directory, self.session)
            != self
        ):
            raise ValueError("Stale socket")
        async with self.directory.client(self.session) as client:
            before = await client.names()
            original = await asyncio.to_thread(self._read, before)
            name = "Shell " + secrets.token_hex(6)
            if (
                not live()
                or name in before
                or not original
                or not original.panes
                or original.report()["session_tabs"] != expected
            ):
                raise ValueError("Stale tab list")
            try:
                created = await client.new_tab(name)
                # Live names can change a second before the KDL file. Only
                # retry observation, never the NewTab action.
                while live():
                    names = await client.names()
                    if names.count(name) > 1 or len(names) > P.MAX_SESSION_TABS:
                        raise Unconfirmed
                    if name in names:
                        current = await asyncio.to_thread(self._read, names)
                        matches = (
                            [
                                t
                                for t in current.targets.values()
                                if t.tab["name"] == name
                            ]
                            if current
                            else []
                        )
                        if len(matches) == 1:
                            [target] = matches
                            if target.pane in original.panes:
                                raise Unconfirmed
                            if isinstance(client, modern.PaneClient):
                                if (
                                    created != (target.tab_id, target.pane)
                                    or target.tab_id in original.tab_ids
                                ):
                                    raise Unconfirmed
                                await client.verify(
                                    name, target.tab_id, target.pane, standalone=True
                                )
                            return current.report(), target.tab
                    await asyncio.sleep(0.08)
                raise Unconfirmed
            except Unconfirmed:
                raise
            except Exception as exc:
                raise Unconfirmed from exc

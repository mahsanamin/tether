"""Restricted Zellij executable for a_c_zellij_tab, in a private socket namespace.

The helper normally recreates missing sessions, retries creation when detached
and can focus its first new-tab action even with --no-focus. Permit only reads,
a temporary client and one unfocused layout on the connector's pinned socket.
"""

import os
import subprocess
import sys
from pathlib import Path


def main(args: list[str]) -> None:
    binary = os.environ["TETHER_TAB_BINARY"]
    session = os.environ["TETHER_TAB_SESSION"]
    action = ["--session", session, "action"]
    if args in (
        ["list-sessions", "-n"],
        ["attach", session],
        [*action, "query-tab-names"],
        [*action, "list-clients"],
    ):
        os.execv(binary, [binary, *args])
    if args[:4] != [*action, "new-tab"] or args[4:-1] not in (
        ["--layout"],
        ["--no-focus", "--layout"],
    ):
        sys.exit(1)
    directory = Path(__file__).parent
    layout = Path(args[-1])
    if layout.parent != directory or layout.suffix != ".kdl" or not layout.is_file():
        sys.exit(1)
    clients = subprocess.check_output([binary, *action, "list-clients"], timeout=3)
    if not any(line.strip() for line in clients.splitlines()[1:]):
        # Let the helper bring up its private PTY before the one real action.
        sys.exit(1)
    (directory / "issued").touch(exist_ok=False)
    os.execv(
        binary, [binary, *action, "new-tab", "--no-focus", "--layout", str(layout)]
    )


if __name__ == "__main__":
    main(sys.argv[1:])

"""Create or inspect rooms. Use --session ID from Join room or a member file."""

import argparse
import asyncio
import json
import os
import re
import signal
import sys
from collections.abc import Awaitable, Callable
from uuid import uuid4

from cli import room_client
from cli.room_client import Data, RoomError, Scope
from cli.room_member import MAX_HISTORY, Member
from cli.room_member_config import MEMBER_FILE, invitation
from cli.room_member_data import DEFAULT_LIMIT, FIELDS, KINDS, MAX_INTENT, MAX_POST
from server.agent_options import APPEARANCE

# Room text must not drive the terminal, reorder it or fake a line of output.
UNSAFE = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]"
)


def safe(text: str) -> str:
    return UNSAFE.sub("\ufffd", text.replace("\r\n", "\n"))


def line(text: str) -> str:
    return safe(re.sub(r"[\r\n\t]+", " ", text))


def read_scope() -> Scope:
    scope = Scope.from_env()
    if not scope.rooms:
        raise RoomError(
            "Set TETHER_MCP_ROOMS to the room IDs this command may read. "
            "The created option only works inside tether-mcp."
        )
    return scope


async def create(args: argparse.Namespace) -> Data:
    rid = args.request_id or str(uuid4())
    try:
        room_id = await room_client.create_room(
            {"title": args.title, "request_id": rid}
        )
    except RoomError as exc:
        if not exc.unconfirmed:
            raise
        raise RoomError(
            f"{exc}\nTo retry safely, repeat the command with --request-id {line(rid)}"
        ) from None
    return {"room_id": room_id, "link": room_client.room_link(room_id)}


def show_create(result: Data) -> None:
    print(f"Created room {result['room_id']}\n{result['link']}")


async def list_(args: argparse.Namespace) -> Data:
    return await room_client.list_rooms({}, read_scope())


def show_list(result: Data) -> None:
    for room in result["rooms"]:
        print(f"\n{line(room['title'])}\n  {room['room_id']}\n  {room['link']}")
    if not result["rooms"]:
        print("\nNone of the allowed rooms exist.")


async def read(args: argparse.Namespace) -> Data:
    query = {"room_id": args.room_id, "limit": args.limit}
    if args.cursor is not None:
        query["cursor"] = args.cursor
    return await room_client.read_room(query, read_scope())


def show_read(result: Data) -> None:
    print(result["link"])
    for message in result["messages"]:
        print(f"\n{line(message['author'])}  {line(message['at'])}")
        for row in safe(message["text"]).split("\n"):
            print(f"    {row}")
        if message["truncated"]:
            print(f"  Shortened. Full message: {message['link']}")
    if not result["messages"]:
        print("\nNo messages.")
    if result["next_cursor"]:
        print(f"\nOlder messages: --cursor {result['next_cursor']}")


async def agents(args: argparse.Namespace) -> Data:
    return await room_client.list_agents({"room_id": args.room_id}, read_scope())


def show_agents(result: Data) -> None:
    print(result["link"])
    for agent in result["agents"]:
        print(f"  {line(agent['name'])}  {line(agent['provider'])}  {agent['state']}")
    if not result["agents"]:
        print("  No agents.")
    if result["truncated"]:
        print("  More agents are in the room.")


async def participate(args: argparse.Namespace) -> Data:
    if hasattr(args, "session"):
        from cli.session_chat import join, session_member

        member = session_member(args)
        if args.command == "join":
            return await join(member, {"limit": args.limit})
        if args.command == "post" and args.stdin:
            args.text = sys.stdin.read(MAX_POST + 1)
    else:
        member = args.member
    if args.command == "read" and args.all:
        return await member.read_all(args.limit)
    name = "read" if args.command == "wait" else args.command
    action = "room_" + name.replace("-", "_")
    query = {k: v for k, v in vars(args).items() if k in FIELDS[action]}
    if args.command == "wait":
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
        try:
            return await member.wait(
                query, args.seconds, args.mentions, follow=args.follow
            )
        finally:
            loop.remove_signal_handler(signal.SIGTERM)
    return await member.call(action, query)


async def leave(args: argparse.Namespace) -> Data:
    invite = args.member.invitation
    if args.confirm is None:
        return {
            "room_id": invite.room_id,
            "member_id": invite.member_id,
            "left": False,
            "effect": (
                "Leaving permanently revokes this invitation, closes its connections "
                "and removes its pending agent requests and any lead permission. "
                "Past messages and other members stay. Rejoining requires a new "
                "invitation. The local file stays unchanged."
            ),
        }
    if len(args.confirm) != 1:
        raise RoomError("Confirm the room and member IDs exactly once.")
    return await args.member.leave(*args.confirm[0])


def show_leave(result: Data) -> None:
    room, member = result["room_id"], result["member_id"]
    if result["left"]:
        print(f"Member {member} left room {room}. This invitation cannot rejoin.")
        print(f"Request: {result['request_id']}")
    else:
        print(f"Local preview only.\nRoom {room}\nMember {member}")
        print(result["effect"])
        print(f"To confirm, run tether-room leave --confirm {room} {member}")


def show_member(result: Data) -> None:
    if "rooms" in result:
        print(result["rooms"][0]["room_id"])
        return
    print(f"Room {result['room_id']}")
    if "member" in result:
        member = result["member"]
        lead = " (lead)" if member["lead"] else ""
        print(f"Joined as @{member['name']} ({member['kind']}){lead}")
        print(result["help"])
    if "agents" in result:
        for agent in result["agents"]:
            paused = "paused" if agent["paused"] else "unpaused"
            print(
                f"  {agent['id']}  @{agent['name']}  {agent['provider']}  "
                f"{agent['state']}  {paused}"
            )
        if not result["agents"]:
            print("  No managed agents.")
        if result["truncated"]:
            print("  More agents are in the room.")
    if "messages" in result:
        for msg in result["messages"]:
            print(
                f"\n{msg['message_id']}  {line(msg['author'])} "
                f"({msg['author_kind']})  {line(msg['at'])}"
            )
            for row in safe(msg["text"]).split("\n"):
                print(f"    {row}")
            if msg["truncated"]:
                print("  Message shortened.")
        if result.get("timed_out"):
            print("Wait expired without a matching message.")
        elif not result["messages"]:
            print("No messages.")
        if result["has_more"]:
            print(f"More messages available. Use read --after {result['cursor']}")
        elif result["cursor"]:
            print(f"Cursor: --after {result['cursor']}")
    if "request_id" in result:
        if "message_id" in result:
            print(f"Posted message {result['message_id']}")
        elif "agent_request_id" in result:
            print(f"Pending owner review: {result['agent_request_id']}")
        elif "icon" in result:
            print(f"Your icon is {result['icon'] or 'default'}.")
            print(f"Your color is {result['color'] or 'auto'}.")
        else:
            print(f"Pause acknowledged for {result['agent_id']}")
        print(f"Request: {result['request_id']}")


def show_intent(result: Data) -> None:
    print(f"Room {result['room_id']}")
    if result["status"] == "read":
        if result["intent"] is None:
            print("You have no work statement.")
        else:
            print(f"Your work statement: {line(result['intent']['text'])}")
            print(f"Set at {line(result['intent']['at'])}")
        return
    if result["status"] == "set":
        print(f"Work statement set at {line(result['at'])}")
    else:
        print("Work statement cleared.")
    print(f"Request: {result['request_id']}")


class RoomParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # Don't echo arbitrary values from invalid flags or arguments.
        super().error("Invalid arguments. Use --help for usage.")


def parser(*, session: bool = False) -> argparse.ArgumentParser:
    root = RoomParser(prog="tether-room", description=__doc__, allow_abbrev=False)
    if session:
        root.add_argument("--session", required=True, help="member ID from Join room")
    commands = root.add_subparsers(dest="command", required=True)
    output = argparse.ArgumentParser(add_help=False)
    output.add_argument("--json", action="store_true", help="print one JSON object")

    def add(
        name: str,
        run: Callable[[argparse.Namespace], Awaitable[Data]],
        show: Callable[[Data], None],
        summary: str,
    ) -> argparse.ArgumentParser:
        command = commands.add_parser(
            name,
            parents=[output],
            help=summary,
            description=summary,
            allow_abbrev=False,
        )
        command.set_defaults(run=run, show=show)
        return command

    if not session and MEMBER_FILE in os.environ:
        root.set_defaults(member=Member(invitation()))
        add("list", participate, show_member, "Confirm the invited room.")
        add("agents", participate, show_member, "List managed agents and pause status.")
        command = add(
            "leave",
            leave,
            show_leave,
            "Preview giving up this invitation permanently. Confirm to leave.",
        )
        command.add_argument(
            "--confirm",
            nargs=2,
            action="append",
            metavar=("ROOM_ID", "MEMBER_ID"),
            help="permanently leave using both IDs from the local preview",
        )
    if session or MEMBER_FILE in os.environ:
        for name, summary in (
            ("join", "Join and read one page from saved progress."),
            ("read", "Read a page forward from saved progress or a chosen start."),
            ("wait", "Wait for one matching page. Press Ctrl-C to stop."),
        ):
            command = add(name, participate, show_member, summary)
            command.add_argument(
                "--limit",
                type=int,
                default=DEFAULT_LIMIT,
                help="messages per page, 1 to 20 (default 12)",
            )
            if name == "join" and session:
                command.add_argument("room_id")
                command.add_argument(
                    "--running",
                    action="store_true",
                    help="Verify this running provider conversation.",
                )
                command.add_argument("--server", required=True, help="Tether origin")
                command.add_argument("--as", required=True, dest="member_name")
                command.add_argument("--kind", required=True, choices=KINDS)
            if name != "join":
                start = command.add_mutually_exclusive_group()
                start.add_argument(
                    "--after",
                    default=argparse.SUPPRESS,
                    help="read after this visible message UUID",
                )
                start.add_argument(
                    "--from-start",
                    dest="after",
                    action="store_const",
                    const=None,
                    default=argparse.SUPPRESS,
                    help="reread from the earliest allowed message",
                )
                if name == "read":
                    start.add_argument(
                        "--all",
                        action="store_true",
                        help=f"read allowed history, up to {MAX_HISTORY} messages",
                    )
            if name == "wait":
                command.add_argument(
                    "--seconds",
                    type=int,
                    default=30,
                    help="1 to 300 seconds (default 30), per poll with --follow",
                )
                command.add_argument(
                    "--mentions",
                    action="store_true",
                    help="show only @mentions, advancing past others",
                )
                command.add_argument(
                    "--follow",
                    action="store_true",
                    help="keep polling while idle, stop on connection loss or Ctrl-C",
                )
        for name, summary in (
            ("post", "Post plain text without starting a turn."),
            ("appearance", "Change your own room icon, color or both."),
            ("request-agent", "Ask the room owner to review an agent request."),
            ("pause", "Pause a managed agent as the appointed lead."),
        ):
            if session and name not in ("post", "appearance"):
                continue
            command = add(name, participate, show_member, summary)
            command.add_argument(
                "--request-id",
                default=argparse.SUPPRESS,
                help="fresh UUID, reuse only for an identical retry",
            )
            if name == "appearance":
                for key, palette in APPEARANCE.items():
                    command.add_argument(
                        "--" + key,
                        default=argparse.SUPPRESS,
                        choices=palette,
                        metavar=key.upper(),
                        help=f"choose {', '.join(palette[1:])} or '' to reset",
                    )
            elif name == "post" and session:
                text = command.add_mutually_exclusive_group(required=True)
                text.add_argument("text", nargs="?")
                text.add_argument(
                    "--stdin", action="store_true", help="read plain text from stdin"
                )
            elif name == "post":
                command.add_argument("text")
            elif name == "request-agent":
                command.add_argument("name")
                command.add_argument("provider", choices=KINDS)
                command.add_argument("reason")
            else:
                command.add_argument("agent_id")
        if session:
            return root
        command = add(
            "intent",
            participate,
            show_intent,
            "Read, set or clear your own work statement for the room owner to see.",
        )
        change = command.add_mutually_exclusive_group()
        change.add_argument(
            "--mine",
            dest="text",
            metavar="TEXT",
            default=argparse.SUPPRESS,
            help=f"set your statement to one line, 1 to {MAX_INTENT} characters",
        )
        change.add_argument(
            "--clear",
            action="store_const",
            const=True,
            default=argparse.SUPPRESS,
            help="remove your statement",
        )
        command.add_argument(
            "--request-id",
            default=argparse.SUPPRESS,
            help="with --mine or --clear, reuse only for an identical retry",
        )
        return root

    command = add("create", create, show_create, "Create an empty room.")
    command.add_argument("title")
    command.add_argument("--request-id", help="UUID to reuse when retrying a creation")
    add("list", list_, show_list, "List the rooms in TETHER_MCP_ROOMS.")
    command = add("read", read, show_read, "Read recent messages, oldest first.")
    command.add_argument("room_id")
    command.add_argument(
        "--limit",
        type=int,
        default=room_client.DEFAULT_PAGE,
        help=f"messages per page, 1 to {room_client.MAX_PAGE}",
    )
    command.add_argument("--cursor", help="next_cursor from the previous page")
    command = add("agents", agents, show_agents, "List a room's agents.")
    command.add_argument("room_id")
    return root


def main() -> None:
    try:
        args = parser(session=sys.argv[1:2] == ["--session"]).parse_args()
        result = asyncio.run(args.run(args))
    except RoomError as exc:
        sys.exit(f"tether-room: {exc}")
    except KeyboardInterrupt:
        sys.exit(130)
    except asyncio.CancelledError:
        sys.exit(143)
    try:
        if args.json:
            print(json.dumps(result))
        else:
            sys.stdout.reconfigure(errors="replace")
            if "notice" in result:
                print(result["notice"])
            args.show(result)
        sys.stdout.flush()
    except BrokenPipeError:
        # The reader left early, for example head. Stop Python's exit flush too.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(1)

"""Create and inspect Tether rooms from a terminal, using the MCP room scope."""

import argparse
import asyncio
import json
import os
import re
import sys
from uuid import uuid4

from cli import room_client
from cli.room_client import Data, RoomError, Scope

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


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="tether-room", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    output = argparse.ArgumentParser(add_help=False)
    output.add_argument("--json", action="store_true", help="print one JSON object")

    def add(name, run, show, summary) -> argparse.ArgumentParser:
        command = commands.add_parser(
            name, parents=[output], help=summary, description=summary
        )
        command.set_defaults(run=run, show=show)
        return command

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
    args = parser().parse_args()
    try:
        result = asyncio.run(args.run(args))
    except RoomError as exc:
        sys.exit(f"tether-room: {exc}")
    except KeyboardInterrupt:
        sys.exit(130)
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

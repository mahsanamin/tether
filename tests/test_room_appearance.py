"""An appearance edit can change only the selected record's two palette fields."""

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from test_room_member_waits import broadcasts
from test_room_members import (
    AGENT,
    MEMBER,
    call,
    change,
    denied,
    frame,
    invite,
    member,
    owner,
    register,
    server,
    snapshot,
)
from test_room_members_controls import quiet_connector
from test_rooms import Socket, peers, request, setup

from cli.room_runner import _final_answer
from server import main


def test_appearance_is_bound_to_the_joined_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        owner(client) as other,
        client.websocket_connect("/ws/terminal") as connector,
    ):
        register(connector)
        created = change(ui, "room_create", title="Team", agent=AGENT)
        room = created["room_id"]
        first = invite(ui, room)
        second = invite(ui, room, "Writer")
        ids = dict(room_id=room, member_id=first["member_id"])
        change(ui, "room_member_update", **ids, icon="bug", error="stale_request")
        with client.websocket_connect(MEMBER) as stranger:
            call(stranger, frame("room_appearance", icon="bug"), error="unauthorized")
        with member(client, first) as a, member(client, second) as b:
            call(a, frame("room_read", wait_mode="mentions"))
            before = snapshot(ui, room)
            for invalid, error in (
                ({}, "invalid_request"),
                (dict(icon="bug", color="red"), "invalid_color"),
                (dict(icon="custom", color="rose"), "invalid_icon"),
                (dict(icon=[]), "invalid_icon"),
                (dict(color=None), "invalid_color"),
                (dict(color=False), "invalid_color"),
                (dict(color="teal", role="Edit"), "invalid_request"),
                (dict(color="teal", permission="workspace-write"), "invalid_request"),
                (dict(icon="bug", agent_id=created["agent_id"]), "invalid_request"),
                (dict(icon="bug", member_id=second["member_id"]), "invalid_request"),
                (dict(icon="bug", room_id=room), "invalid_request"),
                (dict(icon="bug", lead=True), "invalid_request"),
            ):
                call(a, frame("room_appearance", **invalid), error=error)
            for action in ("room_agent_update", "room_member_update"):
                call(a, frame(action, **ids, color="teal"), error="forbidden")
            change(
                ui,
                "room_member_update",
                **ids,
                icon="bug",
                role="Lead",
                error="invalid_request",
            )
            change(ui, "room_member_update", **ids, color="red", error="invalid_color")
            assert snapshot(ui, room) == before

            rid = str(uuid4())
            edit = frame("room_appearance", request_id=rid, icon="search")
            ack = call(a, edit)
            assert ack == dict(**ids, request_id=rid, icon="search", color="")
            left, right = before["members"]
            expected = dict(before, members=[dict(left, icon="search"), right])
            assert snapshot(other, room) == snapshot(ui, room) == expected
            assert call(a, edit) == ack
            assert call(a, frame("room_appearance", icon="search"))["color"] == ""
            assert not broadcasts(ui)
            call(
                a,
                frame("room_appearance", request_id=rid, icon="search", color=""),
                error="stale_request",
            )
            call(
                a, frame("room_post", request_id=rid, text="No"), error="stale_request"
            )
            assert (
                call(b, frame("room_appearance", request_id=rid, color="blue"))["icon"]
                == ""
            )
            owner_edit = frame(
                "room_member_update", **ids, request_id=rid, color="teal"
            )
            receipt = call(ui, owner_edit, ui=True)
            assert call(other, owner_edit, ui=True) == receipt
            call(a, edit, error="stale_request")
            assert (
                call(a, frame("room_appearance", color="", icon="pen"))["color"] == ""
            )
            call(ui, owner_edit, ui=True, error="stale_request")
            expected["members"] = [
                dict(left, icon="pen", color=""),
                dict(right, color="blue"),
            ]
            assert snapshot(ui, room) == expected
            assert not main.hub.rooms.runs
            quiet_connector(connector)

    with server(monkeypatch) as client, owner(client) as ui:
        saved = snapshot(ui, room)
        assert saved["members"] == expected["members"]
        assert not saved["messages"]
        with member(client, first) as a:
            call(a, edit, error="stale_request")
        change(ui, "room_member_revoke", **ids)
        denied(client, **first)
        call(ui, owner_edit, ui=True, error="stale_request")


@pytest.mark.parametrize(
    "answer",
    [
        'I chose [APPEARANCE] {"icon":"bot"}\nOK',
        '    [APPEARANCE] {"icon":"bot"}\nOK',
        '```\n[APPEARANCE] {"icon":"bot"}\n```',
        '[APPEARANCE] {"icon":"bot"}',
        '[APPEARANCE] {"icon":"bot"}\n  ',
        '[APPEARANCE] {"icon":"bot"}\n[NEEDS_INPUT]  ',
        '[APPEARANCE] {"icon":"bot"}\n[APPEARANCE] {"color":"teal"}\nOK',
        '[APPEARANCE] {"icon":"bug","icon":"bot"}\nOK',
        '[APPEARANCE] {"color":"blue","name":"Scout"}\nOK',
        '[APPEARANCE] {"icon":"bot","role":"Edit"}\nOK',
        '[APPEARANCE] {"icon":"bot","permission":"workspace-write"}\nOK',
        '[APPEARANCE] {"icon":"bot","agent_id":"another"}\nOK',
        '[APPEARANCE] {"color":"teal","tools":["Write"]}\nOK',
        '[APPEARANCE] {"color":"teal","icon":"unknown"}\nOK',
        '[APPEARANCE] {"color":"teal"} extra\nOK',
        '[APPEARANCE] {"icon":false}\nOK',
        "[APPEARANCE] {}\nOK",
        "[APPEARANCE] []\nOK",
        "[APPEARANCE] {broken\nOK",
        "[APPEARANCE] " + "[" * 1000 + "\nOK",
    ],
)
def test_invalid_or_quoted_directives_remain_text(answer: str) -> None:
    assert _final_answer(answer) == {"text": answer}


def test_only_the_directive_line_is_removed_from_a_normal_answer() -> None:
    body = "    indented\n\nTrailing spaces  \n"
    assert _final_answer('[APPEARANCE] {"color":""}\r\n' + body) == {
        "text": body,
        "appearance": {"color": ""},
    }


def test_only_a_matching_completed_turn_can_apply_appearance(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "rooms.db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            await hub.ui_message(ui, request("room_send", **ids, text="Choose"))
            run = connector.last("room_run")
            reply = dict(run, state="idle", text="Done", appearance={"color": "rose"})
            await hub.rooms.event(Socket(), reply)
            await hub.rooms.event(connector, dict(reply, run_id="wrong"))
            await hub.rooms.event(connector, dict(reply, state="working"))
            assert "color" not in ui.room["agents"][0]
            await hub.rooms.event(
                connector,
                dict(
                    reply, appearance={"icon": "code", "permission": "workspace-write"}
                ),
            )
            agent = other.room["agents"][0]
            assert "icon" not in agent and agent["permission"] == "read-only"
            assert other.room["messages"][-1]["text"] == "Done"
            await hub.rooms.event(connector, reply)
            assert "color" not in ui.room["agents"][0]
            await hub.ui_message(ui, request("room_send", **ids, text="Again"))
            run = connector.last("room_run")
            await hub.rooms.event(
                connector,
                dict(run, state="idle", text=" ", appearance={"color": "rose"}),
            )
            assert "color" not in ui.room["agents"][0]
            assert other.room["agents"][0]["state"] == "error"

    asyncio.run(check())

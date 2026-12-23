"""Owner-only request decisions and unread counts for joined sessions."""

import asyncio
import json
import os
import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest
from starlette.testclient import WebSocketTestSession as WS
from starlette.websockets import WebSocketDisconnect
from test_room_members import (
    AGENT,
    MEMBER,
    SUGGESTION,
    TOKEN,
    call,
    change,
    frame,
    invite,
    member,
    owner,
    register,
    server,
    snapshot,
    state,
)
from test_rooms import peers

APPROVE = "room_agent_request_approve"
REJECT = "room_agent_request_reject"
COMMON = {
    "id",
    "decision",
    "at",
    "member_id",
    "member_name",
    "suggested_name",
    "suggested_provider",
}


def suggest(ws: WS, name: str = "Extra") -> str:
    msg = frame("room_request_agent", **dict(SUGGESTION, name=name))
    return call(ws, msg)["agent_request_id"]


def decisions(ui: WS, room: str) -> list[dict]:
    return snapshot(ui, room)["agent_decisions"]


def unread(ui: WS, room: str) -> dict[str, tuple]:
    return {
        p["member_id"]: (p["unread"], p["oldest_unread_id"])
        for p in snapshot(ui, room)["member_progress"]
    }


def test_decisions_name_the_created_agent_and_survive_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as connector,
    ):
        register(connector, agent_options=True)
        room = change(ui, "room_create", title="Decisions")["room_id"]
        assert decisions(ui, room) == []
        creds = invite(ui, room)
        ids = dict(room_id=room)
        with member(client, creds) as ws:
            first, second = suggest(ws), suggest(ws, "Other")
            # A refused approval creates no agent and records nothing.
            for bad in (
                dict(AGENT, name="Reader"),
                dict(AGENT, project="other"),
                dict(AGENT, machine="offline"),
            ):
                change(
                    ui, APPROVE, **ids, agent_request_id=first, agent=bad, error="any"
                )
            for action in (APPROVE, REJECT):
                call(
                    ws, frame(action, **ids, agent_request_id=first), error="forbidden"
                )
            saved = snapshot(ui, room)
            assert saved["agent_decisions"] == [] and len(saved["agent_requests"]) == 2

            choice = dict(AGENT, role="private-role")
            approval = frame(APPROVE, **ids, agent_request_id=first, agent=choice)
            aid = call(ui, approval, ui=True)["agent_id"]
            rejection = frame(REJECT, **ids, agent_request_id=second)
            call(ui, rejection, ui=True)
            # Retries return the receipt without another entry.
            call(ui, approval, ui=True)
            call(ui, rejection, ui=True)
            saved = snapshot(ui, room)
            requester = dict(member_id=creds["member_id"], member_name="Reader")
            approved, rejected = saved["agent_decisions"]
            assert approved == dict(
                id=first,
                decision="approved",
                at=approved["at"],
                **requester,
                suggested_name="Extra",
                suggested_provider="claude",
                agent=dict(id=aid, name="Blue", provider="codex"),
            )
            assert rejected == dict(
                id=second,
                decision="rejected",
                at=rejected["at"],
                **requester,
                suggested_name="Other",
                suggested_provider="claude",
            )
            assert not saved["agent_requests"]
            # Reusing a requested name later is a separate request.
            third = suggest(ws)
            assert third != first
            change(ui, "room_agent_remove", **ids, agent_id=aid)
            again = change(ui, APPROVE, **ids, agent_request_id=third, agent=AGENT)[
                "agent_id"
            ]
            assert again != aid
        history = decisions(ui, room)
        assert [d.get("agent", {}).get("id") for d in history] == [aid, None, again]
        assert SUGGESTION["reason"] not in str(history)
        assert "private-role" not in str(history) and "demo" not in str(history)

    with server(monkeypatch) as client, owner(client) as ui:
        assert decisions(ui, room) == history
        call(ui, rejection, ui=True)
        change(ui, "room_close", **ids, expected_revision=0)
        assert decisions(ui, room) == history
        change(ui, "room_delete", **ids)
        assert not state(ui)["rooms"]
    with sqlite3.connect(os.environ["TETHER_DB"]) as db:
        bodies = db.execute("SELECT body FROM room_records").fetchall()
    assert "agent_decisions" not in str(bodies) and "suggested_name" not in str(bodies)


@pytest.mark.parametrize("departed", [False, True])
def test_lost_access_withdraws_only_that_members_requests(
    monkeypatch: pytest.MonkeyPatch, departed: bool
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Withdrawn")["room_id"]
        first, second = invite(ui, room), invite(ui, room, "Writer")
        with member(client, first) as a, member(client, second) as b:
            asked = [suggest(a), suggest(a, "Other")]
            kept = suggest(b, "Kept")
            if departed:
                call(a, frame("room_leave"))
            else:
                change(
                    ui,
                    "room_member_revoke",
                    room_id=room,
                    member_id=first["member_id"],
                )
            with pytest.raises(WebSocketDisconnect):
                a.receive_json()
            saved = snapshot(ui, room)
            assert [r["id"] for r in saved["agent_requests"]] == [kept]
            history = saved["agent_decisions"]
            assert [d["id"] for d in history] == asked
            for item in history:
                assert item.keys() == COMMON | {"withdrawn_by"}
                assert item["decision"] == "withdrawn"
                assert item["withdrawn_by"] == (
                    "departure" if departed else "revocation"
                )
                assert item["member_name"] == "Reader"
                assert item["member_id"] == first["member_id"]
            assert [p["member_id"] for p in saved["member_progress"]] == [
                second["member_id"]
            ]
            change(
                ui,
                REJECT,
                room_id=room,
                agent_request_id=asked[0],
                error="stale_request",
            )
            # A new member with the old name has a separate identity.
            replacement = invite(ui, room)
            assert replacement["member_id"] != first["member_id"]
            assert decisions(ui, room) == history


def test_two_owners_choosing_at_once_record_one_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        owner(client) as other,
        client.websocket_connect("/ws/terminal") as connector,
    ):
        register(connector)
        room = change(ui, "room_create", title="Race")["room_id"]
        with member(client, invite(ui, room)) as ws:
            for i in range(4):
                ids = dict(room_id=room, agent_request_id=suggest(ws, f"Extra-{i}"))
                agent = dict(AGENT, name=f"Blue-{i}")
                choices = (
                    (ui, frame(APPROVE, **ids, agent=agent)),
                    (other, frame(REJECT, **ids)),
                )
                for socket, msg in choices:
                    socket.send_json(msg)
                results = []
                for socket, _ in choices:
                    reply = socket.receive_json()
                    while reply["type"] in ("rooms_state", "term_machines"):
                        reply = socket.receive_json()
                    results.append(reply)
                assert sorted(r["type"] for r in results) == ["room_ack", "room_error"]
                approved = results[0]["type"] == "room_ack"
                refused = results[approved]["payload"]
                assert refused["code"] == "stale_request"
                saved = snapshot(ui, room)
                assert len(saved["agent_decisions"]) == i + 1
                last = saved["agent_decisions"][-1]
                assert last["decision"] == ("approved" if approved else "rejected")
                created = [a["id"] for a in saved["agents"] if a["name"] == f"Blue-{i}"]
                assert created == ([last["agent"]["id"]] if approved else [])
                assert not saved["agent_requests"]


def test_history_keeps_the_last_fifty_decisions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Bounded")["room_id"]
        creds = invite(ui, room)
        asked = []
        with member(client, creds) as ws:
            for i in range(48):
                asked.append(suggest(ws, f"Check-{i}"))
                change(ui, REJECT, room_id=room, agent_request_id=asked[-1])
            asked.extend(suggest(ws, f"Last-{i}") for i in range(5))
            call(ws, frame("room_leave"))
        history = decisions(ui, room)
        assert [d["id"] for d in history] == asked[-50:]
        assert [d["decision"] for d in history[-6:]] == ["rejected"] + ["withdrawn"] * 5


def test_failed_save_keeps_the_request_and_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Atomic")["room_id"]
        creds = invite(ui, room)
        with member(client, creds) as ws:
            ids = dict(room_id=room, agent_request_id=suggest(ws))
        saved = snapshot(ui, room)

    async def check() -> None:
        async with peers(Path(os.environ["TETHER_DB"])) as (hub, ui, other, _):
            hub.auth_token = TOKEN
            await hub.db.conn.execute(
                "CREATE TEMP TRIGGER refuse BEFORE INSERT ON room_records "
                "WHEN NEW.kind='receipt' BEGIN SELECT RAISE(ABORT, 'test'); END"
            )
            for action in (
                frame(APPROVE, **ids, agent=AGENT),
                frame(REJECT, **ids),
                frame("room_member_revoke", room_id=room, member_id=creds["member_id"]),
            ):
                with pytest.raises(sqlite3.IntegrityError, match="test"):
                    await hub.ui_message(ui, action)
                assert not other.frames
                await hub.ui_message(ui, frame("rooms_list"))
                assert ui.last("rooms_state")["rooms"] == [saved]
            await hub.db.conn.execute("DROP TRIGGER refuse")
            await hub.ui_message(ui, frame(REJECT, **ids))
            assert [d["decision"] for d in other.room["agent_decisions"]] == [
                "rejected"
            ]

    asyncio.run(check())


def test_unread_follows_each_history_boundary_and_saved_cursor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Unread")["room_id"]
        ids = [
            change(ui, "room_note", room_id=room, text=str(i))["message_id"]
            for i in range(15)
        ]
        selected = invite(ui, room, start_from=ids[13])
        recent = invite(ui, room, "Reporter", start_from="recent")
        latest = invite(ui, room, "Observer")
        assert snapshot(ui, room)["member_progress"] == []
        a_id, b_id, c_id = (c["member_id"] for c in (selected, recent, latest))
        with (
            member(client, selected) as a,
            member(client, recent) as b,
            member(client, latest) as c,
        ):
            assert unread(ui, room) == {
                a_id: (2, ids[13]),
                b_id: (12, ids[3]),
                c_id: (0, None),
            }
            assert snapshot(ui, room)["member_progress"][0] == dict(
                member_id=a_id, unread=2, oldest_unread_id=ids[13]
            )
            # A member's own post is new only to the others.
            own = call(a, frame("room_post", text="Mine"))["message_id"]
            assert unread(ui, room) == {
                a_id: (2, ids[13]),
                b_id: (13, ids[3]),
                c_id: (1, own),
            }
            call(a, frame("room_read", limit=1))
            assert unread(ui, room)[a_id] == (1, ids[14])
            # Rereading older messages never moves the saved cursor back.
            call(a, frame("room_read", after=None, limit=1))
            assert unread(ui, room)[a_id] == (1, ids[14])
            call(a, frame("room_read", limit=1))
            assert unread(ui, room)[a_id] == (0, None)
            page = call(b, frame("room_read", limit=5))
            assert page["has_more"]
            assert unread(ui, room)[b_id] == (8, ids[8])
            call(c, frame("room_read"))
            assert unread(ui, room)[c_id] == (0, None)
            note = change(ui, "room_note", room_id=room, text="Next")["message_id"]
            expected = {a_id: (1, note), b_id: (9, ids[8]), c_id: (1, note)}
            assert unread(ui, room) == expected

    # Disconnected members and restarts give the same count.
    with server(monkeypatch) as client, owner(client) as ui:
        assert unread(ui, room) == expected
        change(ui, "room_close", room_id=room, expected_revision=0)
        assert unread(ui, room) == expected


def test_unread_counts_only_retained_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Retention")["room_id"]
        change(ui, "room_note", room_id=room, text="Hidden")
        creds = invite(ui, room)
        mid = creds["member_id"]
        with member(client, creds) as ws:
            change(ui, "room_note", room_id=room, text="Read")
            call(ws, frame("room_read"))
            for i in range(99):
                change(ui, "room_note", room_id=room, text=str(i))
            messages = snapshot(ui, room)["messages"]
            assert messages[0]["text"] == "Read"
            assert unread(ui, room) == {mid: (99, messages[1]["id"])}
            # The next message expires both the boundary and the saved cursor.
            change(ui, "room_note", room_id=room, text="99")
            messages = snapshot(ui, room)["messages"]
            assert unread(ui, room) == {mid: (100, messages[0]["id"])}
            page = call(ws, frame("room_read", limit=1))
            assert page["cursor"] == messages[0]["id"]
            assert unread(ui, room) == {mid: (99, messages[1]["id"])}
            call(ws, frame("room_post", text="Own"))
            messages = snapshot(ui, room)["messages"]
            assert unread(ui, room) == {mid: (99, messages[0]["id"])}


def test_members_and_prompts_never_see_owner_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as connector,
    ):
        register(connector)
        ack = change(ui, "room_create", title="Private", agent=AGENT)
        room = ack["room_id"]
        first, second = invite(ui, room), invite(ui, room, "Writer")
        with member(client, first) as a:
            rejected = suggest(a, "Hidden-name")
            change(ui, REJECT, room_id=room, agent_request_id=rejected)
            suggest(a, "Hidden-two")
            call(a, frame("room_leave"))
        change(ui, "room_note", room_id=room, text="Visible")
        with client.websocket_connect(MEMBER) as b:
            join = call(b, frame("room_join", **second))
            assert join["member"].keys() == {"id", "name", "kind", "read_id", "lead"}
            replies = [join]
            replies += [
                call(b, frame(action))
                for action in ("room_agents", "room_read", "room_leave")
            ]
        change(ui, "room_send", room_id=room, agent_id=ack["agent_id"], text="Explicit")
        run = connector.receive_json()
        assert run["type"] == "room_run"
        private = ("Hidden-", "decision", "progress", "unread", first["member_id"])
        for text in (str(replies), str(run)):
            assert not any(word in text for word in private)
        shown = json.dumps(state(ui))
        assert "Hidden-name" in shown and "history_after" not in shown
        assert first["secret"] not in shown and second["secret"] not in shown


def test_empty_reads_and_refused_decisions_do_not_broadcast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui, owner(client) as other:
        room = change(ui, "room_create", title="Quiet")["room_id"]
        with member(client, invite(ui, room)) as ws:
            state(other)
            call(ws, frame("room_read"))
            change(
                ui,
                REJECT,
                room_id=room,
                agent_request_id=str(uuid4()),
                error="stale_request",
            )
            other.send_json(frame("room_note", room_id=room, text=""))
            assert other.receive_json()["type"] == "room_error"


def test_room_saved_before_decisions_keeps_its_pending_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Old")["room_id"]
        with member(client, invite(ui, room)) as ws:
            asked = suggest(ws)
    with sqlite3.connect(os.environ["TETHER_DB"]) as db:
        query = "SELECT body FROM room_records WHERE kind='room'"
        body = json.loads(db.execute(query).fetchone()[0])
        assert "member_progress" not in body
        del body["agent_decisions"]
        db.execute(
            "UPDATE room_records SET body=? WHERE kind='room'", (json.dumps(body),)
        )
    with server(monkeypatch) as client, owner(client) as ui:
        saved = snapshot(ui, room)
        assert saved["agent_decisions"] == []
        assert [r["id"] for r in saved["agent_requests"]] == [asked]
        change(ui, REJECT, room_id=room, agent_request_id=asked)
        assert [d["id"] for d in decisions(ui, room)] == [asked]

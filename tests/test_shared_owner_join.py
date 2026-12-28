"""Two Serve logins can share only a verified running attachment by opt-in."""

import hashlib
import json
import secrets
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession as WS
from starlette.websockets import WebSocketDisconnect
from test_browser_login import CONFIG, SAME, exchange, ticket
from test_room_attach import CLAUDE, CODEX, PICK, TABS, invitation, listing, register
from test_room_members import (
    MEMBER,
    TOKEN,
    call,
    change,
    frame,
    invite,
    snapshot,
    state,
)
from test_room_tabs import DESIGN, OTHER
from test_room_tabs import MEMBER as SHORTCUT
from test_tailscale import (
    BROWSER,
    DIRECT,
    LOGIN,
    PEER,
    PREFIX,
    SERVE,
    load_site,
    refuse,
)
from test_tailscale import OTHER as SECOND
from test_tailscale import listener as listener

from server import session_chat
from server.hub import Hub

SHARED = dict(CONFIG, shared_owner_join=True)
SECOND_SERVE = {**SERVE, "tailscale-user-login": SECOND}
CLAIM = dict(
    name=DESIGN["name"],
    kind="claude",
    tab_id=DESIGN["id"],
    conversation_id=CLAUDE["id"],
)


def refused(client: TestClient, headers: dict, **data: object) -> None:
    with client.websocket_connect(PREFIX + MEMBER, headers=headers) as ws:
        call(ws, frame("room_join", **data), error="unauthorized")
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


@pytest.mark.parametrize("custom", [False, True])
def test_join_binds_only_the_joining_login_across_restart_and_revocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, custom: bool
) -> None:
    with monkeypatch.context() as patch:
        site = load_site(tmp_path, patch, SHARED)
    with TestClient(site.app, client=PEER) as client:
        if custom:
            cookie = exchange(client, ticket(client, SECOND))
            path, headers = "/ws/ui", {**SAME, "cookie": cookie}
            joining, inviting = SERVE, SECOND_SERVE
        else:
            path, headers = PREFIX + "/ws/ui", BROWSER
            joining, inviting = SECOND_SERVE, SERVE
        with (
            client.websocket_connect(path, headers=headers) as ui,
            client.websocket_connect("/ws/terminal", headers=DIRECT) as term,
        ):
            assert ui.receive_json()["type"] == "welcome"
            register(term, "")
            listing(ui, term, CLAUDE)
            ack = change(ui, "room_create", title="Work", attach=PICK)
            invitation(term, ack, CLAUDE)
            room, mid = ack["room_id"], ack["member_id"]
            ids = dict(room_id=room, member_id=mid)
            creds = dict(**ids, secret=secrets.token_hex(32))
            for claim in (
                None,
                dict(CLAIM, tab_id=None),
                dict(CLAIM, tab_id=OTHER["id"]),
                dict(CLAIM, conversation_id=CODEX["id"]),
                dict(CLAIM, kind="codex"),
                dict(CLAIM, name="Different"),
                dict(CLAIM, login=LOGIN),
            ):
                refused(client, joining, **creds, claim=claim)
            refused(client, joining, **creds)
            [pending] = snapshot(ui, room)["members"]
            assert pending["state"] == "invited" and "join_code" not in pending
            with client.websocket_connect(PREFIX + MEMBER, headers=joining) as ws:
                joined = call(ws, frame("room_join", **creds, claim=CLAIM))
                assert joined["member"]["id"] == mid
                call(ws, frame("room_post", text="I joined"))
                public = state(ui)
                [member] = public["rooms"][0]["members"]
                assert member["state"] == "joined" and "join_code" not in member
                visible = json.dumps([joined, public])
                assert "invited_by" not in visible and "joined_by" not in visible
                for private in (LOGIN, SECOND, creds["secret"]):
                    assert private not in visible
                    assert hashlib.sha256(private.encode()).hexdigest() not in visible
                assert not site.hub.rooms.chat_proposals
                assert not site.hub.rooms.runs and not site.hub.term.streams
            refused(client, inviting, **creds, claim=CLAIM)
            refused(client, joining, **ids, secret=secrets.token_hex(32), claim=CLAIM)

    # No cached room. Turning off the option cannot transfer an existing key.
    restarted = load_site(tmp_path, monkeypatch, CONFIG if custom else SHARED)
    with TestClient(restarted.app, client=PEER) as client:
        refused(client, inviting, **creds)
        assert not restarted.hub.rooms.loaded
        with (
            client.websocket_connect(PREFIX + MEMBER, headers=joining) as ws,
            client.websocket_connect(PREFIX + "/ws/ui", headers=BROWSER) as ui,
        ):
            call(ws, frame("room_join", **creds))
            assert call(ws, frame("room_read"))["messages"][0]["text"] == "I joined"
            assert ui.receive_json()["type"] == "welcome"
            change(ui, "room_member_revoke", **ids)
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()
            refused(client, joining, **creds)
            refused(client, inviting, **creds, claim=CLAIM)


@pytest.mark.parametrize(
    ("settings", "token"),
    [(CONFIG, ""), (dict(CONFIG, shared_owner_join=False), ""), (SHARED, TOKEN)],
)
def test_shared_join_requires_explicit_opt_in_and_serve_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: dict, token: str
) -> None:
    site = load_site(tmp_path, monkeypatch, settings, token)
    with (
        TestClient(site.app, client=PEER) as client,
        client.websocket_connect(PREFIX + "/ws/ui", headers=BROWSER) as ui,
        client.websocket_connect("/ws/terminal", headers=DIRECT) as term,
    ):
        if token:
            ui.send_json(dict(type="hello", payload=dict(token=token)))
        assert ui.receive_json()["type"] == "welcome"
        register(term, token)
        listing(ui, term, CLAUDE)
        ack = change(ui, "room_create", title="Work", attach=PICK)
        invitation(term, ack, CLAUDE)
        room = ack["room_id"]
        creds = dict(
            room_id=room, member_id=ack["member_id"], secret=secrets.token_hex(32)
        )
        refused(client, SECOND_SERVE, **creds, claim=CLAIM)
        [pending] = snapshot(ui, room)["members"]
        assert pending["state"] == "invited" and "join_code" not in pending
        with client.websocket_connect(PREFIX + MEMBER, headers=SERVE) as ws:
            call(
                ws,
                frame("room_join", **creds, claim=CLAIM),
                error="join_pending" if token else None,
            )


@pytest.fixture
def shared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, WS, WS, Hub]]:
    site = load_site(tmp_path, monkeypatch, SHARED)
    with (
        TestClient(site.app, client=PEER) as client,
        client.websocket_connect(PREFIX + "/ws/ui", headers=BROWSER) as ui,
        client.websocket_connect("/ws/terminal", headers=DIRECT) as term,
    ):
        assert ui.receive_json()["type"] == "welcome"
        register(term, "")
        listing(ui, term, CLAUDE, CODEX)
        yield client, ui, term, site.hub


def test_manual_and_tabless_invitations_still_require_the_inviting_login(
    shared: tuple[TestClient, WS, WS, Hub],
) -> None:
    client, ui, term, hub = shared
    saved = change(ui, "room_create", title="Manual", agent=SHORTCUT)
    room = saved["room_id"]
    manual = {k: CLAIM[k] for k in ("name", "kind", "tab_id")}
    ack = change(
        ui, "room_session_invite", room_id=room, agent_id=saved["agent_id"], **manual
    )
    creds = dict(room_id=room, member_id=ack["member_id"], secret=secrets.token_hex(32))
    refused(client, SECOND_SERVE, **creds, claim=manual)
    with client.websocket_connect(PREFIX + MEMBER, headers=SERVE) as ws:
        call(ws, frame("room_join", **creds, claim=manual))
    refused(client, SECOND_SERVE, **creds)
    ack = change(
        ui, "room_session_invite", room_id=room, attach=dict(PICK, key=CODEX["key"])
    )
    invitation(term, ack, CODEX)
    tabless = dict(name="codex", kind="codex", conversation_id=CODEX["id"], tab_id=None)
    creds = dict(room_id=room, member_id=ack["member_id"], secret=secrets.token_hex(32))
    refused(client, SECOND_SERVE, **creds, claim=tabless)
    refused(client, SECOND_SERVE, **creds, claim=dict(tabless, tab_id=DESIGN["id"]))
    assert not hub.rooms.chat_proposals
    with client.websocket_connect(PREFIX + MEMBER, headers=SERVE) as ws:
        call(ws, frame("room_join", **creds, claim=tabless), error="join_pending")
    assert snapshot(ui, room)["members"][-1]["join_code"]
    # A file invitation still needs only its own key, never a session claim.
    file = invite(ui, room)
    refused(client, SECOND_SERVE, **file, claim=CLAIM)
    with client.websocket_connect(PREFIX + MEMBER, headers=SECOND_SERVE) as ws:
        call(ws, frame("room_join", **file))


def test_cross_login_rechecks_the_live_target_and_invitation(
    shared: tuple[TestClient, WS, WS, Hub], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, ui, term, hub = shared
    room = change(ui, "room_create", title="Existing")["room_id"]
    ack = change(ui, "room_session_invite", room_id=room, attach=PICK)
    invitation(term, ack, CLAUDE)
    ids = dict(room_id=room, member_id=ack["member_id"])
    creds = dict(**ids, secret=secrets.token_hex(32), claim=CLAIM)
    refuse(
        client, PREFIX + MEMBER, {**SERVE, "tailscale-user-login": "third@example.test"}
    )
    refuse(client, MEMBER, DIRECT)
    for row in (dict(CLAUDE, key="9" * 32), dict(CLAUDE, id="8" * 32)):
        listing(ui, term, row)
        refused(client, SECOND_SERVE, **creds)
    # Both tabs are still live, but the advertised conversation moved.
    moved = dict(CLAUDE, tab=OTHER)
    tabs = dict(TABS, tab_providers={OTHER["id"]: "claude"})
    assert listing(ui, term, moved, session=tabs)["conversations"] == [moved]
    refused(client, SECOND_SERVE, **creds)
    listing(ui, term, CLAUDE)
    [pending] = snapshot(ui, room)["members"]
    with monkeypatch.context() as patch:
        patch.setattr(session_chat, "time", lambda: pending["join_until"])
        refused(client, SECOND_SERVE, **creds)
    used = invite(ui, room)
    refused(client, SECOND_SERVE, **dict(creds, secret=used["secret"]))
    assert not hub.rooms.chat_proposals
    with client.websocket_connect(PREFIX + MEMBER, headers=SERVE) as ws:
        call(
            ws,
            frame("room_join", **dict(creds, claim=dict(CLAIM, tab_id=None))),
            error="join_pending",
        )
    code = snapshot(ui, room)["members"][0]["join_code"]
    refused(client, SECOND_SERVE, **creds)
    assert snapshot(ui, room)["members"][0]["join_code"] == code
    change(ui, "room_member_revoke", **ids)
    refused(client, SECOND_SERVE, **creds)
    assert not hub.rooms.chat_proposals


def test_reconfigured_pair_cannot_inherit_an_old_inviters_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        site = load_site(tmp_path, patch, SHARED)
    with (
        TestClient(site.app, client=PEER) as client,
        client.websocket_connect(PREFIX + "/ws/ui", headers=BROWSER) as ui,
        client.websocket_connect("/ws/terminal", headers=DIRECT) as term,
    ):
        assert ui.receive_json()["type"] == "welcome"
        register(term, "")
        listing(ui, term, CLAUDE)
        ack = change(ui, "room_create", title="Old invitation", attach=PICK)
        invitation(term, ack, CLAUDE)
        room = ack["room_id"]
        pending = snapshot(ui, room)["members"]
    settings = dict(SHARED, allowed_logins=[SECOND, "new@example.test"])
    restarted = load_site(tmp_path, monkeypatch, settings)
    with (
        TestClient(restarted.app, client=PEER) as client,
        client.websocket_connect(
            PREFIX + "/ws/ui", headers={**BROWSER, "tailscale-user-login": SECOND}
        ) as ui,
        client.websocket_connect("/ws/terminal", headers=DIRECT) as term,
    ):
        assert ui.receive_json()["type"] == "welcome"
        register(term, "")
        listing(ui, term, CLAUDE)
        assert snapshot(ui, room)["members"] == pending
        refused(
            client,
            SECOND_SERVE,
            room_id=room,
            member_id=ack["member_id"],
            secret=secrets.token_hex(32),
            claim=CLAIM,
        )
        assert snapshot(ui, room)["members"] == pending


def test_failed_key_save_leaves_the_invitation_unbound(
    shared: tuple[TestClient, WS, WS, Hub],
) -> None:
    client, ui, term, hub = shared
    ack = change(ui, "room_create", title="Atomic", attach=PICK)
    invitation(term, ack, CLAUDE)
    creds = dict(
        room_id=ack["room_id"], member_id=ack["member_id"], secret=secrets.token_hex(32)
    )
    db = hub.db.conn
    query = "SELECT * FROM room_records ORDER BY rowid"
    before = client.portal.call(db.execute_fetchall, query)
    client.portal.call(
        db.execute,
        "CREATE TEMP TRIGGER refuse BEFORE INSERT ON room_records "
        "WHEN NEW.kind='member_key' BEGIN SELECT RAISE(ABORT, 'refused'); END",
    )
    with (
        pytest.raises(sqlite3.IntegrityError, match="refused"),
        client.websocket_connect(PREFIX + MEMBER, headers=SECOND_SERVE) as ws,
    ):
        call(ws, frame("room_join", **creds, claim=CLAIM))
    assert client.portal.call(db.execute_fetchall, query) == before
    [pending] = hub.rooms.rooms[0]["members"]
    assert pending["state"] == "invited" and "joined_by" not in pending
    assert not hub.rooms.member_sockets and not hub.rooms.chat_proposals
    client.portal.call(db.execute, "DROP TRIGGER refuse")
    with client.websocket_connect(PREFIX + MEMBER, headers=SERVE) as ws:
        call(ws, frame("room_join", **creds, claim=CLAIM))
    refused(client, SECOND_SERVE, **creds)

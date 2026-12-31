"""Account limits: what a connector reads, what the relay copies and who it is.

Fake CLIs stand in for Codex and Claude Code. No provider or credential is used.
"""

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cli import quota
from cli.room_runner import Provider
from cli.ssh import Bridge
from cli.tether_term import Connector, Zellij
from server import protocol as P
from server.main import app
from server.quota import entries

FUTURE = int(time.time()) + 7200
SECRET = "person@example.com"

FAKE_CLAUDE = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
root = os.environ.get("CLAUDE_CONFIG_DIR")
spec = Path(root, "usage.json") if root else Path(__file__).with_name("default.json")
usage = json.loads(spec.read_text())
with Path(__file__).with_name("calls").open("a") as log:
    log.write((root or "default") + "\\n")
for line in sys.stdin:
    message = json.loads(line)
    assert message["type"] == "control_request"  # Never a prompt.
    body = {{"account": {{"email": "{SECRET}"}}}}
    if message["request"]["subtype"] == "get_usage":
        assert message["request"]["skip_behaviors"] is True
        body = usage
    print(json.dumps({{"type": "system", "subtype": "noise"}}))
    print(json.dumps({{"type": "control_response", "response": {{
        "subtype": "success", "request_id": message["request_id"],
        "response": body}}}}), flush=True)
"""

FAKE_CODEX = f"""#!{sys.executable}
import json, sys
from pathlib import Path
here = Path(__file__)
reply = json.loads(here.with_name("codex.json").read_text())
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    assert message["method"] in ("initialize", "account/rateLimits/read")
    out = {{"id": message["id"], "result": {{}}}}
    if message["method"] != "initialize":
        with here.with_name("codex-params").open("a") as log:
            log.write(json.dumps(message["params"]) + "\\n")
        out = {{"id": message["id"], **reply}}
    print(json.dumps(out), flush=True)
"""


def _claude_usage(used: float) -> dict:
    return {
        "rate_limits_available": True,
        "subscription_type": "max",
        "rate_limits": {
            "limits": [
                {
                    "group": "session",
                    "percent": used,
                    "percent_precise": None,
                    "resets_at": "2099-01-01T10:00:00+00:00",
                }
            ]
        },
    }


CODEX = {
    "result": {
        "accountId": SECRET,
        "ordinaryUsageAllowed": True,
        "rateLimits": {},
        "rateLimitsByLimitId": {
            "codex": {
                "planType": "pro",
                "primary": {
                    "usedPercent": 40,
                    "windowDurationMins": 300,
                    "resetsAt": FUTURE,
                },
                "secondary": {
                    "usedPercent": 100,
                    "windowDurationMins": 10080,
                    "resetsAt": FUTURE,
                },
            }
        },
        "rateLimitResetCredits": {
            "availableCount": 2,
            "credits": [{"id": SECRET, "status": "available", "expiresAt": FUTURE}],
        },
    }
}


@pytest.fixture
def clis(tmp_path, monkeypatch):
    """Fake binaries, a default login and two named Claude profiles."""
    for name, source in (("claude", FAKE_CLAUDE), ("codex", FAKE_CODEX)):
        path = tmp_path / name
        path.write_text(source)
        path.chmod(0o755)
    (tmp_path / "default.json").write_text(json.dumps(_claude_usage(10)))
    (tmp_path / "codex.json").write_text(json.dumps(CODEX))
    profiles = {}
    for alias, used in (("work", 20), ("home", 30)):
        root = tmp_path / alias
        root.mkdir()
        (root / "usage.json").write_text(json.dumps(_claude_usage(used)))
        profiles[alias] = root.resolve()
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("TETHER_PROVIDERS", raising=False)
    monkeypatch.delenv("TETHER_QUOTA", raising=False)
    probed = []

    def provider(name, **_):
        probed.append(name)
        return Provider("available", str(tmp_path / name), native=True)

    monkeypatch.setattr(quota, "_provider", provider)
    return tmp_path, profiles, probed


def _by_account(rows: list[dict]) -> dict:
    return {(r["provider"], r["profile"]): r for r in rows}


def test_each_account_reports_its_own_numbers_and_nothing_private(clis):
    _, profiles, _ = clis
    reader = quota.QuotaReader(profiles, lambda: ["work", "home"])
    rows = asyncio.run(reader.read())
    got = _by_account(rows)
    assert {k: v["windows"][0]["used"] for k, v in got.items()} == {
        ("codex", ""): 40,
        ("claude", ""): 10,
        ("claude", "work"): 20,
        ("claude", "home"): 30,
    }
    codex = got["codex", ""]
    assert [w["group"] for w in codex["windows"]] == ["session", "weekly"]
    assert codex["resets"] == {"available": 2, "expires_at": [FUTURE]}
    assert got["claude", ""]["resets"] is None  # Unknown, never zero.
    assert SECRET not in json.dumps(rows) and "max" not in json.dumps(rows)


def test_only_advertised_profiles_are_read(clis):
    tmp, profiles, _ = clis
    rows = asyncio.run(quota.QuotaReader(profiles, lambda: ["work"]).read())
    assert ("claude", "home") not in _by_account(rows)
    assert str(profiles["home"]) not in (tmp / "calls").read_text()


def test_missing_profile_never_borrows_another_account(clis):
    reader = quota.QuotaReader({}, lambda: ["work"])
    row = _by_account(asyncio.run(reader.read()))["claude", "work"]
    assert row == {
        "provider": "claude",
        "profile": "work",
        "status": "profile_unavailable",
    }


def test_disabled_provider_is_not_probed(clis, monkeypatch):
    _, _, probed = clis
    monkeypatch.setenv("TETHER_PROVIDERS", "claude")
    got = _by_account(asyncio.run(quota.QuotaReader().read()))
    assert got["codex", ""]["status"] == "disabled"
    assert probed == ["claude"]


def test_owner_can_turn_reading_off(clis, monkeypatch):
    monkeypatch.setenv("TETHER_QUOTA", "off")
    reader = quota.QuotaReader()
    assert not reader.enabled
    assert asyncio.run(reader.read()) == []
    assert not clis[2]


def test_readings_are_shared_and_rollover_reads_again(clis, monkeypatch):
    tmp, _, _ = clis
    clock = [1000.0]
    monkeypatch.setattr(quota.time, "monotonic", lambda: clock[0])
    reader = quota.QuotaReader()

    def calls() -> int:
        return len((tmp / "calls").read_text().split())

    async def run() -> None:
        await asyncio.gather(reader.read(), reader.read())
        assert calls() == 1
        clock[0] += quota.REFRESH_AFTER + 1
        await reader.read()
        assert calls() == 1
        await reader.read(refresh=True)
        assert calls() == 2
        entry = reader._entries["claude", ""]
        entry["read_at"] -= 100
        entry["windows"][0]["resets_at"] = int(time.time()) - 1
        clock[0] += quota.REFRESH_AFTER + 1
        await reader.read()
        assert calls() == 3

    asyncio.run(run())
    params = (tmp / "codex-params").read_text().split("\n")
    assert json.loads(params[0]) == {"excludeResetCreditDetails": True}
    assert json.loads(params[1]) is None


def test_passing_failure_is_stale_but_a_lost_login_drops_numbers(clis):
    tmp, _, _ = clis
    reader = quota.QuotaReader()

    async def read(reply: dict) -> dict:
        (tmp / "codex.json").write_text(json.dumps(reply))
        reader._tried.clear()
        return _by_account(await reader.read())["codex", ""]

    async def run() -> None:
        assert (await read(CODEX))["status"] == "ok"
        stale = await read({"error": {"code": -32000, "message": "timed out"}})
        assert stale["status"] == "stale" and stale["windows"]
        message = "codex account authentication required to read rate limits"
        gone = await read({"error": {"code": -32600, "message": message}})
        assert gone == {"provider": "codex", "profile": "", "status": "signed_out"}
        old = await read({"error": {"code": -32601, "message": "no method"}})
        assert old["status"] == "unsupported"

    asyncio.run(run())


def test_provider_refusal_and_odd_values_never_become_capacity():
    refused = quota.codex_reading({**CODEX["result"], "ordinaryUsageAllowed": False})
    assert refused["blocked"] is True
    reading = quota.claude_reading(
        {
            "rate_limits_available": True,
            "rate_limits": {
                "five_hour": {
                    "utilization": 12,
                    "utilization_precise": None,
                    # Milliseconds are not guessed at.
                    "resets_at": FUTURE * 1000,
                },
                "seven_day": {"utilization": None},
            },
        }
    )
    assert reading["windows"] == [
        {
            "group": "session",
            "name": "",
            "minutes": 300,
            "used": 12.0,
            "resets_at": None,
        }
    ]
    with pytest.raises(quota.Unreadable) as none:
        quota.claude_reading({"rate_limits_available": False})
    assert none.value.status == "no_limits"


def test_relay_copies_only_known_fields():
    row = {
        "provider": "claude",
        "profile": "work",
        "status": "ok",
        "email": SECRET,
        "windows": [
            {"group": "session", "used": 1, "name": SECRET, "token": SECRET},
            {"group": "session", "used": "1"},
        ],
        "resets": {"available": "2"},
    }
    other = [
        {"provider": "codex", "profile": "work", "status": "ok"},
        {"provider": "claude", "profile": "/etc/x", "status": "ok"},
        {"provider": "claude", "profile": "", "status": SECRET},
    ]
    [copy] = entries([row, *other])
    assert SECRET not in json.dumps(copy)
    assert len(copy["windows"]) == 1 and copy["resets"] is None


def _next(ws, kind):
    for _ in range(20):
        frame = ws.receive_json()
        if frame["type"] == kind:
            return frame["payload"]
    raise AssertionError(kind)


def test_each_machine_keeps_its_own_reading_and_old_ones_are_marked():
    def register(conn, machine, **extra):
        conn.send_json(
            {"type": "term_register", "payload": {"machine": machine, **extra}}
        )
        assert conn.receive_json()["type"] == "term_registered"

    def report(conn, used):
        row = {
            "provider": "codex",
            "profile": "",
            "status": "ok",
            "windows": [{"group": "weekly", "used": used}],
        }
        conn.send_json({"type": P.TERM_QUOTA, "payload": {"entries": [row]}})

    with TestClient(app) as client, client.websocket_connect("/ws/ui") as ui:
        ui.receive_json()
        with (
            client.websocket_connect("/ws/terminal") as desk,
            client.websocket_connect("/ws/terminal") as far,
            client.websocket_connect("/ws/terminal") as old,
        ):
            register(desk, "desk", quota=True)
            register(far, "far", quota=True, transport="ssh")
            register(old, "old")
            ui.send_json({"type": P.TERM_QUOTA_GET, "payload": {"refresh": True}})
            for conn in (desk, far):
                asked = conn.receive_json()
                assert asked["type"] == P.TERM_QUOTA_REQUEST
                assert asked["payload"] == {"refresh": True}
            report(far, 70)
            report(desk, 5)
            report(old, 99)  # Never offered the feature, so ignored.

            def used(machine):
                rows = machine["entries"]
                return rows and rows[0]["windows"][0]["used"]

            for _ in range(20):
                got = {m["name"]: m for m in _next(ui, P.TERM_QUOTA)["machines"]}
                if len(got) == 3 and used(got["desk"]) == 5 and used(got["far"]) == 70:
                    break
            assert used(got["desk"]) == 5 and used(got["far"]) == 70
            assert got["old"]["supported"] is False and got["old"]["entries"] is None
            assert got["far"]["here"] is False


def test_ssh_bridge_offers_only_the_remote_connectors_reading():
    class Args:
        url, machine, host = "ws://127.0.0.1:1/ws/terminal", "far", "host"
        project, remote_bin = [], "tether-term"
        allow_new_terminals = False

    bridge = Bridge(Args())
    hello = {"machine": "far", "projects": []}

    def offered(extra: dict) -> bool:
        frame = P.frame(P.TERM_REGISTER, {**hello, **extra})
        return bridge._registration(frame)["payload"]["quota"]

    assert offered({}) is False  # An older remote connector.
    assert offered({"quota": True}) is True
    assert bridge.quota_task is None


def test_connector_answers_a_request_with_one_read_at_a_time():
    async def run() -> None:
        connector = Connector("ws://x", "desk", Zellij("/bin/false"))
        gate, reads, sent = asyncio.Event(), [], []

        async def read(refresh):
            reads.append(refresh)
            await gate.wait()
            return []

        async def send(kind, payload):
            sent.append((kind, payload))

        connector.quota.read, connector.send = read, send
        frame = {"type": P.TERM_QUOTA_REQUEST, "payload": {"refresh": True}}
        await connector.handle(frame)
        await connector.handle(frame)
        await asyncio.sleep(0)
        gate.set()
        await connector.quota_task
        assert reads == [True]
        assert sent == [(P.TERM_QUOTA, {"entries": []})]

    asyncio.run(run())


def test_connector_without_projects_advertises_no_named_profile(tmp_path):
    connector = Connector(
        "ws://x",
        "desk",
        Zellij("/bin/false"),
        claude_profiles={"work": Path(tmp_path)},
    )
    assert connector.quota.advertised() == []

"""Point the app at throwaway storage and give each test a fresh database."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from server import config

_dir = tempfile.mkdtemp(prefix="tether-test-")
os.environ["TETHER_DB"] = os.path.join(_dir, "test.db")
os.environ["TETHER_UPLOAD_DIR"] = os.path.join(_dir, "attachments")
# Tests are hermetic: ignore any machine config.yaml auth token (auth off here;
# test_auth drives the gating explicitly via hub.auth_token).
os.environ["TETHER_AUTH_TOKEN"] = "change-me"
# The test client sends Host: testserver.
os.environ["TETHER_ALLOWED_HOSTS"] = "testserver"

# Import the shared app without reading the checkout's private Serve settings.
# Config tests still use the real loader on their own temporary directories.
with patch.object(config, "load", return_value=config.load(Path(_dir))):
    from server.main import hub


@pytest.fixture
def legacy(monkeypatch):
    monkeypatch.setattr(hub, "legacy", True)


@pytest.fixture(autouse=True)
def _fresh_db():
    """Remove the db before each test so state never leaks between tests."""
    base = os.environ["TETHER_DB"]
    for path in (base, base + "-wal", base + "-shm"):
        try:
            Path(path).unlink()
        except FileNotFoundError:
            pass
    yield


@pytest.fixture(autouse=True)
def _fresh_hub():
    """Forget sockets left on the shared hub by an earlier test. Each TestClient
    runs its own event loop, so a socket kept from a finished test would make a
    later broadcast wait forever on a loop that no longer runs."""
    for d in (hub.ui, hub.routines, hub.routine_ids, hub.caps):
        d.clear()
    for d in (hub.term.machines, hub.term.by_ws, hub.term.streams):
        d.clear()
    hub.term.creations.clear()
    # Rooms loads once per process. Forget what an earlier database held.
    hub.rooms.loaded = False
    hub.rooms.rooms.clear()
    yield

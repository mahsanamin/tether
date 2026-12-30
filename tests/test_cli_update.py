"""`tether` arguments, `tether update` safety and the installed wheel."""

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from cli import tether
from server import config

ROOT = Path(__file__).resolve().parent.parent
OLD, NEW = "a" * 40, "b" * 40
OLD_URL = f"{tether.REPO}/archive/{OLD}.zip"


def run_cli(*args):
    script = (
        "import sys\nfrom cli.tether import main\n"
        "try: main(sys.argv[1:])\n"
        "finally: print('server.main' in sys.modules)"
    )
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    "args,code",
    [
        (["--help"], 0),
        (["update", "--help"], 0),
        (["--version"], 0),
        (["version"], 0),
        (["update"], 1),  # a checkout is never replaced
        (["serve-please"], 2),
    ],
)
def test_arguments_never_import_the_server(args, code):
    result = run_cli(*args)
    assert result.returncode == code, result.stderr
    assert result.stdout.splitlines()[-1] == "False"


def test_bare_command_starts_the_server(monkeypatch):
    import server.main

    started = []
    monkeypatch.setattr(server.main, "run", lambda: started.append(True))
    tether.main([])
    assert started == [True]


def install(tmp_path, requirement=None, extra="", options=""):
    """A uv tool environment as uv 0.12 lays it out."""
    prefix = tmp_path / "tools" / "tether"
    (prefix / "bin").mkdir(parents=True)
    bins = tmp_path / "bin"
    bins.mkdir()
    (prefix / "bin" / "tether").write_text("")
    (bins / "tether").symlink_to(prefix / "bin" / "tether")
    requirement = requirement or f'{{ name = "tether", url = "{OLD_URL}" }}'
    (prefix / "uv-receipt.toml").write_text(
        f'[tool]\nrequirements = [{requirement}]\npython = "3.12"\n{extra}'
        f'entrypoints = [{{ name = "tether", install-path = "{bins / "tether"}", '
        f'from = "tether" }}]\n[tool.options]\nlink-mode = "copy"\n{options}'
    )
    return prefix, bins


@pytest.mark.parametrize(
    "requirement,extras",
    [
        (f'{{ name = "tether", url = "{OLD_URL}" }}', ""),
        (f'{{ name = "tether", url = "{tether.REPO}/archive/{OLD}.tar.gz" }}', ""),
        (f'{{ name = "tether", git = "{tether.REPO}.git?rev=main" }}', ""),
        (f'{{ name = "tether", git = "{tether.REPO}" }}', ""),
        (
            f'{{ name = "tether", extras = ["whisper"], url = "{OLD_URL}" }}',
            "whisper",
        ),
    ],
)
def test_official_installs_are_accepted(tmp_path, requirement, extras):
    prefix, bins = install(tmp_path, requirement)
    assert tether.installation(prefix) == (extras, "3.12", bins)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"requirement": '{ name = "tether" }'},
        {"requirement": '{ name = "tether", directory = "/src/tether" }'},
        {"requirement": '{ name = "tether", editable = "/src/tether" }'},
        {
            "requirement": '{ name = "tether", url = '
            f'"https://github.com/someone/tether/archive/{OLD}.zip" }}'
        },
        {"requirement": f'{{ name = "tether", git = "{tether.REPO}?branch=feature" }}'},
        {"requirement": f'{{ name = "tether", url = "{OLD_URL}" }}, {{ name = "x" }}'},
        {"extra": 'constraints = [{ name = "fastapi" }]\n'},
        {"options": 'index-url = "https://example.test/simple"\n'},
    ],
)
def test_custom_installs_are_left_alone(tmp_path, kwargs):
    prefix, _ = install(tmp_path, **kwargs)
    with pytest.raises(tether.UpdateError, match="custom installation"):
        tether.installation(prefix)


def test_ssh_pairing_is_left_alone(tmp_path):
    prefix, _ = install(tmp_path / ".tether-pair-0123")
    with pytest.raises(tether.UpdateError, match="SSH pairing"):
        tether.installation(prefix)


@pytest.mark.parametrize("dangling", [False, True])
def test_a_command_taken_by_another_install_is_left_alone(tmp_path, dangling):
    prefix, bins = install(tmp_path)
    other = tmp_path / "other-tether"
    if not dangling:
        other.write_text("theirs")
    (bins / "tether").unlink()
    (bins / "tether").symlink_to(other)
    with pytest.raises(tether.UpdateError, match="something else"):
        tether.installation(prefix)


def fake_uv(tmp_path, monkeypatch, code=0):
    record = tmp_path / "uv-call.json"
    uv = tmp_path / "path" / "uv"
    uv.parent.mkdir()
    uv.write_text(
        f"#!{sys.executable}\nimport json, os, sys\n"
        f"open({str(record)!r}, 'w').write(json.dumps([sys.argv[1:], "
        "os.environ['UV_TOOL_DIR'], os.environ['UV_TOOL_BIN_DIR']]))\n"
        f"sys.exit({code})\n"
    )
    uv.chmod(0o755)
    monkeypatch.setenv("PATH", str(uv.parent))
    monkeypatch.setenv("UV_TOOL_DIR", str(tmp_path / "somewhere-else"))
    return record


def test_update_reinstalls_this_environment_from_main(tmp_path, monkeypatch):
    prefix, bins = install(tmp_path)
    record = fake_uv(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(tether, "revision", lambda: OLD)
    monkeypatch.setattr(tether, "latest_revision", lambda: NEW)
    tether.main(["update"])
    args, tool_dir, bin_dir = json.loads(record.read_text())
    assert args == [
        "tool",
        "install",
        "--no-config",
        "--reinstall",
        "--python",
        "3.12",
        f"tether @ {tether.REPO}/archive/{NEW}.zip",
    ]
    assert (tool_dir, bin_dir) == (str(prefix.parent), str(bins))


@pytest.mark.parametrize("args,current", [(["--check"], OLD), ([], NEW)])
def test_update_without_work_never_calls_uv(tmp_path, monkeypatch, args, current):
    prefix, _ = install(tmp_path)
    record = fake_uv(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(tether, "revision", lambda: current)
    monkeypatch.setattr(tether, "latest_revision", lambda: NEW)
    tether.main(["update", *args])
    assert not record.exists()


def test_revision_comes_from_the_receipt_when_uv_records_a_temporary_wheel(
    tmp_path, monkeypatch, capsys
):
    prefix, _ = install(tmp_path)
    record = fake_uv(tmp_path, monkeypatch)

    class Wheel:
        version = "0.0.1"

        def read_text(self, name):
            return '{"url": "file:///tmp/x/tether-0.0.1-py3-none-any.whl"}'

    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(tether.metadata, "distribution", lambda name: Wheel())
    monkeypatch.setattr(tether, "latest_revision", lambda: OLD)
    tether.main(["--version"])
    tether.main(["update", "--check"])
    tether.main(["update"])
    output = capsys.readouterr().out
    assert f"(revision {OLD})" in output
    assert "Up to date." in output and "Already up to date" in output
    assert not record.exists()


def test_update_failures_are_explained(tmp_path, monkeypatch):
    prefix, _ = install(tmp_path)
    fake_uv(tmp_path, monkeypatch, code=1)
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(tether, "latest_revision", lambda: NEW)
    with pytest.raises(SystemExit, match="could not install"):
        tether.main(["update"])

    def offline(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.undo()
    monkeypatch.setattr(tether.urllib.request, "urlopen", offline)
    with pytest.raises(tether.UpdateError, match="Nothing was changed"):
        tether.latest_revision()


def test_data_stays_in_a_checkout_and_leaves_an_installed_env(tmp_path, monkeypatch):
    assert config.home() == ROOT
    assert config.web_dir() == ROOT / "web"
    monkeypatch.setattr(config, "PACKAGE", tmp_path / "site-packages" / "server")
    assert config.home() == Path.home() / ".tether"


def test_wheel_serves_the_whole_ui_outside_the_checkout(tmp_path):
    uv = shutil.which("uv")
    if not uv:
        pytest.skip("uv is not installed")
    subprocess.run(
        [uv, "build", "--wheel", "--quiet", "--out-dir", str(tmp_path / "dist")],
        cwd=ROOT,
        check=True,
    )
    [wheel] = (tmp_path / "dist").glob("*.whl")
    site = tmp_path / "site-packages"
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        archive.extractall(site)

    web = {
        p.relative_to(ROOT / "web").as_posix()
        for p in (ROOT / "web").rglob("*")
        if p.is_file() and p.name != ".DS_Store"
    }
    assert {n[11:] for n in names if n.startswith("server/web/")} == web
    tops = {n.split("/")[0] for n in names}
    assert {t for t in tops if not t.endswith(".dist-info")} == {"cli", "server"}

    script = f"""
import sys
sys.path.insert(0, {str(site)!r})
from fastapi.testclient import TestClient
import server.main as app
assert app.__file__.startswith({str(site)!r}), app.__file__
with TestClient(app.app, base_url="http://127.0.0.1:4444") as client:
    for name in {sorted(web)!r}:
        assert client.get("/" + name).status_code == 200, name
    assert "<html" in client.get("/").text
print(app.DB_PATH)
"""
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("TETHER_")}
    result = subprocess.run(
        [sys.executable, "-I", "-c", script],
        cwd=tmp_path,
        env={**env, "HOME": str(home)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    database = home / ".tether" / "tether.db"
    assert result.stdout.splitlines()[-1] == str(database)
    assert database.is_file()
    assert not list(site.rglob("*.db"))

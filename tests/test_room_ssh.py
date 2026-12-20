import shlex

import pytest

from cli.ssh import command
from cli.tether_term import project_paths


def test_ssh_uses_verified_host_and_quotes_remote_argv():
    project = "app=/work/my folder; example"
    args = command("user@studio", "studio", [project], "/opt/tools/tether-term")
    assert args[-3:-1] == ["--", "user@studio"]
    for opt in [
        "StrictHostKeyChecking=yes",
        "BatchMode=yes",
        "ForwardAgent=no",
        "ClearAllForwardings=yes",
    ]:
        assert "-o" + opt in args
    assert shlex.split(args[-1]) == [
        "/opt/tools/tether-term",
        "--stdio",
        "--machine",
        "studio",
        "--project",
        project,
    ]


@pytest.mark.parametrize("host", ["-V", "box; echo", "user@host x"])
def test_reject_ssh_options(host):
    with pytest.raises(ValueError):
        command(host, "machine", [], "tether-term")


def test_projects_require_existing_directories_and_unique_aliases(tmp_path):
    entry = f"sample={tmp_path}"
    assert project_paths([entry]) == {"sample": tmp_path.resolve()}
    for args in [[entry, entry], ["bad=./"], [entry + "/absent"], ["=missing"]]:
        with pytest.raises(ValueError):
            project_paths(args)

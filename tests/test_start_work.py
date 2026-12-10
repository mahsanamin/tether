"""start-work routine: tasks open in a named zellij session."""

from routines.start_work import build_layout, kdl_string, session_name


def test_session_name_is_short_readable_and_safe():
    name = session_name("Fix the flaky login test in api!")
    assert name.startswith("task-fix-the-flaky-login-")
    assert len(name) <= 45
    assert all(c.isalnum() or c == "-" for c in name)
    assert session_name("").startswith("task-task-")
    assert session_name("x") != session_name("x")  # unique per task


def test_kdl_string_escapes_quotes_and_newlines():
    assert kdl_string('say "hi"\nnow\\') == '"say \\"hi\\"\\nnow\\\\"'


def test_layout_runs_the_launcher_with_dir_and_prompt():
    layout = build_layout("claude-session", "/work/api", 'fix "it"')
    assert 'pane command="claude-session"' in layout
    assert 'args "/work/api" "fix \\"it\\""' in layout
    assert 'cwd="/work/api"' in layout
    assert "zellij:tab-bar" in layout

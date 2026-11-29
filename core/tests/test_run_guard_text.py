"""dawnfix run guard-text and neutralise(): agent-written text before it reaches a tracker
(security review H2: no secret in an issue or PR body, fail closed; L6: no mentions, images or
outside links)."""
from dawnfix_core.run.cli import main
from dawnfix_core.run.guard import ZWSP, neutralise

REPO = "https://github.com/octo/shop-api"
KEY = "sk-ant-" + "A" * 40


def test_mentions_are_broken_outside_code():
    out = neutralise("cc @octo/platform and @alice, see `@pytest.fixture`\n```\n@decorator\n```\nmail a@example.com")
    assert f"@{ZWSP}octo/platform" in out and f"@{ZWSP}alice" in out
    assert "`@pytest.fixture`" in out and "\n@decorator\n" in out
    assert "a@example.com" in out


def test_links_only_into_the_repo_stay_links():
    text = (f"[the test]({REPO}/blob/main/t.py) [login here](https://evil.example/login) "
            "see https://evil.example/x and ![](https://track.example/p.gif) <img src=x> <a href='y'>z</a>")
    out = neutralise(text, (REPO,))
    assert f"[the test]({REPO}/blob/main/t.py)" in out
    assert "](https://evil.example" not in out and "login here (`https://evil.example/login`)" in out
    assert "`https://evil.example/x`" in out
    assert "![" not in out and "<img" not in out and "<a " not in out and "image removed" in out


def test_a_lookalike_prefix_is_not_the_repo():
    out = neutralise(f"[x]({REPO}-evil/a)", (REPO,))
    assert f"]({REPO}-evil/a)" not in out


def test_guard_text_refuses_a_secret_and_leaves_the_file(tmp_path):
    body = tmp_path / "b.md"
    body.write_text(f"debug env: DAWNFIX_AI_API_KEY={KEY}\n")
    rc = main(["guard-text", str(body)], env={"SCAN_AI_KEY": KEY})
    assert rc == 3 and KEY in body.read_text()


def test_guard_text_refuses_a_secret_split_over_lines(tmp_path):
    tok = "ghs_" + "Q" * 36
    body = tmp_path / "b.md"
    body.write_text(f"token {tok[:20]}\n{tok[20:]}\n")
    assert main(["guard-text", str(body)], env={"SCAN_GH_TOKEN": tok}) == 3


def test_guard_text_refuses_credential_shapes_without_knowing_the_value(tmp_path):
    body = tmp_path / "b.md"
    body.write_text("found " + "AKIA" + "ABCDEFGHIJKLMNOP in the config\n")
    assert main(["guard-text", str(body)], env={}) == 3


def test_guard_text_neutralises_a_clean_body_in_place(tmp_path):
    body, title = tmp_path / "b.md", tmp_path / "t.txt"
    body.write_text("Ping @octo/team, details at https://evil.example/a\n")
    title.write_text("crash in `checkout` for @bob")
    assert main(["guard-text", "--link-prefix", REPO, str(body)], env={}) == 0
    assert main(["guard-text", "--title", str(title)], env={}) == 0
    assert f"@{ZWSP}octo/team" in body.read_text() and "`https://evil.example/a`" in body.read_text()
    assert "`" not in title.read_text() and f"@{ZWSP}bob" in title.read_text()


def test_guard_text_refuses_a_symlink(tmp_path):
    (tmp_path / "real").write_text("x")
    (tmp_path / "link").symlink_to(tmp_path / "real")
    assert main(["guard-text", str(tmp_path / "link")], env={}) == 3

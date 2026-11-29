"""M7 (security review 29 Nov 2026): the GitHub WIF provider is keyed on the immutable
repository and owner ids and one branch by default, never on the mutable repository name alone."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "gcp" / "setup-wif.sh"
BASH = shutil.which("bash")


def _run(*args, gh_ids=None, tmp_path=None):
    env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp")}
    if gh_ids is not None:
        # A fake gh that answers the read-only repo lookup.
        (tmp_path / "gh").write_text("#!/bin/sh\ncase \"$*\" in *default_branch*) echo trunk ;; *) echo '%s' ;; esac\n" % gh_ids)
        (tmp_path / "gh").chmod(0o755)
        env["PATH"] = f"{tmp_path}:{env['PATH']}"
    return subprocess.run([BASH, str(SCRIPT), "--dry-run", *args], capture_output=True, text=True, env=env)


@pytest.mark.skipif(BASH is None, reason="bash")
def test_default_is_one_branch_and_the_immutable_ids():
    r = _run("--repo-id", "123456", "--owner-id", "7890", "my-project-id", "example-org/my-app")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "assertion.repository_id==\\'123456\\'" in out
    assert "assertion.repository_owner_id==\\'7890\\'" in out
    assert "assertion.ref==\\'refs/heads/main\\'" in out
    assert "attribute.repository_id=assertion.repository_id" in out
    assert "attribute.repository_owner_id=assertion.repository_owner_id" in out
    assert "attribute.repository_id/123456" in out
    assert "attribute.repository/example-org" not in out  # the binding is not on the name
    assert "assertion.repository==" not in out


@pytest.mark.skipif(BASH is None, reason="bash")
def test_ids_and_default_branch_come_from_gh(tmp_path):
    r = _run("my-project-id", "example-org/my-app", gh_ids="111 222", tmp_path=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "assertion.repository_id==\\'111\\'" in r.stdout and "assertion.repository_owner_id==\\'222\\'" in r.stdout
    assert "refs/heads/trunk" in r.stdout


@pytest.mark.skipif(BASH is None, reason="bash")
def test_explicit_branch_wins_and_bad_ids_are_refused():
    r = _run("--branch", "release", "--repo-id", "1", "--owner-id", "2", "my-project-id", "example-org/my-app")
    assert "refs/heads/release" in r.stdout
    r = _run("--repo-id", "abc", "--owner-id", "2", "my-project-id", "example-org/my-app")
    assert r.returncode == 2 and "bad --repo-id" in r.stderr

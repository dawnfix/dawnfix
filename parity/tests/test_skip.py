"""`skip: [lambda, ecs]` for a role deployed with IncludeLambdaEnv / IncludeEcsEnv false: those
sources are never called, the other side's functions or services are not reported missing,
and the report says what was not compared. Plus the next step for a literal secret."""
import io
import json

import pytest

from dawnfix_parity.cli import run
from dawnfix_parity.collect import collect
from dawnfix_parity.config import ConfigError, load, parse
from dawnfix_parity.diff import diff
from dawnfix_parity.resolve import Resolver
from tests.conftest import NOW, PLANTED


def _with_skip(config_file, envs, kinds):
    text = config_file.read_text()
    for env in envs:
        text = text.replace(f"\n  {env}:\n", f"\n  {env}:\n    skip: [{', '.join(kinds)}]\n", 1)
    config_file.write_text(text)


def _diff(world, config_file, skips):
    cfg = load(config_file)
    for env in ("dev", "prod"):
        world.queue_env(env, skip=skips.get(env, ()))
    envs = [cfg.env("dev"), cfg.env("prod")]
    awss = {e.name: world.factory(e) for e in envs}
    snaps = collect(envs, awss)
    res = diff(cfg, snaps["dev"], snaps["prod"], Resolver(snaps, cfg.envs, awss))
    world.assert_done()  # and no call to a skipped source: its Stubber would have refused it
    return res, snaps


def test_skip_is_parsed_and_checked():
    base = {"environments": {"prod": {"region": "eu-central-1", "skip": ["lambda", "ecs", "lambda"]}}}
    assert parse(base).env("prod").skip == ("lambda", "ecs")
    assert parse({"environments": {"prod": {"region": "eu-central-1"}}}).env("prod").skip == ()
    with pytest.raises(ConfigError, match="unknown sources"):
        parse({"environments": {"prod": {"region": "eu-central-1", "skip": ["ssm"]}}})


def test_skip_lambda_on_both_sides(world, config_file):
    _with_skip(config_file, ["dev", "prod"], ["lambda"])
    res, snaps = _diff(world, config_file, {"dev": ("lambda",), "prod": ("lambda",)})
    assert not [i for s in snaps.values() for i in s.items if i.kind == "lambda"]
    assert not [f for f in res.findings if f.key.startswith("lambda:")]
    # the planted Lambda PASSWORD was never read, so there is no plaintext finding
    assert not [f for f in res.findings if f.kind == "plaintext_secret"]
    assert any("lambda not compared between dev and prod" in w for w in res.warnings)
    assert [f for f in res.findings if f.key.startswith("ecs:")]  # ECS still compared


def test_skip_on_one_side_reports_nothing_missing(world, config_file):
    _with_skip(config_file, ["prod"], ["lambda", "ecs"])
    res, snaps = _diff(world, config_file, {"prod": ("lambda", "ecs")})
    assert [i for i in snaps["dev"].items if i.kind == "lambda"]  # dev still read
    assert not [f for f in res.findings if f.kind.startswith("missing_in") and f.key.split(":")[0] in ("lambda", "ecs")]
    assert any("skip: [ecs] in prod" in w for w in res.warnings)


@pytest.mark.parametrize("fmt", ["text", "markdown", "json"])
def test_literal_secret_comes_with_the_next_step(world, config_file, fmt):
    world.queue_env("dev")
    world.queue_env("prod")
    out, err = io.StringIO(), io.StringIO()
    code = run(["-c", str(config_file), "diff", "--left", "dev", "--right", "prod", "--format", fmt],
               aws_factory=world.factory, now=NOW, out=out, err=err)
    assert code == 0, err.getvalue()
    text = out.getvalue()
    if fmt == "json":
        (step,) = json.loads(text)["next_steps"]
    else:
        step = text
    for words in ("Secrets Manager", "SSM SecureString", "IAM role", "rotate it"):
        assert words in step, words
    assert PLANTED["password"] not in text


def test_no_next_step_when_the_literal_is_allowed(world, config_file):
    config_file.write_text(config_file.read_text() + "allow:\n  - {kind: plaintext_secret, key: '*', reason: x}\n")
    world.queue_env("dev")
    world.queue_env("prod")
    out = io.StringIO()
    run(["-c", str(config_file), "diff", "--left", "dev", "--right", "prod"],
        aws_factory=world.factory, now=NOW, out=out, err=io.StringIO())
    assert "next step:" not in out.getvalue()

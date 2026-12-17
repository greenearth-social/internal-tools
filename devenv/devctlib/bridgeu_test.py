import pytest

from devctlib import bridgeu, cli
from devctlib.ctx import Die
from devctlib.runner import CommandFailed
from devctlib.testing import FakeRunner, fake, make_ctx

SNAPSHOT = (
    "post_uri,score,created_at,n_communities\n"
    "at://did:plc:author/app.bsky.feed.post/a,1.2345678901234567,"
    "2026-12-15 12:30:00.654321+02:30,17\n"
    "at://did:plc:author/app.bsky.feed.post/b,0.5,2026-12-15 10:00:00+00,\n"
)


def test_load_da_scores_targets_named_local_database_and_passes_snapshot_unchanged(tmp_path):
    ctx = make_ctx(tmp_path)
    runtime = ctx.devenv / ".runtime.study"
    runtime.mkdir()
    (runtime / "ports.json").write_text('{"offset": 10}')
    snapshot = tmp_path / "DA snapshot.csv"
    snapshot.write_text(SNAPSHOT)
    runner = FakeRunner()

    assert (
        cli.run(
            ["--name", "study", "load-da-scores", str(snapshot)],
            devenv=ctx.devenv,
            environ={"BRIDGEU_DATABASE_URL": "postgresql://production.example/production"},
            runner=runner,
        )
        == 0
    )

    assert len(runner.calls) == 1
    invocation = runner.calls[0]
    assert invocation.env["GE_DEV_NAME"] == "ge-study"
    assert invocation.options["input"] == SNAPSHOT
    assert runner.compose_lines() == [
        "exec -T bridgeu-postgres psql -X "
        "postgresql://bridgeu:bridgeu@127.0.0.1:5432/bridgeu?sslmode=disable "
        "--single-transaction --set ON_ERROR_STOP=1 "
        "--command TRUNCATE public.da_post_scores "
        r"--command \copy public.da_post_scores (post_uri, score, created_at, n_communities) "
        "FROM STDIN WITH (FORMAT csv, HEADER MATCH)"
    ]


@pytest.mark.parametrize("args", [[], ["one.csv", "two.csv"]])
def test_load_da_scores_requires_one_file(tmp_path, args):
    ctx = make_ctx(tmp_path)
    with pytest.raises(Die, match="usage: devctl load-da-scores"):
        bridgeu.cmd_load_da_scores(ctx, args)
    assert not fake(ctx).calls


@pytest.mark.parametrize("kind", ["missing", "directory", "empty", "whitespace", "non_utf8"])
def test_unreadable_or_empty_snapshot_does_not_touch_database(tmp_path, kind):
    ctx = make_ctx(tmp_path)
    snapshot = tmp_path / "snapshot.csv"
    if kind == "directory":
        snapshot.mkdir()
    elif kind == "empty":
        snapshot.write_text("")
    elif kind == "whitespace":
        snapshot.write_text(" \n")
    elif kind == "non_utf8":
        snapshot.write_bytes(b"\xff")

    with pytest.raises(Die, match="DA snapshot"):
        bridgeu.cmd_load_da_scores(ctx, [str(snapshot)])
    assert not fake(ctx).calls


def test_load_da_scores_propagates_postgres_failure(tmp_path):
    ctx = make_ctx(tmp_path, runner=FakeRunner(lambda argv: 3))
    snapshot = tmp_path / "snapshot.csv"
    snapshot.write_text(SNAPSHOT)

    with pytest.raises(CommandFailed) as error:
        bridgeu.cmd_load_da_scores(ctx, [str(snapshot)])

    assert error.value.returncode == 3
    assert len(fake(ctx).calls) == 1

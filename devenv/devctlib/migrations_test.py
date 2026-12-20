import hashlib

import pytest

from devctlib import migrations
from devctlib.ctx import Die
from devctlib.testing import FakeRunner, fake, make_ctx


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture
def checkout(tmp_path):
    """A bridg-eu checkout with one graph migration and two of its own."""
    repo = tmp_path / "bridg-eu"
    (repo / ".git").mkdir(parents=True)
    graph = repo / "graph" / "internal" / "store" / "migrations"
    graph.mkdir(parents=True)
    (graph / "001_schema.sql").write_text("graph one")
    db = repo / "db"
    db.mkdir()
    (db / "001_da_post_scores.sql").write_text("db one")
    (db / "004_da_post_scores_n_communities.sql").write_text("db four")
    return repo


def runner(applied: str | int, *, running: bool = True) -> FakeRunner:
    """bridgeu-postgres running or not, and what devenv.schema_migrations holds."""

    def respond(argv):
        if "ps" in argv:
            return "bridgeu-postgres" if running else ""
        if migrations.APPLIED_SQL in argv:
            return applied
        return None

    return FakeRunner(respond)


def test_checkout_migrations_are_named_as_the_initializer_records_them(tmp_path, checkout):
    ctx = make_ctx(tmp_path)
    assert migrations.checkout_migrations(ctx) == {
        "graph/001_schema.sql": sha("graph one"),
        "db/001_da_post_scores.sql": sha("db one"),
        "db/004_da_post_scores_n_communities.sql": sha("db four"),
    }


def test_new_and_changed_migrations_are_pending(tmp_path, checkout):
    applied = "\n".join(
        [
            f"graph/001_schema.sql {sha('graph one')}",
            f"db/001_da_post_scores.sql {sha('edited since')}",
        ]
    )
    ctx = make_ctx(tmp_path, runner=runner(applied))
    assert migrations.pending_migrations(ctx) == [
        "db/001_da_post_scores.sql",
        "db/004_da_post_scores_n_communities.sql",
    ]


def test_a_database_without_the_record_has_everything_pending(tmp_path, checkout):
    ctx = make_ctx(tmp_path, runner=runner(1))  # relation devenv.schema_migrations doesn't exist
    assert len(migrations.pending_migrations(ctx)) == 3


def test_migrate_applies_only_when_something_is_pending(tmp_path, checkout, capsys):
    ctx = make_ctx(tmp_path, runner=runner(f"graph/001_schema.sql {sha('graph one')}"))
    migrations.cmd_migrate(ctx, [])
    assert "run --rm --no-deps bridgeu-db-init" in fake(ctx).compose_lines()
    out = capsys.readouterr().out
    assert "2 pending migration(s)" in out and "db/004_da_post_scores_n_communities.sql" in out

    everything = "\n".join(
        f"{name} {digest}" for name, digest in migrations.checkout_migrations(ctx).items()
    )
    ctx = make_ctx(tmp_path, runner=runner(everything))
    migrations.cmd_migrate(ctx, [])
    assert "run --rm --no-deps bridgeu-db-init" not in fake(ctx).compose_lines()
    assert "up to date" in capsys.readouterr().out


def test_migrate_check_lists_and_fails_without_applying(tmp_path, checkout, capsys):
    ctx = make_ctx(tmp_path, runner=runner(""))
    with pytest.raises(SystemExit) as exit_info:
        migrations.cmd_migrate(ctx, ["--check"])
    assert exit_info.value.code == 1
    assert "run --rm --no-deps bridgeu-db-init" not in fake(ctx).compose_lines()
    assert "devctl migrate" in capsys.readouterr().out


def test_migrate_needs_the_database_running(tmp_path, checkout):
    ctx = make_ctx(tmp_path, runner=runner("", running=False))
    with pytest.raises(Die, match="devctl up applies every migration"):
        migrations.cmd_migrate(ctx, [])


def test_migrate_needs_bridgeu(tmp_path):
    with pytest.raises(Die, match="check out bridg-eu"):
        migrations.cmd_migrate(make_ctx(tmp_path, runner=runner("")), [])


def test_migrate_rejects_unknown_arguments(tmp_path, checkout):
    with pytest.raises(Die, match="usage"):
        migrations.cmd_migrate(make_ctx(tmp_path, runner=runner("")), ["--force"])

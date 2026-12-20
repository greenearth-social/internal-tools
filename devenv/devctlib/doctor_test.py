import json
import socket

import pytest

from devctlib import doctor
from devctlib.ctx import Die
from devctlib.testing import FakeRunner, make_ctx


def running(*services):
    def respond(argv):
        if "ps" in argv and "running" in argv:
            return "\n".join(services) + "\n"
        return None

    return FakeRunner(respond)


def closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def with_bundles(ctx):
    models = ctx.devenv / "models" / "data"
    fixtures = ctx.devenv / "fixtures" / "data"
    models.mkdir(parents=True)
    fixtures.mkdir(parents=True)
    (models / "manifest.json").write_text(json.dumps({"tag": "t"}))
    (fixtures / "manifest.json").write_text(json.dumps({"counts": {"posts": 1, "likes": 2}}))
    for repo in ("api", "ingex", "frontend", "inference-service", "bridg-eu"):
        (ctx.repo_root / repo / ".git").mkdir(parents=True)


def test_a_running_api_without_es_keys_still_gets_a_full_report(tmp_path, capsys):
    """The bash version stopped silently here: its posts count ran es_curl,
    which died for want of a key, and set -e took the whole run with it."""
    ctx = make_ctx(tmp_path, runner=running("api", "firebase"))
    ctx.ports["API"] = closed_port()  # not a real api that happens to be up
    with_bundles(ctx)

    doctor.cmd_doctor(ctx, [])

    out = capsys.readouterr().out
    assert "no minted Elasticsearch keys yet" in out
    assert "no posts indexed" in out
    assert "api isn't answering" in out
    assert "warning(s), nothing fatal" in out


@pytest.mark.parametrize(("live", "skipped"), [("es", True), ("perspective", False)])
def test_only_live_es_skips_the_local_data_checks(tmp_path, capsys, live, skipped):
    """`*es*` used to match perspective too."""
    ctx = make_ctx(tmp_path, runner=running("api"), env={"GE_DEV_LIVE": live})

    assert doctor.check_stack(ctx, doctor.Report()) is not skipped
    assert ("local data checks skipped" in capsys.readouterr().out) == skipped


def test_summary():
    report = doctor.Report()
    report.ok("fine")
    report.warn("hmm", "do this")
    with pytest.raises(Die, match=r"^1 problem\(s\) and 1 warning\(s\) found$"):
        report.fail("bad")
        report.summary()


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ("120 500 3", "ok    500 DA-scored posts, over a graph of 120 follows"),
        ("120 0 -1", "warn  da_post_scores is empty"),
        ("120 500 200", "warn  newest DA-scored post 200h old"),
        ("", "warn  couldn't read the BridgEU tables"),
    ],
)
def test_bridgeu_data_check(tmp_path, capsys, row, expected):
    ctx = make_ctx(tmp_path, runner=FakeRunner(lambda argv: row if "psql" in argv else None))
    doctor.check_bridgeu_data(ctx, doctor.Report())
    assert expected in capsys.readouterr().out


def test_bridgeu_migrations_check(tmp_path, capsys, monkeypatch):
    pending = ["db/004_da_post_scores_n_communities.sql"]
    monkeypatch.setattr(doctor, "pending_migrations", lambda ctx: pending)
    doctor.check_bridgeu_migrations(make_ctx(tmp_path), doctor.Report())
    out = capsys.readouterr().out
    assert "1 BridgEU migration(s) not applied: db/004" in out and "devctl migrate" in out

    pending = []
    doctor.check_bridgeu_migrations(make_ctx(tmp_path), doctor.Report())
    assert "every migration in the checkout" in capsys.readouterr().out

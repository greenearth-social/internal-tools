import json
from collections import Counter

import dev_users
import pytest


def _dev_users_file(tmp_path, users):
    path = tmp_path / "dev_users.json"
    path.write_text(json.dumps({"users": users}))
    return path


def test_dev_users_load_with_their_checked_in_dids_and_no_network(tmp_path, monkeypatch):
    def no_network(*_a, **_k):
        raise AssertionError("resolving should not happen when the did is already recorded")

    monkeypatch.setattr(dev_users.urllib.request, "urlopen", no_network)
    path = _dev_users_file(
        tmp_path,
        [
            {"handle": "a.bsky.social", "did": "did:plc:aaaaaaaaaaaaaaaaaaaaaaaa"},
            {"handle": "b.bsky.social", "did": "did:plc:bbbbbbbbbbbbbbbbbbbbbbbb"},
        ],
    )

    users = dev_users.load_dev_users(path)

    assert [u["did"] for u in users] == [
        "did:plc:aaaaaaaaaaaaaaaaaaaaaaaa",
        "did:plc:bbbbbbbbbbbbbbbbbbbbbbbb",
    ]
    assert users[0]["handle"] == "a.bsky.social"


def test_dev_user_with_only_a_handle_is_resolved(tmp_path, monkeypatch):
    # Adding a teammate should take one line, not a manual DID lookup.
    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"did": "did:plc:cccccccccccccccccccccccc"}'

    monkeypatch.setattr(dev_users.urllib.request, "urlopen", lambda *_a, **_k: _Resp())
    path = _dev_users_file(tmp_path, [{"handle": "new.bsky.social"}])

    assert dev_users.load_dev_users(path) == [
        {"handle": "new.bsky.social", "did": "did:plc:cccccccccccccccccccccccc"}
    ]


def test_dev_user_that_cannot_be_resolved_fails_the_run(tmp_path, monkeypatch):
    def unreachable(*_a, **_k):
        raise dev_users.urllib.error.URLError("no route to host")

    monkeypatch.setattr(dev_users.urllib.request, "urlopen", unreachable)
    path = _dev_users_file(tmp_path, [{"handle": "gone.bsky.social"}])

    with pytest.raises(SystemExit) as exc:
        dev_users.load_dev_users(path)
    assert "gone.bsky.social" in str(exc.value)


def test_duplicate_dev_dids_are_collapsed(tmp_path):
    path = _dev_users_file(
        tmp_path,
        [
            {"handle": "old.bsky.social", "did": "did:plc:aaaaaaaaaaaaaaaaaaaaaaaa"},
            {"handle": "renamed.bsky.social", "did": "did:plc:aaaaaaaaaaaaaaaaaaaaaaaa"},
        ],
    )

    assert len(dev_users.load_dev_users(path)) == 1


def test_empty_dev_user_list_fails_rather_than_silently_skipping(tmp_path):
    # Silently generating a fixture with no dev users is the bug, not a mode.
    with pytest.raises(SystemExit):
        dev_users.load_dev_users(_dev_users_file(tmp_path, []))


@pytest.mark.skipif(
    not dev_users.DEV_USERS_FILE.exists(),
    reason="no api checkout next to internal-tools (CI); the api validates its own list",
)
def test_the_checked_in_dev_user_list_is_usable():
    users = dev_users.load_dev_users(dev_users.DEV_USERS_FILE)

    assert len(users) >= 1
    assert all(u["did"].startswith("did:plc:") for u in users)


def test_summarize_dev_users_reports_accounts_with_no_history(capsys):
    rows = dev_users.summarize_dev_users(
        [
            {"handle": "active.bsky.social", "did": "did:plc:active"},
            {"handle": "quiet.bsky.social", "did": "did:plc:quiet"},
        ],
        Counter({"did:plc:active": 3}),
    )

    assert rows == [
        {"handle": "active.bsky.social", "did": "did:plc:active", "likes": 3},
        {"handle": "quiet.bsky.social", "did": "did:plc:quiet", "likes": 0},
    ]
    # An account with no likes gets an unpersonalized feed weeks later, when
    # nobody remembers how the fixture was built. Say it now.
    assert "quiet.bsky.social" in capsys.readouterr().out


def test_default_team_list_is_the_api_checkout_s_internal_users_file():
    # One list of team accounts, owned by the api (which targets PostHog flags
    # with it); internal-tools reads it from the sibling checkout.
    internal_tools = dev_users.DEV_USERS_FILE.parents[4] / "internal-tools"
    assert dev_users.DEV_USERS_FILE.parts[-4:] == ("api", "src", "app", "internal_users.json")
    # The api checkout sits next to this repo's checkout.
    assert dev_users.DEV_USERS_FILE.parents[3].parent == internal_tools.parent


def test_missing_team_list_points_at_the_api_checkout(tmp_path):
    with pytest.raises(SystemExit) as exit_info:
        dev_users.load_dev_users(tmp_path / "internal_users.json")
    assert "api repo" in str(exit_info.value)

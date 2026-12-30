"""The team's own accounts, which generate_sample.py mixes into a fixture by default."""

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

# The team's accounts, shared with the api, which sends is_internal to PostHog
# from the same file. Read from the api checkout next to this one.
DEV_USERS_FILE = Path(__file__).resolve().parents[3] / "api" / "src" / "app" / "internal_users.json"
RESOLVE_HANDLE_URL = "https://public.api.bsky.app/xrpc/com.atproto.identity.resolveHandle"


# --------------------------------------------------------------------------
# dev-team accounts
#
# A fixture's like graph comes from whoever happened to be most active on
# Bluesky during the sampled window, which is never us — so signing into a
# devenv frontend as yourself lands on a user the fixture has never heard of,
# and the feed comes back empty and unpersonalized (issue internal-tools#22).
# Seeding the sample cohort with the team's own DIDs fixes that at the source.
# --------------------------------------------------------------------------


def resolve_handle(handle: str) -> str:
    """Resolve a Bluesky handle to a DID via the public appview (no auth)."""
    url = f"{RESOLVE_HANDLE_URL}?{urllib.parse.urlencode({'handle': handle})}"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            return json.loads(resp.read())["did"]
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
        sys.exit(
            f"FATAL: could not resolve dev-team handle {handle}: {e}\n"
            f"       Fix or remove the entry in {DEV_USERS_FILE}, or pass --no-dev-users."
        )


def load_dev_users(path: Path) -> list[dict]:
    """Load the checked-in dev-team account list as [{handle, did}, ...].

    Entries normally carry their DID, so a generation run needs no network for
    this. A freshly added entry may list only a handle; that one gets resolved
    here and printed, so it can be pasted back into the file and stay stable
    afterwards (handles get renamed, DIDs don't).
    """
    try:
        doc = json.loads(path.read_text())
    except FileNotFoundError:
        sys.exit(
            f"FATAL: team account list {path} not found. It lives in the api repo: check out "
            f"api next to internal-tools, pass --dev-users PATH, or pass --no-dev-users."
        )
    except json.JSONDecodeError as e:
        sys.exit(f"FATAL: dev user list {path} is not valid JSON: {e}")

    users: list[dict] = []
    seen: set[str] = set()
    for entry in doc.get("users") or []:
        handle = (entry.get("handle") or "").strip()
        did = (entry.get("did") or "").strip()
        if not handle and not did:
            sys.exit(f"FATAL: {path} has an entry with neither a handle nor a did: {entry}")
        if not did:
            did = resolve_handle(handle)
            print(f"  resolved {handle} -> {did} (paste this into {path.name})")
        if not did.startswith("did:"):
            sys.exit(f"FATAL: {path}: {handle or did} has a did that isn't a DID: {did!r}")
        if did in seen:
            continue
        seen.add(did)
        users.append({"handle": handle or did, "did": did})

    if not users:
        sys.exit(f"FATAL: {path} lists no dev users (pass --no-dev-users to skip it)")
    print(f"  {len(users)} dev-team accounts will be mixed into the sample")
    return users


def summarize_dev_users(dev_users: list[dict], likes_by_did: Counter) -> list[dict]:
    """Per-account like counts for the manifest, loudest problem first.

    An account with zero likes is the exact failure this feature exists to
    prevent, and it's invisible until someone logs in as that account weeks
    later — so say it at generation time, while the window can still be
    widened.
    """
    rows = [
        {"handle": user["handle"], "did": user["did"], "likes": likes_by_did.get(user["did"], 0)}
        for user in dev_users
    ]
    empty = [row["handle"] for row in rows if row["likes"] == 0]
    if empty:
        print(
            f"  WARNING: {len(empty)} dev account(s) contributed no likes and will get an "
            f"unpersonalized feed: {', '.join(empty)}"
        )
    with_likes = len(rows) - len(empty)
    print(f"  dev accounts with history in this fixture: {with_likes}/{len(rows)}")
    return rows

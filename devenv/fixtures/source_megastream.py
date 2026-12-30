"""--source megastream-files: posts from megastream files, with an invented like graph.

generate_sample.py's docstring explains when to use it.
"""

import argparse
import datetime as dt
import json
import random
import sqlite3
import sys
import zipfile
from collections import Counter
from pathlib import Path

import generate_graph
from dev_users import summarize_dev_users
from fixture_set import EMBED_MODEL, iso_z, parse_iso, write_fixture_set

TID_ALPHABET = "234567abcdefghijklmnopqrstuvwxyz"


def read_megastream_posts(input_dir: Path) -> list[dict]:
    """Read post rows out of existing megastream .db.zip files, keeping only
    creates that carry a MiniLM embedding (what ingest will actually index)."""
    rows: list[dict] = []
    seen_uris: set[str] = set()
    zips = sorted(input_dir.glob("*.db.zip"))
    if not zips:
        sys.exit(f"FATAL: no *.db.zip files in {input_dir}")
    for src in zips:
        tmp_db = src.with_suffix(".tmp-extract")
        if zipfile.is_zipfile(src):
            with zipfile.ZipFile(src) as zf:
                member = next(m for m in zf.namelist() if m.endswith(".db"))
                tmp_db.write_bytes(zf.read(member))
        else:
            tmp_db.write_bytes(src.read_bytes())
        conn = sqlite3.connect(tmp_db)
        try:
            for at_uri, did, raw_post, inferences in conn.execute(
                "SELECT at_uri, did, raw_post, inferences FROM enriched_posts"
            ):
                if not (at_uri and raw_post and inferences):
                    continue
                try:
                    raw = json.loads(raw_post)
                    inf = json.loads(inferences)
                except json.JSONDecodeError:
                    continue
                message = raw.get("message") or {}
                commit = message.get("commit") or {}
                record = commit.get("record") or {}
                created_raw = record.get("createdAt")
                if commit.get("operation") != "create" or not created_raw:
                    continue
                if EMBED_MODEL not in (inf.get("text_embeddings") or {}):
                    continue
                if at_uri in seen_uris:
                    continue
                seen_uris.add(at_uri)
                rows.append(
                    {
                        "at_uri": at_uri,
                        "did": did,
                        "created_at": parse_iso(created_raw),
                        "raw_post": raw_post,
                        "inferences": inferences,
                    }
                )
        finally:
            conn.close()
            tmp_db.unlink()
        print(f"  read {src.name}")
    return rows


def synth_did(rng: random.Random, i: int) -> str:
    # did:plc identifiers are 24 chars of base32; use a recognizable dev prefix.
    suffix = "".join(rng.choices(TID_ALPHABET, k=24 - len(f"gedev{i:03d}")))
    return f"did:plc:gedev{i:03d}{suffix}"


def synth_tid(rng: random.Random) -> str:
    return "".join(rng.choices(TID_ALPHABET, k=13))


def run_megastream_files(args: argparse.Namespace, out_dir: Path, dev_users: list[dict]) -> None:
    input_dir = Path(args.input).expanduser()
    print(f"Reading megastream files from {input_dir}")
    posts = read_megastream_posts(input_dir)
    if not posts:
        sys.exit("FATAL: no usable posts (creates with MiniLM embeddings) found")
    print(f"  {len(posts)} usable posts")

    rng = random.Random(args.seed)

    # The input files may span months (the checked-in test archives do), which
    # would leave almost nothing inside the api's recency windows after
    # rebasing. Compress timestamps into a dense window ending at the newest
    # original post, preserving order.
    posts.sort(key=lambda p: p["created_at"])
    span = dt.timedelta(hours=args.window_hours)
    end = max(p["created_at"] for p in posts)
    for i, post in enumerate(posts):
        frac = (i + rng.uniform(0.1, 0.9)) / len(posts)
        new_created = end - span + frac * span
        post["created_at"] = new_created
        raw = json.loads(post["raw_post"])
        time_us = int(new_created.timestamp() * 1_000_000)
        raw["time_us"] = time_us
        message = raw.get("message") or {}
        message["time_us"] = time_us
        record = ((message.get("commit") or {}).get("record")) or {}
        record["createdAt"] = iso_z(new_created)
        post["raw_post"] = json.dumps(raw)

    window_start = end - span
    window_end = end + dt.timedelta(hours=1)

    # Zipf-flavored popularity over a shuffled post order, so a stable head of
    # popular posts exists (popularity generator) along with a long tail.
    shuffled = posts[:]
    rng.shuffle(shuffled)
    weights = [1.0 / (rank + 10) for rank in range(len(shuffled))]

    def sample_without_replacement(k: int) -> list[dict]:
        # Efraimidis-Spirakis weighted reservoir keys: top-k by u^(1/w).
        keyed = [
            (rng.random() ** (1.0 / w), post) for w, post in zip(weights, shuffled, strict=True)
        ]
        keyed.sort(key=lambda pair: pair[0], reverse=True)
        return [post for _, post in keyed[:k]]

    # The dev team gets synthesized histories alongside the invented likers, so
    # signing in as yourself works in this mode too. Their DIDs are real; the
    # likes attributed to them here are not, which is fine — this mode invents
    # the whole like graph.
    cohort = [user["did"] for user in dev_users] + [synth_did(rng, i) for i in range(args.cohort)]
    likes: list[dict] = []
    per_post = Counter()
    per_user = Counter()
    for did in cohort:
        target_count = min(len(posts), rng.randint(args.min_likes, args.max_likes))
        for post in sample_without_replacement(target_count):
            liked_at = min(
                post["created_at"] + dt.timedelta(minutes=rng.expovariate(1 / 90.0)),
                window_end - dt.timedelta(seconds=1),
            )
            likes.append(
                {
                    "at_uri": f"at://{did}/app.bsky.feed.like/{synth_tid(rng)}",
                    "subject_uri": post["at_uri"],
                    "author_did": did,
                    "created_at": iso_z(liked_at),
                    "indexed_at": iso_z(liked_at),
                }
            )
            per_post[post["at_uri"]] += 1
            per_user[did] += 1

    post_authors = {p["at_uri"]: p["did"] for p in posts}
    like_counts = [
        {"at_uri": uri, "author_did": post_authors[uri], "like_count": count}
        for uri, count in per_post.items()
    ]
    dev_dids = {user["did"] for user in dev_users}
    personas = [
        {"did": did, "likes": count} for did, count in per_user.most_common() if did not in dev_dids
    ][: args.personas]
    dev_user_rows = summarize_dev_users(dev_users, per_user) if dev_users else []

    write_fixture_set(
        out_dir,
        "megastream-files",
        posts,
        likes,
        like_counts,
        personas,
        window_start,
        window_end,
        len(cohort),
        dev_user_rows,
        da_seed=args.seed,
        graph=generate_graph.graph_kwargs(args),
    )

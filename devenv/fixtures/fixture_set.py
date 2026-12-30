"""Writes a fixture set: megastream chunks, likes, like counts and the manifest.

Shared by both source modes of generate_sample.py (source_prod_es.py and
source_megastream.py), which only differ in where the posts and likes come from.
"""

import base64
import datetime as dt
import gzip
import json
import sqlite3
import struct
import subprocess
import zipfile
import zlib
from pathlib import Path

import generate_da_scores
import generate_graph

EMBED_MODEL = "all-MiniLM-L12-v2"
EMBED_DIMS = 384
CHUNK_ROWS = 20_000


def parse_iso(ts: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed


def iso_z(t: dt.datetime) -> str:
    return t.astimezone(dt.UTC).isoformat().replace("+00:00", "Z")


def encode_embedding(vector: list[float]) -> str:
    """float32 LE -> zlib -> RFC1924 base85; matches ingex's embeddings codec."""
    packed = struct.pack(f"<{len(vector)}f", *vector)
    return base64.b85encode(zlib.compress(packed)).decode()


def generator_commit() -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(Path(__file__).parent), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"


def build_raw_post(
    at_uri: str, did: str, text: str, created_at: dt.datetime, quote_uri: str | None
) -> str:
    time_us = int(created_at.timestamp() * 1_000_000)
    rkey = at_uri.rsplit("/", 1)[-1]
    raw: dict = {
        "at_uri": at_uri,
        "did": did,
        "time_us": time_us,
        "message": {
            "did": did,
            "kind": "commit",
            "time_us": time_us,
            "commit": {
                "operation": "create",
                "collection": "app.bsky.feed.post",
                "rkey": rkey,
                "record": {
                    "$type": "app.bsky.feed.post",
                    "text": text,
                    "createdAt": iso_z(created_at),
                },
            },
        },
    }
    if quote_uri:
        raw["hydrated_metadata"] = {"quote_post": {"uri": quote_uri}}
    return json.dumps(raw)


def write_megastream_chunks(out_dir: Path, posts: list[dict]) -> list[str]:
    """Write posts (sorted by created_at) as megastream SQLite .db.zip chunks.

    Each post dict needs: at_uri, did, created_at (datetime), raw_post (str),
    inferences (str). Chunk filenames carry the chunk's last-post timestamp,
    matching the spool convention megastream_ingest orders files by.
    """
    posts = sorted(posts, key=lambda p: p["created_at"])
    filenames: list[str] = []
    last_ts: dt.datetime | None = None
    for start in range(0, len(posts), CHUNK_ROWS):
        chunk = posts[start : start + CHUNK_ROWS]
        file_ts = chunk[-1]["created_at"]
        if last_ts is not None and file_ts <= last_ts:
            file_ts = last_ts + dt.timedelta(seconds=1)
        last_ts = file_ts
        name = f"mega_jetstream_{file_ts:%Y%m%d_%H%M%S}.db.zip"

        db_path = out_dir / (name.removesuffix(".zip"))
        db_path.unlink(missing_ok=True)
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                """
                CREATE TABLE enriched_posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at_uri TEXT CHECK(LENGTH(at_uri) <= 300),
                    did TEXT CHECK(LENGTH(did) <= 100),
                    time_us INTEGER,
                    raw_post TEXT CHECK(json_valid(raw_post)),
                    inferences TEXT CHECK(json_valid(inferences)),
                    enriched_metadata TEXT CHECK(json_valid(enriched_metadata)),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.executemany(
                "INSERT INTO enriched_posts"
                " (at_uri, did, time_us, raw_post, inferences, enriched_metadata, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        p["at_uri"],
                        p["did"],
                        int(p["created_at"].timestamp() * 1_000_000),
                        p["raw_post"],
                        p["inferences"],
                        "{}",
                        p["created_at"].strftime("%Y-%m-%d %H:%M:%S"),
                    )
                    for p in chunk
                ],
            )
            conn.commit()
        finally:
            conn.close()

        zip_path = out_dir / name
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(db_path, db_path.name)
        db_path.unlink()
        filenames.append(name)
        print(f"  wrote {name} ({len(chunk)} posts)")
    return filenames


def write_jsonl_gz(path: Path, docs: list[dict]) -> None:
    with gzip.open(path, "wt") as f:
        for doc in docs:
            f.write(json.dumps(doc) + "\n")


def write_fixture_set(
    out_dir: Path,
    source: str,
    posts: list[dict],
    likes: list[dict],
    like_counts: list[dict],
    personas: list[dict],
    window_start: dt.datetime,
    window_end: dt.datetime,
    cohort_size: int,
    dev_users: list[dict] | None = None,
    *,
    da_seed: int = generate_da_scores.DEFAULT_SEED,
    graph: dict | None = None,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("*.db.zip"):
        stale.unlink()

    files = write_megastream_chunks(out_dir, posts)
    write_jsonl_gz(out_dir / "likes.jsonl.gz", likes)
    write_jsonl_gz(out_dir / "like_counts.jsonl.gz", like_counts)

    manifest = {
        "schema_version": 1,
        "source": source,
        "generated_at": iso_z(dt.datetime.now(dt.UTC)),
        "generator_commit": generator_commit(),
        "window_start": iso_z(window_start),
        "window_end": iso_z(window_end),
        "embedding_model": EMBED_MODEL,
        "embedding_dims": EMBED_DIMS,
        "counts": {
            "posts": len(posts),
            "likes": len(likes),
            "cohort": cohort_size,
            "files": len(files),
        },
        "personas": personas,
        # Recorded so `devctl doctor` and anyone debugging "why is my feed
        # empty" can tell whether their own account made it into this fixture.
        "dev_users": dev_users or [],
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    # Read the finished chunks so DA rows match the exact post set and
    # timestamps that the Elasticsearch seed will ingest.
    generate_da_scores.generate(out_dir, seed=da_seed)
    if graph is not None:
        # Last: it reads the finished chunks, the likes and the manifest.
        generate_graph.generate(out_dir, **graph)
    print(f"Fixture set written to {out_dir}")
    print(f"  posts={len(posts)} likes={len(likes)} cohort={cohort_size}")
    for persona in personas:
        print(f"  persona {persona['did']} ({persona['likes']} likes)")
    for user in dev_users or []:
        print(f"  dev user {user['handle']} ({user['likes']} likes)")

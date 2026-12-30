#!/usr/bin/env python3
"""Generate the dev-environment sample fixture set (issue api#268).

Produces, in fixtures/data/:
- mega_jetstream_YYYYMMDD_HHMMSS.db.zip  — posts in megastream SQLite format
  (chunked), ingested by the real megastream_ingest binary at seed time
- likes.jsonl.gz        — like documents (LikeDoc schema)
- like_counts.jsonl.gz  — per-post like_count to apply after ingest
- da_post_scores.jsonl.gz — synthetic Diverse Approval scores for every post
- graph_*.jsonl.gz      — BridgEU's follow/like graph over the same posts
  (generate_graph.py), from which `devctl seed` computes real DA scores
- manifest.json         — window, counts, dev personas, generation metadata

Two source modes:

--source prod-es (default; source_prod_es.py)
    Samples a contiguous window from a real Elasticsearch cluster (read-only
    key is enough). Requires GE_ELASTICSEARCH_URL / GE_ELASTICSEARCH_API_KEY;
    for prod, port-forward first (see api/.claude/skills/verify).

    What makes the sample good, encoded here rather than as tribal knowledge:
    - a contiguous time window, because candidate generators lean on
      recency/popularity;
    - cohort-densified likes: pick active likers in the window and take ALL
      their likes on sampled posts, so per-user history is dense enough to
      exercise user featurization (uniform sampling would give everyone a
      1–2 like history and personalization would look broken);
    - danglers hydrated: posts liked by the cohort but outside the window are
      pulled into the sample, so likes never point at missing posts;
    - named dev personas: the densest likers, recorded in the manifest so
      feed requests have stable, interesting identities;
    - the team's own accounts (api/src/app/internal_users.json in the sibling
      api checkout, the one list of team accounts), pulled in over a
      longer lookback than the sample window, so signing into a devenv
      frontend as yourself gives a personalized feed instead of an empty one;
    - only posts with MiniLM embeddings (post_similarity / two_tower need
      them), keeping the popularity head and the long tail alike.

--source megastream-files (source_megastream.py)
    Builds the fixture from existing megastream .db.zip files (default: the
    checked-in samples in ingex/ingest/test_data/megastream) and synthesizes
    a like graph over them with Zipf-flavored popularity. No credentials or
    network needed — the path external contributors (and CI-less smoke tests)
    use. Deterministic under --seed. Liker DIDs here are invented, apart from
    the dev-team accounts, which get a synthesized history like everyone else
    so that logging in as yourself works in this mode too.

Both modes add reproducible random Diverse Approval scores in [0, 1], using
--seed; seeding falls back to these when a fixture has no graph.

Both modes also add BridgEU's social graph (generate_graph.py). With prod-es
it comes from prod BridgEU's graph database by default (--graph-url or
GE_GRAPH_DATABASE_URL, read-only, psql on PATH); --graph-source synthetic
plants communities instead, for anyone without that access. megastream-files
always defaults to synthetic.

Identities are real
-------------------
Posts, post authors, and liker DIDs are all kept as they are in the source
data. An earlier version of this script pseudonymized liker DIDs; that was
removed deliberately, and the reasoning is worth keeping:

The protection wasn't real. Graze's turbostream/megastream archives already
publish the complete Bluesky event history — every like, by every DID, going
back over a year — alongside hydrated posts. A fixture built from a few hours
of that window exposes nothing the archives don't already hand out in full,
so masking a subset bought no privacy while imposing real costs.

Those costs were concrete. Fake liker DIDs resolve to nobody, so the
`followed_users` and `network_likes` generators returned empty (a persona with
a synthetic DID has no follow graph), ranking couldn't be exercised against
the identities that produced the likes, and no fixture DID could be looked up
against the Bluesky API for debugging. Real DIDs make all of that work.

What this does mean: a published fixture is a real slice of public activity
and can't honor later deletions the way prod's tombstones do. That is the
accepted trade — the same one the upstream archives already make.


Stdlib only, so it runs on any python3 ≥ 3.11 or a stock python container.
"""

import argparse
from pathlib import Path

import generate_da_scores
import generate_graph
from dev_users import DEV_USERS_FILE, load_dev_users
from source_megastream import run_megastream_files
from source_prod_es import run_prod_es


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--source", choices=["prod-es", "megastream-files"], default="prod-es")
    parser.add_argument(
        "--out",
        default=str(Path(__file__).parent / "data"),
        help="output directory (default: fixtures/data next to this script)",
    )
    # prod-es options
    parser.add_argument("--window-end", help="ISO timestamp; default: 2h ago, on the hour")
    # Keep this comfortably larger than the api's largest recency window (24h)
    # so now-anchored queries see a full window even as a seeded environment
    # ages between re-seeds.
    parser.add_argument("--window-hours", type=int, default=48)
    parser.add_argument("--max-posts", type=int, default=100_000)
    parser.add_argument("--min-cohort-likes", type=int, default=10)
    parser.add_argument("--max-cohort", type=int, default=300)
    # Dev accounts like a handful of posts a week, not a handful an hour, so
    # their history has to be collected over a much longer stretch than the
    # sample window to add up to anything. Prod keeps likes and posts for 60
    # days, which bounds how far back this can usefully reach.
    parser.add_argument("--dev-user-lookback-days", type=int, default=30)
    # megastream-files options
    parser.add_argument(
        "--input",
        default=str(Path(__file__).resolve().parents[3] / "ingex/ingest/test_data/megastream"),
        help="directory of .db.zip files (default: ingex checked-in test data)",
    )
    parser.add_argument("--cohort", type=int, default=50)
    parser.add_argument("--min-likes", type=int, default=30)
    parser.add_argument("--max-likes", type=int, default=80)
    # common
    parser.add_argument(
        "--seed",
        type=int,
        default=generate_da_scores.DEFAULT_SEED,
        help="random seed for DA scores in both modes and synthetic megastream-file likes",
    )
    parser.add_argument("--personas", type=int, default=5)
    parser.add_argument(
        "--dev-users",
        default=str(DEV_USERS_FILE),
        help="team account list to mix in (default: the sibling api checkout's "
        "src/app/internal_users.json)",
    )
    parser.add_argument(
        "--no-dev-users",
        action="store_true",
        help="don't mix the dev team's own accounts into the sample",
    )
    generate_graph.add_arguments(parser, default_source=None)
    args = parser.parse_args()
    if args.graph_source is None:
        args.graph_source = "prod-graph" if args.source == "prod-es" else "synthetic"
    # Before the long Elasticsearch run, not after it.
    if args.graph_source == "prod-graph" and not args.graph_url:
        parser.error(
            f"the prod graph needs --graph-url or ${generate_graph.GRAPH_URL_ENV}"
            " (no access? add --graph-source synthetic)"
        )

    dev_users = [] if args.no_dev_users else load_dev_users(Path(args.dev_users).expanduser())

    out_dir = Path(args.out).expanduser()
    if args.source == "prod-es":
        run_prod_es(args, out_dir, dev_users)
    else:
        run_megastream_files(args, out_dir, dev_users)


if __name__ == "__main__":
    main()

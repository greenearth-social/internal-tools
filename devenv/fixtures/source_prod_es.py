"""--source prod-es: sample a window from a real Elasticsearch cluster.

generate_sample.py's docstring explains what the sampling aims for.
"""

import argparse
import datetime as dt
import http.client
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

import generate_graph
from dev_users import summarize_dev_users
from fixture_set import (
    EMBED_MODEL,
    build_raw_post,
    encode_embedding,
    iso_z,
    parse_iso,
    write_fixture_set,
)

EMBED_FIELD = "embeddings.all_MiniLM_L12_v2"
# Transport retries for the port-forwarded prod ES (see EsClient.search).
ES_MAX_ATTEMPTS = 6
ES_BACKOFF_CAP = 30
ES_RETRY_STATUS = frozenset({502, 503, 504, 429})


class EsClient:
    def __init__(self) -> None:
        try:
            self.url = os.environ["GE_ELASTICSEARCH_URL"].rstrip("/")
            self.key = os.environ["GE_ELASTICSEARCH_API_KEY"]
        except KeyError as e:
            sys.exit(f"FATAL: {e.args[0]} must be set for --source prod-es")
        verify = os.environ.get("GE_ELASTICSEARCH_VERIFY_SSL", "false").lower()
        self.ctx = None
        if self.url.startswith("https") and verify not in ("1", "true", "yes"):
            self.ctx = ssl._create_unverified_context()  # noqa: SLF001 - dev tooling, port-forwarded ES

    def search(self, index: str, body: dict) -> dict:
        """One _search, retrying transport failures.

        A full prod-es run is tens of minutes of requests over a kubectl
        port-forward, which drops connections routinely ("connection reset by
        peer"). Without retries a single blip 20 minutes in throws the whole
        run away, so transport errors and the gateway-ish 5xx codes back off
        and retry. A 4xx is a real answer from ES — bad key, bad query — and
        retrying it would just repeat the same mistake slowly, so those still
        exit immediately.
        """
        req = urllib.request.Request(
            f"{self.url}/{index}/_search",
            method="POST",
            data=json.dumps(body).encode(),
            headers={
                "Authorization": f"ApiKey {self.key}",
                "Content-Type": "application/json",
            },
        )
        last_error = ""
        for attempt in range(ES_MAX_ATTEMPTS):
            try:
                with urllib.request.urlopen(req, timeout=120, context=self.ctx) as resp:
                    return json.loads(resp.read())
            except urllib.error.HTTPError as e:
                if e.code not in ES_RETRY_STATUS:
                    sys.exit(f"FATAL: ES search on {index} -> {e.code}: {e.read()[:2000]}")
                last_error = f"HTTP {e.code}"
            except (
                urllib.error.URLError,
                TimeoutError,
                ConnectionError,
                http.client.HTTPException,
            ) as e:
                last_error = f"{type(e).__name__}: {e}"
            if attempt < ES_MAX_ATTEMPTS - 1:
                delay = min(ES_BACKOFF_CAP, 2**attempt)
                print(
                    f"  ES {last_error} on {index}; retry "
                    f"{attempt + 1}/{ES_MAX_ATTEMPTS - 1} in {delay}s",
                    flush=True,
                )
                time.sleep(delay)
        sys.exit(
            f"FATAL: ES search on {index} failed after {ES_MAX_ATTEMPTS} attempts: {last_error}"
        )

    def scan(self, index: str, query: dict, source: list[str], page_size: int = 1000):
        """search_after scan sorted by (created_at, at_uri)."""
        search_after = None
        while True:
            body: dict = {
                "size": page_size,
                "query": query,
                "sort": [{"created_at": "asc"}, {"at_uri": "asc"}],
                "_source": source,
                "track_total_hits": False,
            }
            if search_after:
                body["search_after"] = search_after
            hits = self.search(index, body)["hits"]["hits"]
            if not hits:
                return
            yield from hits
            search_after = hits[-1]["sort"]


def run_prod_es(args: argparse.Namespace, out_dir: Path, dev_users: list[dict]) -> None:
    es = EsClient()
    window_end = (
        parse_iso(args.window_end)
        if args.window_end
        else dt.datetime.now(dt.UTC).replace(minute=0, second=0, microsecond=0)
        - dt.timedelta(hours=2)
    )
    window_start = window_end - dt.timedelta(hours=args.window_hours)
    window_range = {"range": {"created_at": {"gte": iso_z(window_start), "lt": iso_z(window_end)}}}
    print(f"Sampling window {iso_z(window_start)} .. {iso_z(window_end)}")

    # 1. Posts in window (with embeddings), up to --max-posts. A prod-scale
    # window holds millions of posts, so a single sorted scan is both slow and
    # wrong (capping it would keep only the first sliver of the window).
    # Instead, sample every hour bucket independently: half the bucket budget
    # goes to the top posts by like_count (the popularity head), half to an
    # arbitrary slice (the long tail), so coverage spans the whole window.
    source_fields = [
        "at_uri",
        "author_did",
        "content",
        "created_at",
        "like_count",
        "quote_post",
        "topic_scores",
        EMBED_FIELD,
    ]
    hours = max(1, int((window_end - window_start).total_seconds() // 3600))
    per_bucket = max(10, args.max_posts // hours)
    posts_by_uri: dict[str, dict] = {}
    for i in range(hours):
        bucket_start = window_start + dt.timedelta(hours=i)
        bucket_end = min(bucket_start + dt.timedelta(hours=1), window_end)
        bucket_range = {
            "range": {"created_at": {"gte": iso_z(bucket_start), "lt": iso_z(bucket_end)}}
        }
        query = {"bool": {"filter": [bucket_range, {"exists": {"field": EMBED_FIELD}}]}}
        for sort in (
            [{"like_count": "desc"}, {"created_at": "asc"}],
            [{"created_at": "asc"}],
        ):
            resp = es.search(
                "posts",
                {
                    "size": per_bucket // 2,
                    "query": query,
                    "sort": sort,
                    "_source": source_fields,
                    "track_total_hits": False,
                },
            )
            for hit in resp["hits"]["hits"]:
                posts_by_uri[hit["_source"]["at_uri"]] = hit["_source"]
        if (i + 1) % 8 == 0:
            print(f"  ...{i + 1}/{hours} hour buckets, {len(posts_by_uri)} posts")
    print(f"  {len(posts_by_uri)} posts sampled across {hours} hour buckets")

    # 2. Cohort: active likers in the window.
    agg = es.search(
        "likes",
        {
            "size": 0,
            "query": {"bool": {"filter": [window_range]}},
            "aggs": {
                "likers": {
                    "terms": {
                        "field": "author_did",
                        "size": args.max_cohort,
                        "min_doc_count": args.min_cohort_likes,
                    }
                }
            },
        },
    )
    cohort = [b["key"] for b in agg["aggregations"]["likers"]["buckets"]]
    print(f"  cohort: {len(cohort)} likers with >= {args.min_cohort_likes} likes")
    if not cohort:
        sys.exit("FATAL: empty cohort; widen the window or lower --min-cohort-likes")

    # 3. All cohort likes in the window.
    like_fields = ["at_uri", "subject_uri", "author_did", "created_at", "indexed_at"]

    def fetch_likes(dids: list[str], time_range: dict) -> list[dict]:
        out: list[dict] = []
        for i in range(0, len(dids), 64):
            chunk = dids[i : i + 64]
            query = {"bool": {"filter": [time_range, {"terms": {"author_did": chunk}}]}}
            for hit in es.scan("likes", query, like_fields):
                out.append(hit["_source"])
        return out

    raw_likes = fetch_likes(cohort, window_range)
    print(f"  {len(raw_likes)} cohort likes fetched")

    # 3b. Dev-team likes, over a much longer lookback than the sample window.
    # These are ordinary accounts, not the hyper-active likers the cohort
    # aggregation selects for, so a 48-hour slice of one of them is often
    # empty — and an empty history is the whole bug. The api reads user
    # history as "most recent N likes" with no recency filter, so older likes
    # are just as usable, and rebasing shifts them by the same delta as
    # everything else.
    dev_likes: list[dict] = []
    if dev_users:
        dev_start = window_end - dt.timedelta(days=args.dev_user_lookback_days)
        dev_range = {"range": {"created_at": {"gte": iso_z(dev_start), "lt": iso_z(window_end)}}}
        seen_like_uris = {like["at_uri"] for like in raw_likes}
        dev_likes = [
            like
            for like in fetch_likes([user["did"] for user in dev_users], dev_range)
            if like["at_uri"] not in seen_like_uris
        ]
        raw_likes.extend(dev_likes)
        print(
            f"  {len(dev_likes)} dev-team likes fetched over the last "
            f"{args.dev_user_lookback_days} days"
        )

    # 4. Hydrate dangling like targets (liked posts outside the sample). Cap
    # the hydration set, keeping the subjects the cohort liked most — those
    # contribute the most history density per added post.
    missing_counts = Counter(
        like["subject_uri"] for like in raw_likes if like["subject_uri"] not in posts_by_uri
    )
    hydrate_cap = args.max_posts // 2
    # Dev-team likes are one-offs on posts nobody else in the cohort touched,
    # so ranking hydration purely by popularity would cut every one of them at
    # the cap — and a like whose subject isn't hydrated gets dropped in full
    # below. Hydrate theirs first; the popularity ranking fills what's left.
    dev_subjects = [
        uri for uri in {like["subject_uri"] for like in dev_likes} if uri in missing_counts
    ]
    missing = dev_subjects[:hydrate_cap]
    dev_subject_set = set(missing)
    missing += [uri for uri, _ in missing_counts.most_common() if uri not in dev_subject_set][
        : hydrate_cap - len(missing)
    ]
    if len(missing_counts) > len(missing):
        print(f"  capping dangler hydration at {len(missing)} of {len(missing_counts)} subjects")
    hydrated = 0
    for i in range(0, len(missing), 500):
        chunk = missing[i : i + 500]
        query = {
            "bool": {
                "filter": [
                    {"terms": {"at_uri": chunk}},
                    {"exists": {"field": EMBED_FIELD}},
                ]
            }
        }
        for hit in es.scan("posts", query, source_fields):
            doc = hit["_source"]
            posts_by_uri[doc["at_uri"]] = doc
            hydrated += 1
    kept = [like for like in raw_likes if like["subject_uri"] in posts_by_uri]
    print(
        f"  hydrated {hydrated} liked posts from outside the window; "
        f"dropped {len(raw_likes) - len(kept)} dangling likes"
    )

    likes = kept

    # 5. Personas: densest likers among kept likes. Dev accounts are reported
    # separately rather than competing for a persona slot — the probe persona
    # the seed picks should be the densest history available, not whichever of
    # us liked the most posts last month.
    by_liker = Counter(like["author_did"] for like in likes)
    dev_dids = {user["did"] for user in dev_users}
    personas = [
        {"did": did, "likes": count} for did, count in by_liker.most_common() if did not in dev_dids
    ][: args.personas]
    dev_user_rows = summarize_dev_users(dev_users, by_liker) if dev_users else []

    # 6. Convert to fixture rows.
    posts = []
    for doc in posts_by_uri.values():
        created = parse_iso(doc["created_at"])
        embedding = doc["embeddings"]["all_MiniLM_L12_v2"]
        inferences: dict = {"text_embeddings": {EMBED_MODEL: encode_embedding(embedding)}}
        # Reconstruct the upstream post-body analysis that megastream_ingest
        # reads. Older hydrated posts can legitimately have no topic scores.
        if doc.get("topic_scores"):
            inferences["text"] = {"message.commit.record.text": {"topic": doc["topic_scores"]}}
        posts.append(
            {
                "at_uri": doc["at_uri"],
                "did": doc["author_did"],
                "created_at": created,
                "raw_post": build_raw_post(
                    doc["at_uri"],
                    doc["author_did"],
                    doc.get("content") or "",
                    created,
                    doc.get("quote_post") or None,
                ),
                "inferences": json.dumps(inferences),
            }
        )
    like_counts = [
        {
            "at_uri": doc["at_uri"],
            "author_did": doc["author_did"],
            "like_count": int(doc.get("like_count") or 0),
        }
        for doc in posts_by_uri.values()
        if int(doc.get("like_count") or 0) > 0
    ]

    write_fixture_set(
        out_dir,
        "prod-es",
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

"""Both source modes of generate_sample.py; fixture_set_test.py covers the writer they share."""

import argparse
import datetime as dt
import email.message
import gzip
import io
import json
from collections import Counter

import fixture_set as fs
import generate_sample
import pytest
import source_megastream
import source_prod_es
from fixture_testing import _posts


def test_the_command_itself_loads(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["generate_sample.py", "--help"])
    with pytest.raises(SystemExit) as exited:
        generate_sample.main()
    assert exited.value.code == 0
    assert "--source" in capsys.readouterr().out


# --------------------------------------------------------------------------
# ES transport retries
#
# A prod-es run is tens of minutes of requests over a kubectl port-forward,
# which drops connections routinely. These guard that a blip costs a retry
# rather than the whole run.
# --------------------------------------------------------------------------


def _es_client(monkeypatch):
    monkeypatch.setenv("GE_ELASTICSEARCH_URL", "https://localhost:9200")
    monkeypatch.setenv("GE_ELASTICSEARCH_API_KEY", "k")
    return source_prod_es.EsClient()


def test_search_retries_a_dropped_connection_and_succeeds(monkeypatch):
    client = _es_client(monkeypatch)
    monkeypatch.setattr(source_prod_es.time, "sleep", lambda _: None)
    calls = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"hits": {"hits": []}}'

    def fake_urlopen(*_a, **_k):
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionResetError("connection reset by peer")
        return _Resp()

    monkeypatch.setattr(source_prod_es.urllib.request, "urlopen", fake_urlopen)
    assert client.search("posts", {}) == {"hits": {"hits": []}}
    assert len(calls) == 3


def test_search_gives_up_after_max_attempts(monkeypatch):
    client = _es_client(monkeypatch)
    monkeypatch.setattr(source_prod_es.time, "sleep", lambda _: None)

    def always_reset(*_a, **_k):
        raise ConnectionResetError("connection reset by peer")

    monkeypatch.setattr(source_prod_es.urllib.request, "urlopen", always_reset)
    with pytest.raises(SystemExit) as exc:
        client.search("posts", {})
    assert "after" in str(exc.value)


def test_search_does_not_retry_a_client_error(monkeypatch):
    # A 4xx is a real answer (bad key, bad query); retrying repeats the same
    # mistake slowly instead of failing fast.
    client = _es_client(monkeypatch)
    monkeypatch.setattr(source_prod_es.time, "sleep", lambda _: None)
    calls = []

    def unauthorized(*_a, **_k):
        calls.append(1)
        raise source_prod_es.urllib.error.HTTPError(
            "u", 401, "Unauthorized", email.message.Message(), io.BytesIO(b"nope")
        )

    monkeypatch.setattr(source_prod_es.urllib.request, "urlopen", unauthorized)
    with pytest.raises(SystemExit):
        client.search("posts", {})
    assert len(calls) == 1


def test_search_retries_a_gateway_error(monkeypatch):
    client = _es_client(monkeypatch)
    monkeypatch.setattr(source_prod_es.time, "sleep", lambda _: None)
    calls = []

    def bad_gateway(*_a, **_k):
        calls.append(1)
        raise source_prod_es.urllib.error.HTTPError(
            "u", 503, "Unavailable", email.message.Message(), io.BytesIO(b"busy")
        )

    monkeypatch.setattr(source_prod_es.urllib.request, "urlopen", bad_gateway)
    with pytest.raises(SystemExit):
        client.search("posts", {})
    assert len(calls) == source_prod_es.ES_MAX_ATTEMPTS


# --------------------------------------------------------------------------
# dev-team accounts
#
# A fixture whose like graph doesn't contain the team's own DIDs gives an
# empty, unpersonalized feed to anyone who signs into the devenv frontend as
# themselves (internal-tools#22). These cover the two ways that regresses
# quietly: dev likes never being fetched, and dev likes being fetched but
# then discarded because their subjects lost the hydration cap.
# --------------------------------------------------------------------------


# --- prod-es sampling, against a fake cluster -----------------------------

DEV_DID = "did:plc:devuser00000000000000000"
DEV_USERS = [{"handle": "dev.bsky.social", "did": DEV_DID}]
WINDOW_END = dt.datetime(2026, 7, 23, tzinfo=dt.UTC)


def _es_post(uri, created, like_count=0):
    return {
        "at_uri": uri,
        "author_did": "did:plc:author0000000000000000",
        "content": "hello",
        "created_at": fs.iso_z(created),
        "like_count": like_count,
        "embeddings": {"all_MiniLM_L12_v2": [0.1] * 4},
    }


def _es_like(author, subject, created):
    return {
        "at_uri": f"at://{author}/app.bsky.feed.like/{subject.rsplit('/', 1)[-1]}",
        "subject_uri": subject,
        "author_did": author,
        "created_at": fs.iso_z(created),
        "indexed_at": fs.iso_z(created),
    }


def _matches(doc, query):
    for clause in query["bool"]["filter"]:
        if "range" in clause:
            field, bounds = next(iter(clause["range"].items()))
            value = fs.parse_iso(doc[field])
            if value < fs.parse_iso(bounds["gte"]) or value >= fs.parse_iso(bounds["lt"]):
                return False
        elif "exists" in clause:
            if not doc.get("embeddings"):
                return False
        elif "terms" in clause:
            field, values = next(iter(clause["terms"].items()))
            if doc.get(field) not in values:
                return False
        else:
            raise AssertionError(f"unhandled clause {clause}")
    return True


class _FakeEs:
    """Just enough Elasticsearch to run run_prod_es end to end."""

    def __init__(self, posts, likes):
        self.posts, self.likes = posts, likes

    def _docs(self, index):
        return self.posts if index == "posts" else self.likes

    @staticmethod
    def _source(doc, fields):
        # Honor the projection so forgetting a field in the generator is
        # caught, including when hydrating posts outside the sample window.
        roots = {field.split(".")[0] for field in fields}
        return {key: value for key, value in doc.items() if key in roots}

    def search(self, index, body):
        if body.get("size") == 0 and "aggs" in body:
            terms = body["aggs"]["likers"]["terms"]
            counts = Counter(
                like["author_did"] for like in self.likes if _matches(like, body["query"])
            )
            return {
                "aggregations": {
                    "likers": {
                        "buckets": [
                            {"key": did, "doc_count": n}
                            for did, n in counts.most_common(terms["size"])
                            if n >= terms["min_doc_count"]
                        ]
                    }
                }
            }
        hits = [d for d in self._docs(index) if _matches(d, body["query"])]
        return {
            "hits": {
                "hits": [
                    {"_source": self._source(d, body["_source"])} for d in hits[: body["size"]]
                ]
            }
        }

    def scan(self, index, query, source, page_size=1000):
        for doc in self._docs(index):
            if _matches(doc, query):
                yield {"_source": self._source(doc, source)}


def _prod_es_args(**overrides):
    defaults = {
        "window_end": fs.iso_z(WINDOW_END),
        "window_hours": 1,
        # Small enough that the dangler-hydration cap (max_posts // 2) bites,
        # which is where dev-team likes get silently dropped.
        "max_posts": 4,
        "min_cohort_likes": 1,
        "max_cohort": 300,
        "dev_user_lookback_days": 30,
        "personas": 5,
        "seed": 42,
    }
    return argparse.Namespace(**{**defaults, **overrides})


def _fake_cluster():
    """One in-window post, three popular danglers, one old dev-only dangler."""
    in_window = _es_post(
        "at://a/app.bsky.feed.post/inwindow", WINDOW_END - dt.timedelta(minutes=30)
    )
    danglers = [
        _es_post(f"at://a/app.bsky.feed.post/dangler{i}", WINDOW_END - dt.timedelta(days=2))
        for i in range(3)
    ]
    dev_subject = _es_post(
        "at://a/app.bsky.feed.post/devsubject", WINDOW_END - dt.timedelta(days=25)
    )

    likes = []
    for i in range(3):  # cohort likers, most popular dangler first
        liker = f"did:plc:liker{i}0000000000000000000"
        for dangler in danglers[: 3 - i]:
            likes.append(_es_like(liker, dangler["at_uri"], WINDOW_END - dt.timedelta(minutes=10)))
    # The dev account liked one post, 25 days ago — outside the sample window
    # and unpopular, so both the window filter and the cap would lose it.
    likes.append(_es_like(DEV_DID, dev_subject["at_uri"], WINDOW_END - dt.timedelta(days=25)))

    return _FakeEs([in_window, *danglers, dev_subject], likes)


def _run_prod_es(tmp_path, monkeypatch, dev_users, **overrides):
    fake = _fake_cluster()
    monkeypatch.setattr(source_prod_es, "EsClient", lambda: fake)
    source_prod_es.run_prod_es(_prod_es_args(**overrides), tmp_path, dev_users)
    return json.loads((tmp_path / "manifest.json").read_text()), [
        json.loads(line)
        for line in gzip.decompress((tmp_path / "likes.jsonl.gz").read_bytes())
        .decode()
        .splitlines()
    ]


def test_dev_user_history_survives_sampling(tmp_path, monkeypatch):
    manifest, likes = _run_prod_es(tmp_path, monkeypatch, DEV_USERS)

    # The like is older than the sample window and its subject is the least
    # popular dangler — it only survives if dev likes get their own lookback
    # and jump the hydration queue.
    assert [like["author_did"] for like in likes].count(DEV_DID) == 1
    assert manifest["dev_users"] == [{"handle": "dev.bsky.social", "did": DEV_DID, "likes": 1}]


def test_dev_users_do_not_take_persona_slots(tmp_path, monkeypatch):
    # The probe persona should be the densest history in the fixture, not
    # whichever of us liked the most posts last month.
    manifest, _ = _run_prod_es(tmp_path, monkeypatch, DEV_USERS)

    assert DEV_DID not in [persona["did"] for persona in manifest["personas"]]
    assert manifest["personas"]


def test_no_dev_users_leaves_the_sample_untouched(tmp_path, monkeypatch):
    manifest, likes = _run_prod_es(tmp_path, monkeypatch, [])

    assert DEV_DID not in [like["author_did"] for like in likes]
    assert manifest["dev_users"] == []


def test_prod_scores_survive_sampling_hydration_and_sqlite_round_trip(tmp_path, monkeypatch):
    fake = _fake_cluster()
    scores = {"News & Social Concern": 0.8, "Other": 0.0, "Sports": 1.0}
    fake.posts[0]["topic_scores"] = scores
    fake.posts[-1]["topic_scores"] = {"News & Social Concern": 0.25}
    monkeypatch.setattr(source_prod_es, "EsClient", lambda: fake)

    source_prod_es.run_prod_es(_prod_es_args(), tmp_path, DEV_USERS)
    rows = source_megastream.read_megastream_posts(tmp_path)
    inferences = {row["at_uri"]: json.loads(row["inferences"]) for row in rows}
    assert inferences[fake.posts[0]["at_uri"]]["text"] == {
        "message.commit.record.text": {"topic": scores}
    }
    assert inferences[fake.posts[-1]["at_uri"]]["text"] == {
        "message.commit.record.text": {"topic": {"News & Social Concern": 0.25}}
    }
    assert "text" not in inferences[fake.posts[1]["at_uri"]]
    assert all(fs.EMBED_MODEL in inf["text_embeddings"] for inf in inferences.values())


# --- megastream-files mode ------------------------------------------------


def test_megastream_mode_gives_dev_users_a_synthesized_history(tmp_path, monkeypatch):
    # The offline path invents its whole like graph, so dev accounts get an
    # invented history too — logging in as yourself has to work here as well.
    monkeypatch.setattr(source_megastream, "read_megastream_posts", lambda _: _posts(20))
    args = argparse.Namespace(
        input=str(tmp_path),
        window_hours=48,
        cohort=3,
        min_likes=2,
        max_likes=4,
        seed=1,
        personas=5,
    )

    source_megastream.run_megastream_files(args, tmp_path, DEV_USERS)

    manifest = json.loads((tmp_path / "manifest.json").read_text())
    (dev_row,) = manifest["dev_users"]
    assert dev_row["did"] == DEV_DID
    assert dev_row["likes"] >= args.min_likes
    assert DEV_DID not in [persona["did"] for persona in manifest["personas"]]


@pytest.mark.parametrize("source", ["prod-es", "megastream-files"])
def test_source_modes_generate_matching_da_scores_with_custom_seed(tmp_path, monkeypatch, source):
    output = tmp_path / "output"
    seed = 73
    if source == "prod-es":
        _run_prod_es(output, monkeypatch, DEV_USERS, seed=seed)
    else:
        input_dir = tmp_path / "input"
        input_dir.mkdir()
        fs.write_megastream_chunks(input_dir, _posts(20))
        source_megastream.run_megastream_files(
            argparse.Namespace(
                input=str(input_dir),
                window_hours=48,
                cohort=3,
                min_likes=2,
                max_likes=4,
                seed=seed,
                personas=5,
            ),
            output,
            DEV_USERS,
        )

    # This includes hydrated old posts in prod mode and the compressed
    # timestamps in offline mode, not just the source's original window.
    # ES ingestion normalizes record.createdAt to UTC with second precision.
    posts = source_megastream.read_megastream_posts(output)
    with gzip.open(output / "da_post_scores.jsonl.gz", "rt") as stream:
        scores = [json.loads(line) for line in stream]
    assert len(scores) == len(posts)
    assert {row["post_uri"]: row["created_at"] for row in scores} == {
        post["at_uri"]: fs.iso_z(post["created_at"].replace(microsecond=0)) for post in posts
    }
    assert all(0 <= row["score"] <= 1 for row in scores)
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["diverse_approval"]["seed"] == seed
    assert manifest["diverse_approval"]["count"] == len(posts)

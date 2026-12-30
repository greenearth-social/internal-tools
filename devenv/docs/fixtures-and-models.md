# Fixtures and models

## Fixtures

Normally you don't generate a fixture — `devctl fetch-fixture` downloads the
published one (a real ~130k-post prod sample) from this repo's GitHub
Releases and unpacks it into `fixtures/data/`. It's a plain HTTPS download
from a public repo: no GitHub account, no auth, no extra tooling.

Fixtures ride as release assets rather than being committed: they're large
compressed binaries that get regenerated periodically, and git can't delta
them, so each generation would add ~170 MB to every clone forever. Releases
can be deleted when they go stale; git history can't.

A seeded environment keeps working indefinitely no matter how old the release
is — seeding rebases every timestamp so the window always ends an hour before
now ([Seeding and time rebasing](../README.md#seeding-and-time-rebasing)).
Replace the published fixture when its *content* gets stale enough to matter.

### Identities in the fixture are real

Posts, post authors, and liker DIDs are all kept exactly as they appear in the
source data. Personas are therefore real accounts: their handles resolve,
their follow graphs exist, and you can look any fixture DID up against the
Bluesky API.

An earlier version pseudonymized liker DIDs, but that isn't necessary since
complete ATProto archives exist elsewhere already.

### The dev team is in the fixture

A fixture's like graph is sampled from whoever was most active on Bluesky
during the captured window, which is never us — so signing into the frontend
as *yourself* (real Bluesky auth, via `devctl bsky up`) used to land on a user
the fixture had never heard of, and the feed came back empty.

The team's own accounts are listed in the api repo, in
`api/src/app/internal_users.json`. It is the one list of team accounts: the api
also uses it to target feature flags at the team. The generator reads it from
the api checkout next to internal-tools.
Generation pulls each one's real like history into the sample, over a 30-day
lookback rather than the 48-hour sample window, because ordinary accounts
don't like enough in two days to feed the user tower. The manifest's
`dev_users` block records how many likes each account contributed, so
"my feed is empty" has an answer you can look up.

To add someone, add an entry with their DID to that file in an api PR (its note
says how to resolve a handle), then regenerate the fixture.
Accounts with no likes in the lookback get a warning at generation time; the
fix for those is to go like some posts, not to change the generator.
`--no-dev-users` opts out entirely.

### Generating your own

`fixtures/generate_sample.py` is the committed, parameterized generator — what
makes a good sample is encoded in it (contiguous window, cohort-densified
likes, hydrated danglers, dev personas, dev-team accounts; see its docstring).
`--source prod-es`
samples a real cluster through a port-forward; `--source megastream-files`
builds from megastream archives with a synthesized like graph, no credentials
needed. Output goes to `fixtures/data/` (gitignored).

The full procedure — generating, sanity-checking, and publishing a fixture
for the team — is in [runbooks.md](runbooks.md).

### BridgEU social graph

BridgEU's Diverse Approval (DA) pipeline fits communities on the follow graph
and scores posts by which communities liked them, so the fixture also carries
a graph over its own posts: `graph_actors.jsonl.gz`, `graph_follows.jsonl.gz`
and `graph_likes.jsonl.gz`, recorded in the manifest's `graph` block. `devctl
seed` loads it and runs the real pipeline on it (see [the DA
pipeline](bridgeu.md#bridgeu-diverse-approval-pipeline)).

By default it comes from **prod BridgEU's graph database**: every live like on
the fixture's posts in the fixture window (from far more likers than the ES
cohort, capped at `--max-likers`, 20,000 most active by default; the cohort and
dev users always stay), and the follows among those likers and the posts'
authors. That needs a read-only URL for it in `--graph-url` or
`GE_GRAPH_DATABASE_URL`, and `psql` on your PATH; `generate_sample.py` checks
for the URL before its long ES run. The graph only has likes since its
ingester started (2026-11-15), so a fixture window before that has no graph
likes to find.

**No prod graph access?** `--graph-source synthetic` plants communities
instead (`--communities`, default 8) over the fixture's post authors, the
cohort and `--synthetic-likers` invented accounts (default 3,000): follows
mostly within a community, likes mostly on posts by the liker's community. The
fit at seed time should recover roughly that structure. `--source
megastream-files` always uses it. Note that the published fixture already
carries the real graph, so you only need this when generating one yourself.

To add or replace the graph of an existing fixture, run from `devenv/`:

```bash
python3 fixtures/generate_graph.py fixtures/data --graph-url "$GE_GRAPH_DATABASE_URL"
python3 fixtures/generate_graph.py fixtures/data --source synthetic --seed 42
```

### Synthetic Diverse Approval scores

Both source modes also write `da_post_scores.jsonl.gz`: one row per unique
fixture post, with `post_uri`, a random `score` between 0 and 1, and the post's
original `created_at`, normalized to UTC seconds as ES ingestion does.
These scores are synthetic test data, not calculated
from the social graph. Seeding uses them only for a fixture without a graph. The same posts and `--seed` produce the same scores;
the default seed is 42. The manifest's `diverse_approval` block records the
source, seed, filename, and count.

To add or regenerate scores for an existing downloaded fixture without
fetching posts again, run from `devenv/`:

```bash
python3 fixtures/generate_da_scores.py fixtures/data --seed 42
```

The sidecar is included automatically when the fixture directory is published
and fetched through the existing archive. Fetching replaces `fixtures/data/`,
so local scores are replaced by the downloaded bundle too.

With `bridg-eu` checked out and a fixture that has no graph, `./devctl seed`
loads these scores into the local Postgres database. It shifts `created_at` by the same delta as the
Elasticsearch posts, leaving URIs and scores unchanged.

## Models

The environment runs the real `inference-service` from your checkout, serving
the same trained towers prod serves, on CPU. There's no separate mode to turn
on and nothing to opt into: `devctl setup` downloads the models and `devctl up`
starts the service.

It costs about 465MB of RAM and an 893MB venv volume. It does not cost you
speed — the post tower embeds ~6,000 posts/sec, so seeding is no slower than
with a fake, and ranking adds ~90ms to a ~700ms feed request.

### Model and fixture have to agree

`megastream_ingest` computes each post's `ge_post_embedding` by calling the
inference service at seed time, and the api's `two_tower` generator runs kNN
over that field *filtered by the model UUID that produced it*. Change the
post tower and the seeded embeddings no longer match: the feed comes back thin
rather than wrong, which is the safe failure but an easy one to misread. **A
post-tower change needs a re-seed.** A compatible ranker-only change does not.

`devctl` also compares the model bundle's `manifest.json` against the fixture's
before `up` and `seed`, and refuses to run if the content encoder or its
dimensions differ. Embeddings of the same width from different encoders
multiply together perfectly well and produce confident nonsense, so that one is
worth failing loudly over.

### Where the models come from

`devctl fetch-models` (run for you by `devctl setup`) downloads a GitHub
release — the same public channel the fixtures use, for the same reason: a
fresh clone should need no Google account. The bundle lands in `models/data/`
(gitignored) and holds both TorchScript towers, the ranker, the author-index
maps, and serving manifests rewritten to local paths. inference-service then
loads plain files: no GCS, no ClearML, no network.

Unlike the fixture, the model release is **pinned** — `MODELS_TAG` in
[`devctlib/assets.py`](../devctlib/assets.py),
overridable with `GE_DEV_MODELS_TAG`. The tag names the two training runs it
holds (`models-<two-tower>-<ranker>`), so it says what's in it and re-publishing
the same artifacts is idempotent.

Maintainers publish a new bundle with `models/publish_models.sh` and move the
pin — the procedure, including the `max_history_len` check that fails silently
when skipped, is in [runbooks.md](runbooks.md).

### Select a local ranker from GCS

Use a specific training-run directory or its serving-manifest URI:

```bash
./devctl use-ranker "gs://bucket/Engagement Prediction/train_bst-ranker.<task-id>"
./devctl use-ranker "gs://bucket/path/to/run/artifacts/ranker_serving_manifest/ranker_serving_manifest.json"
```

This needs `gcloud` authenticated with read access to the artifacts. It downloads
the TorchScript ranker and matching author map, rewrites paths for the container,
and selects the model for this instance. It works before the dev environment has
ever started and never calls Docker, starts a service, or restarts one. Bucket-wide
selection is not supported; provide the exact run or manifest.

The next `./devctl up` uses the selected model for local inference. If inference
is already running, it keeps serving its loaded model until you explicitly run
`./devctl restart inference`. Loading the weights and checking predictions still
require a running inference service; preparation checks the published metadata.
With `--live inference`, the selection is saved for later local use and does not
change the deployed service.

The run must include `bst_model_config/model_config.json`, from which the command
reads `max_history_len` and checks the content encoder, dimensions, and supported
ranker features. Selection fails if the configuration is missing or the history
length is missing or is not a positive integer, leaving the previous selection
unchanged.

The override and downloaded artifacts live under the instance's gitignored
`.runtime/` directory (`.runtime.<name>/` with `--name`). They survive
`fetch-models`; the bundle's two towers stay selected. Compatibility is checked
again before `up`, `seed`, and `restart inference`, including when the bundle or
fixture was downloaded after selecting the ranker. `nuke` removes the override
with the instance's other runtime state. To return to the ranker configured by
the downloaded bundle:

```bash
./devctl use-ranker --reset
```

Reset also only updates the selection; apply it on the next start or explicit
restart. Previously downloaded rankers remain on disk so running containers keep
their mounted files.

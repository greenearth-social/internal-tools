# Green Earth dev environment

A cohesive, agent-friendly local development environment for the Green Earth
serving stack ([api#268](https://github.com/greenearth-social/api/issues/268)).
One Docker Compose project runs Elasticsearch, the Firebase emulators, the api,
the frontend, and the real inference-service over the real trained models,
seeded with representative Bluesky data — no GCP, Firebase, or production
credentials required. Feeds come back in the order the model would actually put
them ([Models](#models)).

Code stays on your host filesystem: the sibling `api` and `ingex` checkouts are
bind-mounted into containers, so you edit with your normal editor and commit
with your normal git, while everything executes inside containers.

When [bridg-eu](https://github.com/eurosky-social/bridg-eu) is checked out
alongside them, the same project also runs the BridgEU services, walled off
from everything except the api — see [BridgEU](#bridgeu).

## Prerequisites

- Docker (with Compose v2)
- Python 3.13+ for `devctl` itself (see [Working on devctl](#working-on-devctl))
- The sibling repos checked out next to this one (`devctl` verifies this):

```text
<parent>/
  api/               required
  ingex/             required (index templates + megastream_ingest)
  inference-service/ required (serves the trained models)
  internal-tools/    this repo
  frontend/          required
```

If your layout differs, set `GE_DEV_REPO_ROOT=<parent>` in
`devenv/devenv.local.env`. A single instance can also mount a different
working copy with `up --repo-root <dir>` — see
[Running more than one environment](#running-more-than-one-environment).

`devenv.local.env` is the gitignored file for all local overrides (ports, live
services, bsky serving, …); copy
[`devenv.local.env.example`](devenv.local.env.example) to start, or run
`./devctl help` for the shortlist. It can contain credentials, so keep it
private to your user (`chmod 600 devenv.local.env`).

**New here?** [docs/onboarding.md](docs/onboarding.md) is the full
walkthrough, from clone to a ranked feed. The rest of the docs directory:
[troubleshooting](docs/troubleshooting.md) (symptoms → fixes),
[runbooks](docs/runbooks.md) (regenerating fixtures and models),
[remote](docs/remote.md) (running this on another machine), and
[agents](docs/agents.md) (using it as a coding-agent sandbox).

## Quick start

```bash
cd internal-tools/devenv
./devctl bootstrap       # setup + fetch fixture + up + seed, resumable
./devctl feed
```

Bootstrap runs the whole first-time sequence — image builds, the pinned
models (~33MB), the published data sample (~170MB), start, seed. Budget
20–30 minutes, most of it the seed. The individual steps are also commands
(`setup`, `fetch-fixture`, `up`, `seed`) when you want just one; after
setup, everything but the downloads works offline.

`devctl feed <feed>` shows a feed in the terminal: it requests
`getFeedSkeleton` from the local api as the seeded dev persona, hydrates each
post from this environment's Elasticsearch (no AppView call, so it works
entirely against fixture data), and prints author, timestamp, like count, text,
and per-post pipeline detail (which generator retrieved it, its rank and ranker
score). Defaults to `your-feed` and the seeded persona.

```bash
./devctl feed                            # the seeded persona's your-feed
./devctl feed your-feed --user did:plc:… # a different feed as a chosen persona
./devctl feed random --limit 50 --pages 2  # page through more of the feed
./devctl feed --json                     # the raw getFeedSkeleton response
```

The persona defaults to the fixture manifest's DID (via `.runtime/probe.env`)
and the request is a development session (see below), so the api runs the full
signed-in path and records a snapshot. The viewer is a read-only client — it
never posts, likes, or writes anything. `--no-pipeline` skips the snapshot
lookup and shows the feed as a plain client would.

Other commands: `devctl status`, `devctl doctor` (check everything, name
the fix — run it first when the environment misbehaves), `devctl logs
[service]` (add `-t` to follow), `devctl es <path>` (query Elasticsearch),
`devctl exec <service> <cmd>` (run something inside a container), `devctl
restart <service>`, `devctl down` (stop, keep data), `devctl nuke` (delete
everything). Data is disposable by design — when in doubt, `nuke` and
re-`seed`.

## Running commands inside the environment

Dependencies are installed in containers, not on your host — there is no
`node_modules`, no `.venv` and no Go toolchain in your checkouts. Everything
runs through `devctl`.

`devctl test` runs a repo's test suite with the right runner, or all of them
with no argument:

```bash
./devctl test               # api, inference, ingex, frontend, bridgeu, bridgeu-da
./devctl test api           # one repo
./devctl test ingex         # Go tests, in a throwaway container — no stack needed
```

`api`, `inference`, `frontend` and `bridgeu` run in the live containers (so the
stack has to be up); `ingex` gets an ephemeral Go container over the same bind-mounted
source the ingest uses. It exits nonzero and names the suite if anything fails.

For anything finer — a single file, a `-k` filter, a linter, a one-off script —
`devctl exec` runs any command inside a service, with the right interpreter and
environment already in place:

```bash
./devctl exec api pipenv run pytest src/app/lib/firestore_test.py -v
./devctl exec api pipenv run ruff check .
./devctl exec frontend npm run typecheck
./devctl es /posts/_count
```

This is the point of having one wrapper: a coding agent's sandbox can allow
`devctl` and get all of the above, rather than being granted `docker`,
`pipenv`, `npm` and `go` separately.

### Pointing a coding agent at this

This is the point of having one wrapper: a sandbox that allows `devctl` gets
tests, execs, logs, feeds, and diagnosis without being granted `docker`,
`pipenv`, `npm` and `go` separately — and everything that could touch a
deployed system is enforced read-only in code. **[docs/agents.md](docs/agents.md)**
covers the sandbox recipe, what an unattended agent can and can't damage, and
running one instance per agent. The skill at
`internal-tools/.claude/skills/devenv/` teaches the working loop; Claude Code
finds it automatically in this repo or the parent directory, or via
`claude --add-dir ../internal-tools` from a sibling repo.

### Editing code

Source is bind-mounted, so edits are visible inside the containers
immediately. What isn't automatic is restarting the process:

```bash
./devctl restart api        # after an api change
./devctl up --watch         # or run api + inference under --reload instead
```

Reload is off by default. Under `--watch` a save mid-request restarts the
service underneath it, and for inference each reload re-loads the TorchScript
towers and fails readiness while it does — which is disruptive when an agent is
editing and running requests in the same loop. The frontend always hot-reloads
(Vite). The Go ingest services run under `go run`, so they recompile whenever
they're restarted.

`devctl restart` recreates the container rather than just restarting the
process, so it picks up changed configuration too — a re-minted ES key, a
different `--live` target.

### Pulling the latest across every repo

At the start of a task you usually want all the sibling checkouts current.
`devctl pull` fetches and fast-forwards each of them in one go:

```bash
./devctl pull                       # the repos under the default root
./devctl pull --repo-root ../wt-x   # a different working copy (e.g. a worktree)
```

It only ever fast-forwards — a repo it can't (uncommitted changes, a diverged
branch, no upstream) is reported and skipped, never merged or rebased, so one
repo's state can't block the rest. After the table it calls out every repo
sitting on a branch other than `main`, which is the usual "oh, that's why" at
the start of a task. `--repo-root` (or `GE_DEV_REPO_ROOT`) points it at any
checkout, so it works the same for a worktree a named instance mounts.

## Running more than one environment

`--name` gives you a second environment: its own containers, volumes, minted
keys and published ports. Two agents (or two branches) can run at once without
either noticing the other.

```bash
./devctl up --name featurework      # first use allocates a free port block
./devctl --name featurework exec api pipenv run pytest
./devctl ports --name featurework   # what it got
./devctl ls                         # every instance, and whether it's running
./devctl nuke --name featurework    # destroys only this one
```

`--name` works on every command and defaults to `dev`, which is the environment
the rest of this README describes — on the documented ports, with no offset.
Named instances take the next free block of ports: the first gets `+10` (api
8310, frontend 3010, Elasticsearch 9211), the second `+20`, and so on. The
allocation is made once and remembered in the instance's runtime directory, so
an instance's ports don't move between restarts.

### Each instance can mount its own working copy

By default every instance bind-mounts the same sibling checkouts. That's fine
for one task at a time, but the point of instances is parallel work — and
parallel work wants parallel code. `up --repo-root <dir>` points an instance at
a different directory of checkouts (a second clone, or git worktrees — see the
recipe in [docs/agents.md](docs/agents.md)):

```bash
./devctl up --name agent1 --repo-root ~/src/ge-agent1
```

The choice is remembered per instance, exactly like the `--live` and
`--dedicated-es` choices: every later command (`exec`, `test`, `nuke`) acts on
the recorded working copy, a later bare `up` recreates against it rather than
reverting to the default, and `devctl ls` shows which instance mounts what.
Pass `--repo-root` again to move an instance; `nuke` forgets it.

### A named instance shares `dev`'s Elasticsearch

Elasticsearch is the expensive part — ~1.9GB of an instance's ~3GB, and an hour
to seed. So a named instance doesn't run one. It reads the `dev` instance's
cluster, which makes it cost about a gigabyte, start in ~90 seconds with no
seed, and immediately see the same data. `devctl status`, `devctl es` and
`devctl feed` on the named instance all report against `dev`'s cluster; it even
borrows `dev`'s seeded persona, since it's serving `dev`'s data.

The catch is that a sharer is **read-only** against that data — enforced, the
same way live mode is. `devctl seed`, `devctl up --with-ingest`, and anything
else that would write refuse from a named instance and point you at `dev`:

```bash
./devctl up --name featurework      # ~90s, no ES, reads dev's data
./devctl --name featurework feed    # works immediately
./devctl seed                       # (re)seed the shared data on dev
```

This requires `dev` to be up and seeded — it owns the cluster. `devctl nuke`
and `devctl down` on `dev` warn (nuke refuses) while any sharer still exists,
so you don't pull the data out from under them.

### When you need your own cluster

`--dedicated-es` gives a named instance its own Elasticsearch, which is the
point only when you're changing seeding or the index setup itself — a sharer
can't exercise that. It then behaves like a fully independent environment: its
own empty cluster to seed.

```bash
./devctl up --name schematest --dedicated-es
./devctl --name schematest seed     # ~an hour; its own data, isolated
```

Now you're paying for a second Elasticsearch. Measured with `docker stats`, a
dedicated instance holds ~3GB (ES ~1.9GB of it), so two want ~6GB steady and
more during a seed. Docker's default allocation on macOS (~8GB) isn't enough:
the symptom is one instance's ES being OOM-killed (exit 137) mid-seed, which
looks like the environment breaking rather than a memory limit. `devctl up`
warns when the number of *cluster-bearing* instances outruns the memory Docker
reports (sharers don't count), and `devctl status` names any container the
kernel killed. To actually run two clusters, give Docker ~12GB (Docker Desktop
→ Settings → Resources) or set `GE_DEV_ES_HEAP=512m` in `devenv.local.env`.

### What's shared, and why

- **The `dev` cluster**, by default (above).
- **Fixtures and models** — downloaded once, read-only, identical for everyone.
- **The Go module and build caches** (`ge-dev-gomod`, `ge-dev-gocache`, ~2GB
  together). Content-addressed and safe for concurrent use, so sharing them
  saves a dedicated instance a full module download before it can seed. They're
  declared external, which means `devctl nuke --name x` leaves them alone.
- **The frontend checkout, between instances on the same repo root**:
  `functions/lib` is compiled into it by whichever instance starts. Instances
  with their own `--repo-root` don't share it. `node_modules` is a per-instance
  volume, and the derived Firebase config is named per instance
  (`firebase.devenv.<name>.json`) so one instance's `down` can't delete
  another's.

Everything else — data volumes, minted keys, seeded personas, ports — is per
instance.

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
now (see below). Replace the published fixture when its *content* gets stale
enough to matter.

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
as *yourself* (real Bluesky auth, via `devctl tunnel`) used to land on a user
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
for the team — is in [docs/runbooks.md](docs/runbooks.md).

### BridgEU social graph

BridgEU's Diverse Approval (DA) pipeline fits communities on the follow graph
and scores posts by which communities liked them, so the fixture also carries
a graph over its own posts: `graph_actors.jsonl.gz`, `graph_follows.jsonl.gz`
and `graph_likes.jsonl.gz`, recorded in the manifest's `graph` block. `devctl
seed` loads it and runs the real pipeline on it (see [the DA
pipeline](#bridgeu-diverse-approval-pipeline)).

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

With `bridg-eu` checked out, `./devctl seed` loads these scores into the local
Postgres database. It shifts `created_at` by the same delta as the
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
[`devctlib/assets.py`](devctlib/assets.py),
overridable with `GE_DEV_MODELS_TAG`. The tag names the two training runs it
holds (`models-<two-tower>-<ranker>`), so it says what's in it and re-publishing
the same artifacts is idempotent.

Maintainers publish a new bundle with `models/publish_models.sh` and move the
pin — the procedure, including the `max_history_len` check that fails silently
when skipped, is in [docs/runbooks.md](docs/runbooks.md).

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

## Live ingestion (optional)

`devctl up --with-ingest` keeps the local indexes moving with real Bluesky
data, using the same two binaries as prod:

| | Source | Writes | Credentials |
| --- | --- | --- | --- |
| `megastream_ingest` | Megastream archives (S3) | posts | S3 key required |
| `jetstream_ingest` | Jetstream firehose | likes | none — public |

Both are off by default: they're the only parts of this environment that need
the internet and never finish. `--with-megastream` and `--with-jetstream` start
one half each, which is worth doing when you're debugging that binary — but for
anything else you want both, since likes arriving for posts the index will
never hold aren't much use, and posts without likes leave the like graph
frozen. `devctl up` warns when only one is running.

Posts are embedded on the way in by the same inference service the seed uses,
so anything arriving live is immediately reachable by the `two_tower`
generator's kNN query.

Megastream needs credentials for the archive bucket, in `devenv.local.env`:

```bash
GE_AWS_S3_ACCESS_KEY=<key>
GE_AWS_S3_SECRET_KEY=<secret>
```

Everything else about the bucket is defaulted to what prod reads. `devctl`
checks for these before starting anything, because without them the container
just fails validation and restarts, which looks like a broken environment
rather than a missing setting.

Live ingestion keeps its own cursor, separate from the seed's, so re-seeding
doesn't rewind it and it doesn't make the next re-seed skip the fixture. The
indexes grow for as long as it runs; `devctl nuke` resets everything.

## Live services

Three dependencies can be pointed at deployed instances instead of the local
ones, individually, for when a local stand-in can't reproduce what you're
chasing:

```bash
./devctl up --live perspective              # real Perspective API
./devctl up --live inference                # deployed inference-service
./devctl up --live es,inference             # several at once
./devctl up --live inference --live-env prod
./devctl up --live mysky --live-env prod    # BridgEU calls the prod mysky api
```

`--live-env` picks stage (default) or prod; `devctl` knows the endpoints, so
you don't have to. Each service needs its key in `devenv.local.env`
(gitignored):

| `--live` | Key | Notes |
| --- | --- | --- |
| `es` | `GE_DEV_ES_API_KEY` | must be read-only; this is enforced |
| `inference` | `GE_DEV_INFERENCE_API_KEY` | |
| `perspective` | `GE_PERSPECTIVE_API_KEY` | real quota, be careful |
| `mysky` | `GE_DEV_MYSKY_API_KEY` | for `bridgeu-api`, see [BridgEU](#bridgeu); prod only unless `GE_DEV_BRIDGEU_MYSKY_API_URL` is set |

`devctl up` checks each one is reachable and the key works before starting
anything, so a bad key fails immediately instead of becoming a 500 in a
container log. Set `GE_DEV_LIVE=inference` in `devenv.local.env` to make a
choice stick without passing `--live` every time; otherwise a bare `devctl up`
always returns to all-local.

To enable the two-tower average-embedding prior, set
`GE_DEV_AVERAGE_USER_EMBEDDING_URI` in `devenv.local.env` to an exact normalized
version-1 artifact. A file inside the mounted API checkout is available at
`/app/<relative path>`, for example
`/app/outputs/average_user_embeddings/average_user_embedding_<run_id>.json`.
Run `./devctl restart api` after changing it. Local files need no cloud credentials;
the API loads once at startup, and an unavailable prior falls back to actual user
embeddings (or no candidates when there is no usable history).

### What live mode will not do

Nothing here writes to a deployed backend, and a few things enforce that
rather than relying on it:

- **The live ES key has to be read-only.** `devctl` asks the cluster what the
  key can do (`_has_privileges`) and refuses to start if it can write. Prod
  publishes a read-only key for exactly this — the same one the deployed api
  reads with — and pasting the read-write one instead is an easy mistake with
  no symptom, since reading works identically either way. Override with
  `GE_DEV_ALLOW_ES_WRITE_KEY=1` if you genuinely mean it.
- **Seeding and ingestion are always local.** `devctl seed`,
  `megastream-ingest` and `jetstream-ingest` address the local cluster by
  container name and never read `GE_DEV_ES_URL`, so there's no combination of
  flags that points them at a deployed one. With `--live es`, `seed` says so
  out loud: the data it loads won't appear in feeds, because the api is
  reading somewhere else.
- **Firestore is always the emulator.** The api writes user state there, and
  there is no flag that changes it.

### Elasticsearch needs a tunnel

The cluster sits behind an internal load balancer, so `--live es` reaches it
through a port-forward. Run one in its own terminal:

```bash
./devctl tunnel stage     # or: prod
```

The command uses `gcloud` to select that environment's
`greenearth-<env>-cluster` before starting `kubectl`; it does not depend on the
context that was selected when you opened the terminal.

It reconnects on its own — `kubectl port-forward` drops connections routinely,
and a silently dead tunnel looks like a broken environment.

**Seeding always writes to the local cluster**, never to a live one: the seed
services address Elasticsearch directly and ignore the live setting. So with
`--live es` the data you seed is not the data the api reads, and `devctl
status` counts the local cluster. `devctl seed` says so when it notices.

### Live inference and your seeded embeddings

A deployed service serves whatever models it was deployed with, while your
seeded posts were embedded by whatever ran at seed time. If those disagree the
`two_tower` generator returns little or nothing, because it filters kNN by the
model UUID that produced the field. Re-seeding while pointed at the live
service keeps them consistent — but that sends every post in the fixture
through it.

**Bluesky OAuth** is covered separately under "Working on real Bluesky auth" —
it needs a public tunnel, not just a key.

## Seeding and time rebasing

`devctl seed` wipes the previous seed, then runs these one-shot steps:

1. **seed-rebase** — copies fixtures into `.runtime/seed/` with every
   timestamp shifted forward by one uniform delta so the capture window ends
   an hour before now. Code anchored to `now` (recency windows, popularity
   decay) sees a full window of data; relative structure (inter-post spacing,
   like-after-post ordering) is preserved exactly.
2. **seed-megastream** — runs the real `megastream_ingest` binary from your
   `ingex` checkout (`go run`, byte-identical code path to prod) against the
   rebased fixtures. Post-tower embeddings come from whichever inference
   service is running, which is why switching between them needs a re-seed.
3. **seed-likes** — bulk-loads likes (prod document identity: `_id=at_uri`,
   routing=`author_did`) and applies per-post `like_count`, which the
   popularity generator ranks on.
4. **seed-quality** — runs ingex's `backfill_quality_index` to copy eligible
   posts and their tower vectors into `posts-quality-*`. It uses ingex's
   quality threshold and retention defaults (currently 10 likes and 14 days).
   The seed then publishes and refreshes `posts_recent_quality`, the alias
   searched by two-tower retrieval. An empty, mapped quality index keeps this
   alias queryable even when no seeded posts qualify.
5. **BridgEU** — when the `bridg-eu` checkout is present, reapplies its
   schemas, then, for a fixture with a graph, loads the rebased graph into
   `graph.*` and runs the DA pipeline's `snapshot`, `fit` and `score` jobs,
   which replace `da_post_scores` (see [the DA
   pipeline](#bridgeu-diverse-approval-pipeline)). For a fixture without a
   graph it empties `graph.*` and **bridgeu-seed-da-scores** replaces
   `da_post_scores` with the rebased synthetic `da_post_scores.jsonl.gz`
   instead, using the API's Python dev runner and psycopg dependency. Either
   way the connection targets this instance's local Postgres, including in
   live mode.

Fixture personas are also written to the Firestore emulator after rebasing.
DA replacement is transactional: malformed rows, duplicate URIs, or a count
mismatch roll back that load and preserve the previous scores. An older
fixture with neither a DA file nor DA manifest metadata clears the DA table
with a notice, so stale candidates don't refer to the previous ES fixture.
A fixture that declares DA scores but is missing its file fails instead.
Other Postgres tables are untouched. The whole ES/Firestore/Postgres seed
pipeline is not a single transaction; fix a failed step and rerun `devctl seed`.

A seeded window drifts stale as real time moves on: the api's recency windows
are anchored to *now* (popularity looks back 24h), so from about a day after a
seed, recency-anchored feeds go empty — expected, not a fault. `devctl
status`, `devctl feed` and `devctl doctor` all warn once the seed is old
enough for this; the fix is just `devctl seed` again.

## How ES mirrors prod

`es-init` reads the *same* index-template ConfigMaps prod uses (from
`ingex/index/deploy/k8s/base/templates/`), applies them with dev-sized
settings (1 shard, 0 replicas), creates the bootstrap indexes/aliases, and
mints two ES API keys mirroring prod's split: read-only for the api,
read-write for ingest/seed (written to `.runtime/es_key_*.env`). The api
authenticates to ES exactly as it does in prod.

## The frontend and Firebase

`devctl up` runs the frontend's Vite dev server and the Firebase emulator suite
(Firestore, Auth, Functions). The emulators are started **from the frontend
checkout**, so the rules and function code under test are the ones that repo
deploys — the api repo's Firebase config is being retired
([frontend#42](https://github.com/greenearth-social/frontend/issues/42)) and
isn't used here.

Two adaptations are made at startup, both in `firebase/`:

- **A derived emulator config.** The frontend declares `firestore` as an array
  of named databases for deployment. The Firestore emulator doesn't support
  multiple databases and silently ignores that shape — it logs "Did not find a
  Cloud Firestore rules file" and then *allows all reads and writes*. So
  `firebase/derive-config.mjs` collapses it to the single database the
  emulator supports, still pointing at the frontend's own `firestore.rules`.
  The result is written to `frontend/firebase.devenv.json` (the CLI insists
  referenced paths sit beside the config), regenerated on every start and
  removed by `devctl down`/`nuke`.
- **Port bridging.** The emulators bind loopback inside their container, which
  Docker can't publish. socat re-exposes the service ports. The Emulator UI is
  exposed through a small proxy which rewrites `/api/config`, because the UI
  runs in your browser and must receive a named instance's allocated host ports
  (for example Firestore `8090`, not its container port `8080`).

Firestore rules are genuinely enforced here (an unauthenticated read gets a
403), unlike the bare emulator this replaced, which allowed everything.
Indices are **not** applied: they haven't moved out of the api repo yet, so a
query needing a composite index can still pass locally and fail deployed.

### Signing in

Enter a Bluesky handle and click **Continue**. It works with no credentials:
the `dev-auth` service resolves the handle through Bluesky's public AppView and
logs the frontend in as the resulting `did:plc` identity. Accounts that resolve
to another DID method are not supported by the local api.

Real sign-in starts a Bluesky OAuth handshake in the `authBluesky` Cloud
Function, which needs private keys this environment deliberately doesn't
carry — so the button would otherwise fail, which is the first thing a new
engineer is likely to try. The `dev-auth` service sits where the Functions
emulator does and answers that one call with the app's own
`#/auth/finish?token=...` route (the same place the real OAuth callback sends
the browser). Fetch-based sign-in receives the route as a JSON `redirectUrl`;
ordinary browser navigation receives a redirect. Every other function passes
through untouched.

`devctl login` remains available if you'd rather paste a URL or already know
the persona DID: `devctl login did:plc:...`. Without an explicit DID, it logs
in as the seeded persona.

Both paths mint an unsigned custom token, which only an emulator will accept —
the Auth emulator ignores the signature, while real Firebase would reject it
outright. Tokens last an hour.

### Working on real Bluesky auth

> If you just want real sign-in working against a running feed, `devctl bsky up`
> (see [Serving a local feed on real Bluesky](#serving-a-local-feed-on-real-bluesky))
> does everything below for you — tunnel, `APP_ORIGIN`, allowed hosts, and a
> generated dev keypair. This section is the manual version, for working on the
> OAuth flow itself.

The shim above is for *using* the app. To work on the OAuth flow itself, take
`dev-auth` out of the path so `/auth/bluesky` reaches the real function again:

```bash
# devenv.local.env
GE_DEV_FUNCTIONS_TARGET=firebase:15001
```

The functions read six variables, all passed straight through from
`devenv.local.env` to the emulator:

| Variable | Purpose |
| --- | --- |
| `APP_ORIGIN` | Derives `client_id` (`$APP_ORIGIN/.well-known/oauth-client-metadata`) and `redirect_uri` (`$APP_ORIGIN/oauth/callback`) |
| `BLUESKY_OAUTH_CLIENT_KID` | Key id in the client assertion |
| `BLUESKY_OAUTH_CLIENT_PRIVATE_KEY` | Signs the client assertion (a dev keypair `bsky up` generates, or your own) |
| `BLUESKY_OAUTH_CLIENT_PRIVATE_KEY_STAGE` | Same, for the `*Stage` function variants |
| `BLUESKY_OAUTH_PUBLIC_JWKS` | Served by `oauthJwks` for Bluesky to verify the assertion |
| `OAUTH_STATE_ENCRYPTION_KEY` | Encrypts the OAuth state parameter |

**`APP_ORIGIN` has to be publicly reachable.** Bluesky's authorization server
fetches your client metadata from it and redirects the browser back to it, so
the default `http://localhost:3000` cannot work — the handshake fails at the
authorization server, not in our code. Point it at a tunnel, and tell Vite to
accept that hostname:

```bash
# devenv.local.env
GE_DEV_APP_ORIGIN=https://your-subdomain.ngrok.dev
GE_DEV_FRONTEND_ALLOWED_HOSTS=localhost,your-subdomain.ngrok.dev
GE_DEV_FUNCTIONS_TARGET=firebase:15001
```

Then `devctl up` and browse the tunnel URL rather than localhost. Any origin
change is also a fresh Firebase auth origin, so you'll be signed out — expected,
not a bug.

Sanity checks:

```bash
# Confirms APP_ORIGIN: the client_id and redirect_uris it returns are exactly
# what Bluesky will be asked to fetch and redirect to. If these say
# "localhost", the handshake cannot work.
curl -s localhost:5001/greenearth-471522/us-central1/oauthClientMetadata

# Confirms BLUESKY_OAUTH_PUBLIC_JWKS — unset, it answers {"error":"Failed to
# load JWKS"}.
curl -s localhost:5001/greenearth-471522/us-central1/oauthJwks

# Per-request function logs, including thrown errors.
devctl logs -t firebase
```

`authBluesky` names the variable it's missing (`APP_ORIGIN not configured`,
`BLUESKY_OAUTH_CLIENT_KID not configured`); the others report generically, so
for those an error means "check the emulator logs" rather than pointing at a
specific variable.

### Seeing real data in the transparency UI

The frontend is a feed-*transparency* UI: it reports on feeds the api has
already served to the signed-in DID. To put something in it for the seeded
persona, generate a feed:

```bash
devctl feed                # then reload the frontend
```

If you signed in by entering another handle, generate the feed as that
identity instead:

```bash
devctl logs dev-auth                          # find the resolved did:plc
devctl feed your-feed --user did:plc:…        # then reload the frontend
```

Two things make that work, both of which are otherwise dead ends locally:

- **`devctl feed` requests are development sessions.** `getFeedSkeleton`
  normally authenticates an AT Protocol JWT signed by your Bluesky identity,
  which nothing local can mint. `GE_DEV_SESSION_SECRET` lets the api accept an
  explicit stand-in (`X-Dev-Session` + `X-Dev-Session-DID`) and treat it as a
  genuine signed-in user, so the full session path runs and a feed snapshot is
  recorded. It is deliberately separate from the Cloud Scheduler probe bypass,
  which is monitoring traffic and is excluded from user data — a probe request
  writes `feed_cache` but never `feed_snapshots`, which is what this UI reads.
  The api refuses to start with `GE_DEV_SESSION_SECRET` set in a deployed
  environment.
- **The UI reports on every feed you've loaded**, so generate whichever one
  you're working on. Every feed runs here, `your-feed` included — the
  Perspective API and the ML rankers are both served by local stubs (see
  below).

Snapshots are only kept for 15 minutes, so an untouched tab goes empty again;
run `devctl feed` and reload.

## Serving a local feed on real Bluesky

`devctl bsky up` points a real Bluesky account at this environment: it opens an
ngrok tunnel to this stack, publishes this env's feeds as records on your dev
account, and lets you sign in with real Bluesky at that same URL to see the
GreenEarth transparency view of the same posts. `devctl bsky down` deletes those
records and closes the tunnel. It never runs on its own: a tunnel to your laptop
is on the public internet, so this is an explicit pair you tear down when you're
finished.

It's for human testing from the primary checkout — not the parallel-instance
workflow — so it doesn't take `--repo-root`.

### What `bsky up` needs

ngrok runs as a container (profile-gated, started only by `bsky up`) — nothing to
install on the host. Its authtoken is passed through the container environment;
the generated, bind-mounted tunnel configuration contains no secrets. In
`devenv.local.env`:

- An ngrok **authtoken** — copy it from your
  [ngrok dashboard](https://dashboard.ngrok.com/get-started/your-authtoken); a
  free account is enough.
- A dedicated dev Bluesky account and an
  [app password](https://bsky.app/settings/app-passwords):

  ```bash
  NGROK_AUTHTOKEN=2abc...            # from the ngrok dashboard
  GE_DEV_BSKY_HANDLE=caterpie-internal.bsky.social
  GE_BSKY_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx
  ```

- A running, seeded stack (`devctl up && devctl seed`). The first `bsky up`
  pulls the ngrok and gateway images.

### Running it

```bash
devctl bsky up        # tunnel, publish feeds, wire the frontend; prints the links
devctl bsky status    # the public URL, the sign-in note and the feed links again
devctl bsky down      # delete the records and close the tunnel
```

`bsky up` prints a `bsky.app/profile/<handle>/feed/<rkey>` link per feed (labeled
by its `feeds.py` key) and the **public URL** — browse that for sign-in, not
`localhost:3000`. Real OAuth redirects the callback to the public origin, so the
signed-in session lives there; `localhost` stays on the local shim. See
[Working on real Bluesky auth](#working-on-real-bluesky-auth) for what the origin
change means.

Enabling real sign-in restarts the firebase emulator (the functions read
`APP_ORIGIN` and the keys at startup), which **resets its emulator data** —
Firestore documents and auth sessions. Plain feed-serving and `bsky down` leave
the emulator untouched, so you only lose that data when you actually turn on real
OAuth — and even then, a repeat `bsky up` at the **same origin** (a stable ngrok
domain plus the cached keypair) reuses the running emulator instead of recreating
it, so its data survives an up/down/up cycle.

**OAuth keys are generated, not borrowed from prod.** An AT Protocol OAuth
client is identified by its metadata URL, which for you is the tunnel origin —
so your dev environment is already a *different* client from prod, and prod keys
wouldn't even match the JWKS your tunnel serves. `bsky up` generates a throwaway
dev ES256 keypair (cached under the instance's runtime dir) and uses it
automatically. Set `BLUESKY_OAUTH_*` in `devenv.local.env` only to point at
externally-managed keys instead.

**Free vs. paid ngrok.** A free account is enough — the whole feature, sign-in
included, runs on one endpoint. What free ngrok doesn't give you is a *stable*
URL: each run gets a fresh random hostname, so the feed records (and the OAuth
client, whose id is the origin) are re-made every `bsky up`. Set
`GE_DEV_NGROK_DOMAIN` to a reserved domain for a stable one. (`_API` still works
as an alias for it; `_FRONTEND` is no longer used — there's one hostname now.)

**A session outlives the containers.** `devctl down` (or a reboot) closes the
tunnel but leaves the feed records on your account, now resolving to nothing, so
the session file under `.runtime/` is kept rather than cleaned up with the stack
— it's the only record of what was published. Both `down` and `nuke` say so, and
`bsky status` distinguishes a session that's serving from one that's only still
owed a `bsky down`.

**Security.** The tunnel is public while up. Don't leave a session running —
`devctl bsky down` (or `devctl bsky status` to check) — and treat the exposure
the same way as `GE_DEV_BIND=0.0.0.0` in [docs/remote.md](docs/remote.md).

### One URL, routed by path

The feed generator and the app share a single public hostname. A small Caddy
gateway (also profile-gated, also torn down by `bsky down`) sits behind the
tunnel and splits them:

| Path | Goes to |
| --- | --- |
| the api's own routes — `/xrpc/*`, `/.well-known/did.json`, `/api/*`, `/rank/*`, `/candidates/*`, `/health`, `/docs`, … | api |
| everything else | frontend — the app, its assets, the OAuth client metadata and callback |

`bsky up` asks the running api for that list (walking its routers, the way
`devctl feed` reads its feed config) rather than keeping a copy here, so a new
router is exposed without editing devctl — a missed path wouldn't 404, it would
quietly answer with the frontend's HTML. Two paths are decided rather than
derived: `/` is the app the browser loads, not the api's root route, and
`/.well-known/did.json` is matched exactly because the OAuth client metadata and
JWKS next to it belong to the frontend. The frontend is the catch-all because
Vite serves an open-ended set of paths (`/@vite`, `/@fs`, `/node_modules/.vite`,
every SPA route) that can't be enumerated, while the api's can.

It works this way because a tunnel each can't be trusted: ngrok's free tier hands
out one development domain, so two tunnels come back on the *same* hostname, and
ngrok then treats them as a **pool** — load-balancing requests across both
services rather than routing them. `/xrpc` and the OAuth metadata each answer
from the wrong service about half the time, and a sign-in fails with `Unable to
obtain client metadata ... Not Found` (internal-tools#25). One tunnel with
deterministic path routing behaves identically on every plan. If ngrok ever does
report more than one endpoint for a session, `bsky up` stops rather than publish
feed records against a pooled hostname.

The whole api is reachable this way, as the old api tunnel was — handy for api
development, not just for serving the feed. Everything it exposes is public
while the session is up, so mind the security note above.

## BridgEU

BridgEU is a separate product with its own repo (`eurosky-social/bridg-eu`,
private) and its own infrastructure: mysky runs on GCP, BridgEU on Hetzner.
The two talk only through the mysky api, over HTTP with an API key. The dev
environment keeps that boundary instead of flattening it:

- BridgEU's services are defined in `docker-compose.bridgeu.yml`, which devctl
  layers onto the main file — one compose project, so `up`, `down`, `logs`,
  `status`, `nuke` and `--name` instances cover both.
- They sit on their own `bridgeu` network. The mysky api is the only mysky
  service that also joins it, as **`http://mysky-api:8000`**. Elasticsearch,
  Firebase and the rest don't resolve from a BridgEU container at all, so code
  that reaches past the api fails here the way it would in production.
- Anything both sides run (e.g. a Jetstream follower built from the same
  binary) runs twice, one service per side, each with its own side's stores.

It's optional, because the repo is private to another org. With the checkout
next to the others (`git clone git@github.com:eurosky-social/bridg-eu.git`),
`devctl up` starts `bridgeu-api` and `bridgeu-postgres` too; without the
checkout devctl notes it and runs mysky alone.

The API lives in `bridg-eu/api/`; the container mounts the whole checkout at
`/app` and runs commands from `/app/api`. Dependencies are cached in a named
volume at `/app/api/.venv`. If you ran the API before it moved into `api/`,
remove its old container and `bridgeu_api_venv` volume once, then start it
again to recreate the environment. Virtualenv scripts embed their
installation paths, so the old cache cannot be reused at the new location.

```bash
./devctl test bridgeu                                   # its pytest suite
./devctl exec bridgeu-api pipenv run ruff check .
./devctl exec bridgeu-api pipenv run pyright
./devctl restart bridgeu-api                            # after editing (or up --watch)
./devctl logs bridgeu-api
curl http://127.0.0.1:8400/health
```

`bridgeu-api` answers as `did:web:localhost` with a placeholder publisher DID;
`GE_DEV_BRIDGEU_HOSTNAME` and `GE_DEV_BRIDGEU_PUBLISHER_DID` in
`devenv.local.env` override them.

### BridgEU Postgres database

`bridgeu-postgres` runs PostgreSQL 18 on the `bridgeu` network, with database,
username, and password all `bridgeu`. `devctl setup` pulls PostgreSQL. Each
`devctl up` waits for the database to be healthy, then runs `bridgeu-db-init`
(`bridgeu-db-init/init.sh`) before starting the APIs, in one transaction:

1. the graph ingester's migrations
   (`bridg-eu/graph/internal/store/migrations/*.sql`, the `graph.*` tables);
2. BridgEU's own migrations, `bridg-eu/db/*.sql`, in number order, as in
   production;
3. the logins production has beside the owner (`bridgeu-db-init/logins.sql`):
   `bridgeu_settings`, which can only read and write `feed_settings`;
4. a record of each migration file applied, with its hash, in
   `devenv.schema_migrations`.

The definitions live in the BridgEU checkout; applying them again preserves
existing rows. A SQL error stops startup before the APIs are started.

`bridgeu-api` connects as production does: `BRIDGEU_DATABASE_URL` as the owner
`bridgeu`, and `BRIDGEU_SETTINGS_DATABASE_URL` (users' feed settings) as
`bridgeu_settings`. Both point at this instance's local database, override any
value in the checkout's `.env`, and stay local even with `--live mysky`.
`BRIDGEU_TEST_DATABASE_URL` points bridg-eu's Postgres integration tests,
which CI runs and which work only in session-temporary tables, at the same
database, so `devctl test bridgeu` runs them too.

#### Migrations after a pull

A `git pull` of bridg-eu can bring new migrations, or change one on a branch.
`devctl migrate` applies them to the running database without restarting the
stack; `devctl migrate --check` lists them and exits 1 if there are any. A
migration is pending when the checkout has a file `devenv.schema_migrations`
doesn't, or one whose hash changed. `devctl pull` and `devctl doctor` name the
pending ones. Since every migration is idempotent, applying runs all of them,
as `up` does. Restart what uses the new schema afterwards (`devctl restart
bridgeu-api`); bridgeu-api doesn't reload pulled code on its own either.

The default host address is `127.0.0.1:55432`; override its base port with
`GE_DEV_PORT_BRIDGEU_POSTGRES`. BridgEU containers use
`bridgeu-postgres:5432`. To connect from the host or inside the container:

```bash
./devctl ports bridgeu-postgres
psql "postgres://bridgeu:bridgeu@127.0.0.1:$(./devctl ports bridgeu-postgres)/bridgeu?sslmode=disable"
./devctl exec bridgeu-postgres psql -U bridgeu -d bridgeu
./devctl --name featurework ports bridgeu-postgres   # another instance's port
```

Each instance has its own database volume, including named instances that
share `dev`'s Elasticsearch. `devctl down` preserves it; `devctl nuke`
removes it for the selected instance. A fresh volume contains the database, the empty
`graph.*` tables and an empty `da_post_scores` table after `devctl up`.
`devctl seed` populates them from the fixture. The graph ingester and the
DuckLake path don't run here yet (#117, #118).
Instances sharing Elasticsearch still cannot run `devctl seed`; use a
dedicated-ES instance to seed both its posts and its own DA table together.

#### Importing a production DA snapshot

Export the complete serving table from a machine that can reach production
Postgres, using your read-only connection. Keep all rows: the viral ceiling is
computed over this pool before the feed's post-age filter is applied.

```bash
psql "$BRIDGEU_DATABASE_URL" -X -v ON_ERROR_STOP=1 \
  -c 'COPY (SELECT post_uri, score, created_at, n_communities FROM public.da_post_scores) TO STDOUT WITH (FORMAT csv, HEADER)' \
  > da_post_scores.csv
```

Copy the CSV to your development machine, then, from `devenv/` with the target
environment running:

```bash
./devctl load-da-scores /path/to/da_post_scores.csv
./devctl --name da-follow-study load-da-scores /path/to/da_post_scores.csv
```

Choose the command for your instance. The import replaces only its local
`public.da_post_scores`, preserving scores, timestamps and nullable
`n_communities`. It requires the four-column header in the export's order and
runs in one transaction; an invalid row or header leaves the previous table
intact. No fixture manifest or timestamp rebasing is involved. A later
`devctl seed` or DA score job replaces this snapshot.

Use a recent snapshot and matching posts (for example, read-only live ES): the
feed's age filter still applies, and MySky drops posts absent from its index.
After replacing scores, restart `bridgeu-api` if you need its cached viral
ceiling refreshed immediately; otherwise it refreshes within 15 minutes.

### BridgEU Diverse Approval pipeline

`bridgeu-da-pipeline` runs BridgEU's DA jobs (`bridg-eu/algo/pipeline`), which
production runs as Kubernetes CronJobs:

| job | reads | writes |
| --- | --- | --- |
| `snapshot` | `graph.actor`, `graph.follow` | the follow graph as `snapshots/latest/` in the store |
| `fit` | the snapshot | communities (Leiden by default) as `fits/<fit_id>/`, `fits/latest.json` |
| `score` | the latest fit, the last 168 h of `graph.likes` | `da_post_scores` (all rows replaced), `scores/<run_id>/` |

The store is the `bridgeu_pipeline_store` volume (`file:///store`), kept per
instance like the database. `devctl seed` runs all three; run one by hand
with:

```bash
./devctl da-pipeline --help                  # every job and its flags
./devctl da-pipeline fit --algorithm sbm     # refit with graph-tool's SBM instead
./devctl da-pipeline score --lam 0.5         # rescore with the distance bonus
./devctl test bridgeu-da                     # bridg-eu/algo's tests, in the same image
```

`devctl test bridgeu-da` leaves out `test_lake.py`: DuckDB segfaults under
amd64 emulation, and the lake path needs bridg-eu's native `Dockerfile.lake-dev`
image (#118).

The image is bridg-eu's release `algo/Dockerfile`, built by `devctl setup` from
the checkout for `linux/amd64` only (graph-tool has no arm64 build), so it runs
emulated on Apple silicon. `bridg-eu/algo` is mounted over the image's copy, so
code edits apply on the next run; a `pixi.lock` change needs `devctl setup`.

**Dates.** The score job dates a post by the TID in its record key, as in
production. Rebasing can't move those (the URIs must match Elasticsearch), so
`devctl da-pipeline score` goes through `seed/da_score.py`: it widens the age
window by the rebase shift, then moves `da_post_scores.created_at` forward by
the same shift, so the api's 7-day filter sees the posts as recent.

### BridgEU feeds

BridgEU's feeds come from the mysky api's `POST /slate/generate`. Locally,
`bridgeu-api` calls the local api at `http://mysky-api:8000` with a fixed,
well-known API key, which `devctl up` makes the local api accept by writing it
to the Firestore emulator (`issue-bridgeu-key`). The emulator forgets it when
recreated, so `devctl restart firebase` writes it again.

A feed request needs a signed-in user. Real Bluesky sends a JWT signed with the
user's key, which nothing local can mint, so `bridgeu-api` accepts the same dev
session as the mysky api (`X-Dev-Session` plus `X-Dev-Session-DID`).
`devctl feed --bridgeu` uses it to render a BridgEU feed as the seeded persona,
the same way `devctl feed` renders a mysky one:

```bash
./devctl feed --bridgeu                       # BridgEU's passthrough feed
./devctl feed --bridgeu --limit 10 --pages 2  # other feed options work as usual
./devctl feed --bridgeu --json                # the raw skeleton, feedContext included
```

There's no per-post pipeline detail: BridgEU's feeds come through the slate
API, which doesn't write the snapshots `devctl feed` reads that from. With curl:

```bash
persona=$(sed -n 's/^GE_PROBE_USER_DID=//p' .runtime/probe.env)
curl -s -H 'X-Dev-Session: ge-dev-session' -H "X-Dev-Session-DID: $persona" \
  --get --data-urlencode 'feed=at://did:plc:bridgeudevpublisher/app.bsky.feed.generator/passthrough' \
  -d limit=10 http://127.0.0.1:8400/xrpc/app.bsky.feed.getFeedSkeleton
```

To try BridgEU against the production mysky api, put a real mysky API key
(issued with the api's `scripts/apikeys.py`) in `devenv.local.env` as
`GE_DEV_MYSKY_API_KEY` and run `devctl up --live mysky --live-env prod`.
`devctl` checks the key before starting anything. The persona's DID is a real
Bluesky account, so the prod api serves it a real feed. There's no public stage
api to default to. To reach some other api, set `GE_DEV_BRIDGEU_MYSKY_API_URL`,
which only applies with `--live mysky`.

The dev session only works while `bridgeu-api` answers as `localhost`: bridg-eu
refuses to start with it under any other hostname. If you set
`GE_DEV_BRIDGEU_HOSTNAME`, also set `GE_DEV_BRIDGEU_SESSION_SECRET=` (empty) to
turn the dev session off.

### Serving a local BridgEU feed on Eurosky

`devctl eurosky up` is BridgEU's version of [`devctl bsky up`](#serving-a-local-feed-on-real-bluesky): it opens the same kind of ngrok tunnel to `bridgeu-api` and publishes BridgEU's feeds on your dev account with bridg-eu's own `scripts/publish_feeds.py --environment dev`, named `BEU Dev <name>`. A feed record isn't tied to an AppView, so the published feed loads in Skeets and mu (on Eurosky's AppView or Bluesky's) as well as the Bluesky app. Scrolling it sends real `sendInteractions` back through your PDS and the tunnel, so `devctl logs bridgeu-api` and `devctl logs api` show the whole interactions path.

```bash
devctl eurosky up        # tunnel, publish, print the feed links
devctl eurosky status    # the URL and feed links again
devctl eurosky down      # delete exactly those records, close the tunnel
```

In `devenv.local.env`:

```bash
NGROK_AUTHTOKEN=2abc...                          # shared with bsky
GE_DEV_EUROSKY_HANDLE=you-beu-dev.eurosky.social
GE_DEV_EUROSKY_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx
```

- **Use a dev account of its own**, not `GE_DEV_BSKY_HANDLE`. `bsky down` deletes every feed record on its account, so a shared one would lose BridgEU's records too. Any PDS works, since the publish script finds the account's PDS from its DID document, but an account on `eurosky.social` is the closest to production.
- **During a session bridgeu-api is the tunnel's feed generator:** `BRIDGEU_HOSTNAME` is the tunnel host, `BRIDGEU_PUBLISHER_DID` is your dev account, and the dev session is off (bridg-eu refuses it on a public hostname). So `devctl feed --bridgeu` doesn't work; load the feed in a real client instead. Signed in as any account, the AppView sends that account's JWT, bridg-eu verifies it, and the local mysky api builds the slate from the seeded sample, which is real Bluesky posts that hydrate normally. `devctl restart bridgeu-api` after an edit keeps the session.
- **One session at a time.** `bsky` and `eurosky` share the tunnel and its gateway (which joins the `bridgeu` network for this), so each refuses to start while the other's session exists.
- **A session outlives the containers**, as with `bsky`. `devctl down` closes the tunnel and returns bridgeu-api to local, but the records stay on your account until `devctl eurosky down`; `down`, `nuke` and `eurosky status` say so. A free ngrok URL doesn't survive the restart, so end the session and start a new one rather than resuming.

## Working on devctl

`devctl` is a small bash launcher in front of a Python package,
[`devctlib/`](devctlib/). The launcher finds a Python 3.13+ (`GE_DEV_PYTHON`,
else `python3.13`, else `python3`), keeps devctl's own virtualenv in
`.venv-devctl/` in step with [`devctl-requirements.txt`](devctl-requirements.txt)
— creating it on first run and re-syncing whenever that file changes — and
runs `devctlib.cli.main`.

Each command lives in the module for its area (`stack.py` for
up/seed/restart/down/nuke, `info.py` for the read-only commands, `bsky.py`,
`eurosky.py`, `live.py`, …) and takes a `Ctx` (`ctx.py`): the instance, its
ports, and the environment handed to docker compose. Everything external runs
through `ctx.run`, so tests swap in `testing.FakeRunner` and assert on the
commands that would have run. Code that has to run inside a service's
container lives in `devctlib/incontainer/`.

The tests run on the host, with the repo's own pipenv environment:

```bash
cd internal-tools
pipenv run pytest devenv          # devctl's tests and the rest of devenv's
```

## Service endpoints (defaults)

| Service | Address | Notes |
| --- | --- | --- |
| api | `http://127.0.0.1:8300` | first start runs `pipenv install` into a cached volume — watch `devctl logs -t api` |
| Elasticsearch | `http://127.0.0.1:9201` | user `elastic` / `ge-dev-elastic`, or the minted keys |
| frontend | `http://127.0.0.1:3000` | Vite dev server; first start runs `npm install` |
| Firestore emulator | `127.0.0.1:8080` | project `greenearth-471522` |
| Firebase Auth emulator | `127.0.0.1:9099` | |
| Functions emulator | `127.0.0.1:5001` | |
| Firebase Emulator UI | `http://127.0.0.1:4000` | browse Firestore data, auth users, function logs |
| inference | internal only | real inference-service over the trained towers |
| perspective-stub | internal only | stands in for Google's Perspective API |
| megastream-ingest | internal only | `--with-ingest`; live posts from the archives |
| jetstream-ingest | internal only | `--with-ingest`; live likes from the public firehose |
| bridgeu-api | `http://127.0.0.1:8400` | only with bridg-eu checked out; see [BridgEU](#bridgeu) |
| bridgeu-postgres | `127.0.0.1:55432` | database/username/password `bridgeu`; only with bridg-eu checked out |

These are the default instance's ports; a named instance's are these plus its
offset (`devctl ports --name <n>`). Everything binds `127.0.0.1` only —
nothing is reachable from the network. To use the environment from another
machine, forward the ports over SSH (`devctl ports --ssh` prints the flags):
see [docs/remote.md](docs/remote.md).

Override the bases in `devenv.local.env` (gitignored): `GE_DEV_PORT_API`,
`GE_DEV_PORT_ES`, `GE_DEV_PORT_FIRESTORE`, `GE_DEV_PORT_FRONTEND`,
`GE_DEV_PORT_FIREBASE_AUTH`, `GE_DEV_PORT_FUNCTIONS`, `GE_DEV_PORT_FIREBASE_UI`,
`GE_DEV_PORT_BRIDGEU_API`, `GE_DEV_PORT_BRIDGEU_POSTGRES`.
Other settings in the same file: `GE_DEV_ES_HEAP`, `GE_DEV_INSTANCE` (default
instance name, same as passing `--name`), `GE_DEV_API_RELOAD=1` /
`GE_DEV_INFERENCE_RELOAD=1` (what `--watch` sets),
`GE_DEV_MODELS_TAG` (use a model release other than the pinned one),
`GE_DEV_BIND` (published-port bind address — loopback unless you've read
[docs/remote.md](docs/remote.md)),
`GE_DEV_LIVE` / `GE_DEV_LIVE_ENV` (see [Live services](#live-services)).

## Current limitations (by milestone)

- **The model release is a hard dependency.** `devctl setup` needs to reach
  GitHub Releases to download it; there's no offline fallback any more now that
  the stub is gone. Once fetched, everything runs offline.
- **Perspective is stubbed.** The `perspective` ranker (used by `your-feed`)
  calls Google's Perspective API and hard-fails without a key, so
  `perspective-stub` answers it locally with deterministic hash-derived
  scores — stable per post, but not content analysis. Use
  `devctl up --live perspective` to score against the real API.
- **UX posts are real Bluesky posts, not fixture data.** The api injects a
  SETTINGS pin, a survey post and a logged-out explainer into feeds; they live
  on `notify.mysky.social`, not in any index (prod's included). The api
  container resolves their URIs on every start (`manage_ux_posts.py resolve`,
  public reads), and `devctl feed` shows them as `[UX post: <name>]` with their
  content from `api/assets/ux_posts/`. Offline with no manifest yet, they
  render as the placeholder post.
- `devctl feed` shows "(not in Elasticsearch)" only for a real dangling
  reference — typically a cached feed that outlived a re-seed. Not a failure.
- **Follow-driven generators work, but yield depends on the sample.**
  `followed_users` and `network_likes` resolve the requesting user's follows
  from the live AT Protocol network, so they need a persona whose DID is real
  — every fixture generated since identities went real qualifies. Check a
  persona with
  `curl -o /dev/null -w '%{http_code}' https://plc.directory/<persona-did>`;
  404 means it came from an old pseudonymized fixture, so refetch or
  regenerate.

  Even with real DIDs, these only return what the fixture happens to contain.
  `followed_users` finds posts by accounts the persona follows, and usually
  produces some. `network_likes` needs those accounts to have *liked*
  something inside the sampled window, which is much rarer — an empty
  `network-likes` feed is normally the sample, not a fault. The api says which
  in its logs ("No liked posts found for followed users of ..."). `random`,
  `popularity`, and `post_similarity` have no such dependency.
- **Instances on the same repo root share the frontend checkout.**
  `functions/lib` is compiled into it by whichever instance starts, so two
  such instances on two different frontend branches will overwrite each
  other's build. Give each its own working copy (`up --repo-root <dir>`) and
  the collision disappears. Everything that can be per instance is.
- **A named instance shares `dev`'s Elasticsearch** (see [Running more than one
  environment](#running-more-than-one-environment)), so it's read-only against
  that data and depends on `dev` being up. `--dedicated-es` opts out at the
  cost of a second cluster. On a native-Linux host, sharing needs one extra
  setting (`GE_DEV_BIND`) — see [docs/remote.md](docs/remote.md).
- **`--name` is not remembered between commands.** Each invocation needs it
  (`devctl --name x exec ...`); without it you act on the default instance. Set
  `GE_DEV_INSTANCE` in your shell if you're staying in one for a while.

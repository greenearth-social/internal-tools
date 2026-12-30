# Green Earth dev environment

A cohesive, agent-friendly local development environment for the Green Earth
serving stack ([api#268](https://github.com/greenearth-social/api/issues/268)).
One Docker Compose project runs Elasticsearch, the Firebase emulators, the api,
the frontend, and the real inference-service over the real trained models,
seeded with representative Bluesky data — no GCP, Firebase, or production
credentials required. Feeds come back in the order the model would actually put
them ([Models](docs/fixtures-and-models.md#models)).

Code stays on your host filesystem: the sibling `api` and `ingex` checkouts are
bind-mounted into containers, so you edit with your normal editor and commit
with your normal git, while everything executes inside containers.

When [bridg-eu](https://github.com/eurosky-social/bridg-eu) is checked out
alongside them, the same project also runs the BridgEU services, walled off
from everything except the api — see [BridgEU](docs/bridgeu.md).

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
[Running more than one environment](docs/instances.md).

`devenv.local.env` is the gitignored file for all local overrides (ports, live
services, bsky serving, …); copy
[`devenv.local.env.example`](devenv.local.env.example) to start, or run
`./devctl help` for the shortlist. It can contain credentials, so keep it
private to your user (`chmod 600 devenv.local.env`).

**New here?** [docs/onboarding.md](docs/onboarding.md) is the full
walkthrough, from clone to a ranked feed. The rest of the docs directory:
[troubleshooting](docs/troubleshooting.md) (symptoms → fixes),
[instances](docs/instances.md) (running more than one environment),
[fixtures and models](docs/fixtures-and-models.md) (what they contain),
[runbooks](docs/runbooks.md) (regenerating them),
[bluesky](docs/bluesky.md) (real Bluesky accounts and OAuth),
[bridgeu](docs/bridgeu.md) (the BridgEU services),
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

`--name` gives you a second environment with its own containers and ports, which
by default shares `dev`'s Elasticsearch: see [docs/instances.md](docs/instances.md).

## Fixtures

What the sample data contains, where it comes from and how to generate your own:
see [docs/fixtures-and-models.md](docs/fixtures-and-models.md#fixtures).

## Models

The trained models inference serves, how they must match the fixture, and testing
another ranker: see [docs/fixtures-and-models.md](docs/fixtures-and-models.md#models).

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

Several dependencies can be pointed at deployed instances instead of the local
ones, individually, for when a local stand-in can't reproduce what you're
chasing:

```bash
./devctl up --live did                      # real Dignity in Difference (DiD) scoring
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
| `did` | `GE_DID_API_KEY` | limit shared with prod, so ingest is held to 5 texts/s (`GE_DEV_DID_TPS`) |
| `perspective` | `GE_PERSPECTIVE_API_KEY` | real quota, be careful; shuts down on 2026-12-31 |
| `mysky` | `GE_DEV_MYSKY_API_KEY` | for `bridgeu-api`, see [BridgEU](docs/bridgeu.md); prod only unless `GE_DEV_BRIDGEU_MYSKY_API_URL` is set |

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
   pipeline](docs/bridgeu.md#bridgeu-diverse-approval-pipeline)). For a fixture without a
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

Taking the `dev-auth` shim out of the path, to work on the OAuth flow itself: see
[docs/bluesky.md](docs/bluesky.md#working-on-real-bluesky-auth).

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

`devctl bsky up` serves this environment's feeds and sign-in to real Bluesky
accounts over a public tunnel: see [docs/bluesky.md](docs/bluesky.md).

## BridgEU

What runs here when `bridg-eu` is checked out: its api, database, Diverse Approval
pipeline and feeds. See [docs/bridgeu.md](docs/bridgeu.md).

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
| perspective-stub | internal only | stands in for Google's Perspective API and for Dignity in Difference (DiD) |
| megastream-ingest | internal only | `--with-ingest`; live posts from the archives |
| jetstream-ingest | internal only | `--with-ingest`; live likes from the public firehose |
| bridgeu-api | `http://127.0.0.1:8400` | only with bridg-eu checked out; see [BridgEU](docs/bridgeu.md) |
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
- **Conversation-quality scoring is stubbed.** Ingest scores posts with
  Google's Perspective API and Dignity in Difference (DiD), and the
  `perspective` ranker (used by `your-feed`) scores any that are left with DiD.
  `perspective-stub` answers for both with deterministic hash-derived scores —
  stable per post, but not content analysis. Use `devctl up --live did` or
  `--live perspective` to score against the real services.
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
  environment](docs/instances.md)), so it's read-only against
  that data and depends on `dev` being up. `--dedicated-es` opts out at the
  cost of a second cluster. On a native-Linux host, sharing needs one extra
  setting (`GE_DEV_BIND`) — see [docs/remote.md](docs/remote.md).
- **`--name` is not remembered between commands.** Each invocation needs it
  (`devctl --name x exec ...`); without it you act on the default instance. Set
  `GE_DEV_INSTANCE` in your shell if you're staying in one for a while.

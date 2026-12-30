# BridgEU

BridgEU is a separate product with its own repo (`eurosky-social/bridg-eu`,
private) and its own infrastructure: mysky runs on GCP, BridgEU on UpCloud Kubernetes.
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

## BridgEU Postgres database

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

### Migrations after a pull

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

## BridgEU Diverse Approval pipeline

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

## BridgEU feeds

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

## Serving a local BridgEU feed on Eurosky

`devctl eurosky up` is BridgEU's version of [`devctl bsky up`](bluesky.md#serving-a-local-feed-on-real-bluesky): it opens the same kind of ngrok tunnel to `bridgeu-api` and publishes BridgEU's feeds on your dev account with bridg-eu's own `scripts/publish_feeds.py --environment dev`, named `BEU Dev <name>`. A feed record isn't tied to an AppView, so the published feed loads in Skeets and mu (on Eurosky's AppView or Bluesky's) as well as the Bluesky app. Scrolling it sends real `sendInteractions` back through your PDS and the tunnel, so `devctl logs bridgeu-api` and `devctl logs api` show the whole interactions path.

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
- **A session outlives the containers**, as with `bsky`. `devctl down` closes the tunnel and returns bridgeu-api to local, but the records stay on your account until `devctl eurosky down`; `down`, `nuke` and `eurosky status` say so. A free ngrok URL doesn't survive the restart, so end the session and start a new one rather than resuming. (Known bug, [internal-tools#129](https://github.com/greenearth-social/internal-tools/issues/129): `down` and `nuke` currently leave the tunnel running. Run `devctl eurosky down` first.)

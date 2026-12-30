---
description: Run and inspect the Green Earth local dev environment (Elasticsearch, api, inference, Firebase emulators, frontend, and the BridgEU services) with devctl. Use when working on api, ingex, inference-service, frontend or bridg-eu and you need to start the stack, run tests inside it, seed data, look at a feed, or read service logs.
---

# The Green Earth dev environment

`devenv/devctl` runs the whole stack locally: Elasticsearch seeded with a real
sample of Bluesky, the api, inference-service serving the real trained towers,
the Firebase emulators, and the frontend. It needs no credentials — fixtures
and models come from public GitHub releases. When `bridg-eu` is checked out
next to the other repos, it also runs the BridgEU services (see below).

Everything goes through `devctl`. Run it from `internal-tools/devenv/`, or by
absolute path from anywhere. It's Python (3.13+, in `devenv/devctlib/`) and
keeps its own virtualenv, which its first run creates — so the first command
on a fresh checkout takes a few extra seconds.

## Before anything else

Check whether the environment is already up before starting one:

```bash
devctl ls        # every instance on this machine, running or not
devctl status    # containers + doc counts + seed age
```

`devctl status` showing zero posts means it's running but unseeded. A
first-time machine needs one command, `devctl bootstrap` (images, models,
~170MB of sample data, start, seed) — it's 20–30 minutes and resumable, so
don't start it speculatively, but do resume it if it was interrupted.

When the environment misbehaves — feeds empty, containers exited, requests
failing — run `devctl doctor` before debugging by hand. It checks
everything (artifacts, containers, Elasticsearch, seed age, memory) and
names the fix for what it finds.

## Running tests

**Dependencies are installed in containers, not on the host** — `pytest`,
`npm`, and `go` on the host will fail or use the wrong versions. To run a
repo's test suite, use `devctl test`, which knows each repo's runner:

```bash
devctl test               # every suite: api, inference, ingex, frontend, bridgeu, bridgeu-da
devctl test api           # just one repo
devctl test ingex         # Go tests; needs nothing running
```

`api`, `inference`, `frontend` and `bridgeu` tests run in the live containers,
so the stack must be up (`devctl test` says so if it isn't). `ingex` runs in a
throwaway Go container and needs no running stack; `bridgeu-da`
(bridg-eu/algo's tests) runs in a one-off DA pipeline container. `devctl test` exits nonzero
if any suite fails and names which.

For finer control — a single file, a `-k` filter, `-v`, a linter, a one-off
script — drop to `devctl exec <service> <command>`, which runs anything inside
a service:

```bash
devctl exec api pipenv run pytest src/app/lib/firestore_test.py -v
devctl exec api pipenv run pytest -k firestore
devctl exec frontend npm run typecheck
devctl exec inference pipenv run pytest -x
```

Service names: `api`, `frontend`, `inference`, `elasticsearch`, `firebase`,
`bridgeu-api`, `bridgeu-postgres`.

## BridgEU

BridgEU services (`bridgeu-api`, `bridgeu-postgres`, and the one-off
`bridgeu-da-pipeline` jobs) run on their own network, and the
only mysky service they can reach is the api, at `http://mysky-api:8000`.
Elasticsearch and Firebase don't resolve from there. That's deliberate: in
production BridgEU is on another cloud and talks to mysky only through the
api with an API key. When BridgEU code needs mysky data, add or call an api
endpoint rather than wiring BridgEU to a mysky store. A component both sides
run gets one service per side. Definitions live in
`devenv/docker-compose.bridgeu.yml`.

```bash
devctl test bridgeu
devctl exec bridgeu-api pipenv run pyright
devctl restart bridgeu-api      # after editing bridg-eu code
devctl exec bridgeu-postgres psql -U bridgeu -d bridgeu
devctl migrate                  # apply new bridg-eu/db migrations, e.g. after a pull
```

BridgEU's database gets every migration (`bridg-eu/db/*.sql`) and production's
logins on each `devctl up`: bridgeu-api connects as the owner `bridgeu`, and
its settings pool as `bridgeu_settings`, which reaches only `feed_settings`. A
pull that brings a new migration doesn't need an `up`: `devctl migrate` applies
it to the running database (`--check` only lists what's pending; `doctor` and
`pull` mention it too).

`devctl seed` also loads the fixture's BridgEU social graph into `graph.*`
and runs the Diverse Approval pipeline on it (snapshot, community fit, score
into `da_post_scores`), so the `da` feed (`devctl feed --bridgeu da`) serves
real scores. Rerun one job with `devctl da-pipeline <job>` (`--help` lists
them); `bridg-eu/algo` edits apply on the next run, no rebuild. A fixture
without a graph falls back to synthetic DA scores.

BridgEU feeds come from the api's `/slate/generate`. `bridgeu-api` calls the
local api with a key `devctl up` issues it, and accepts the api's dev session
in place of a Bluesky JWT. Render a BridgEU feed as the seeded persona with
`devctl feed --bridgeu` (default feed `passthrough`; other `devctl feed` options
apply, `--json` for the raw skeleton).

`devctl eurosky up` serves BridgEU's feeds publicly: an ngrok tunnel to
`bridgeu-api`, plus the feeds published (as `BEU Dev ...`) on the dev
account in `GE_DEV_EUROSKY_HANDLE`, to load in Skeets, mu or the Bluesky app.
`devctl eurosky down` deletes those records and closes the tunnel. It publishes
to a real account and opens a public tunnel, so only run it when the user asks,
and tear it down with `devctl eurosky down` when done: `devctl down` and `nuke`
leave the tunnel running (internal-tools#129). It shares the tunnel with `devctl bsky`, so only
one of the two runs at a time; while it's up, `devctl feed --bridgeu` is off.

`devctl up --live mysky --live-env prod` points it at the prod api instead,
with a real key in `GE_DEV_MYSKY_API_KEY` (devenv.local.env). Only do that when
the user asks: it generates real feeds on prod.

## The normal loop

```bash
devctl up                       # start (or bring back) the stack
devctl seed                     # load the fixture — needed once per fresh volume
devctl feed                     # render your-feed in the terminal as the persona
devctl feed popularity --limit 5
devctl feed --bridgeu           # a BridgEU feed instead (needs bridg-eu)
devctl logs api                 # recent logs, then exits
devctl logs -t api              # follow instead
devctl restart api              # after editing api code
```

Source code is bind-mounted from the sibling checkouts, so edits are visible
inside the containers immediately. The api and inference services do **not**
reload on save by default — that's deliberate, so a save mid-request doesn't
restart the service underneath you. Pick one:

- `devctl restart api` when you've finished a change (preferred while an agent
  is editing), or
- `devctl up --watch` to run api and inference under `--reload` for a session.

The frontend always hot-reloads. The Go ingest services are `go run`, so they
recompile on `devctl restart`.

## Working in parallel

Two tasks at once get two instances, with their own containers and ports —
and, when the tasks involve editing code, their own working copies:

```bash
devctl up --name featurework --repo-root ~/src/ge-featurework
devctl --name featurework exec api pipenv run pytest
devctl ports --name featurework  # which ports this one got
devctl nuke --name featurework   # destroys only this instance
```

`--name` applies to every command and defaults to `dev`. Forgetting it acts on
the default instance, so prefer `devctl --name X <cmd>` consistently once you
have one.

`--repo-root` mounts the instance's services from a different directory of
checkouts (a second clone or git worktrees — recipe in `devenv/docs/agents.md`).
It's remembered per instance: later commands and bare `up`s keep it, and
`devctl ls` shows which instance mounts what. Without it, instances share the
default checkouts — fine for running tests against one branch, wrong for two
agents editing in parallel (edits land in both, and the shared frontend
`functions/lib` build collides).

A named instance **shares `dev`'s Elasticsearch** — that's the expensive part
(~1.9GB and an hour to seed), so it isn't duplicated. This means:

- It comes up fast and already sees `dev`'s data — no per-instance seed.
- It is **read-only** against that data. `devctl seed` and `--with-ingest`
  refuse from a named instance; seed `dev` instead.
- `dev` must be up and seeded first. Don't `nuke` `dev` while named instances
  exist (devctl refuses, but still).

Only pass `devctl up --name X --dedicated-es` when the task is *about* seeding
or the index setup and needs its own cluster to write to. That costs a second
~3GB Elasticsearch; two clusters need ~12GB of Docker memory or a smaller
`GE_DEV_ES_HEAP`, and `devctl up` warns when they won't fit. Otherwise share.

## Reading the data directly

```bash
devctl es /posts/_count
devctl es '/posts/_search?size=1&pretty'
devctl feed --json               # raw getFeedSkeleton response
```

`devctl es` supplies the port and the read-only key, both of which differ per
instance. The cluster has security enabled, so a bare
`curl localhost:9200/...` returns 401.

## Things that will waste your time

- **Don't run `docker compose` directly.** devctl sequences steps that compose
  doesn't know about: minting the ES API keys before the api starts, waiting
  for inference to load its models before seeding.
- **Don't expect a feed before seeding.** An empty index returns an empty feed,
  not an error.
- **Seeded data goes stale after ~23 hours** — the api's recency windows are
  anchored to now, so recency-ranked feeds go empty with nothing visibly
  wrong. `status`, `feed` and `doctor` warn when this is the case; the fix is
  `devctl seed`, not debugging your change.
- **A changed model or fixture needs a re-seed.** Post embeddings are stamped
  with the post tower's ID and the api's `two_tower` generator filters on it; a
  mismatch shows up as a thin feed rather than a failure.
- **`devctl seed` wipes and reloads.** It is not additive.
- **Live services are opt-in.** `devctl up --live inference,es,perspective`
  points individual backends at deployed ones; without the flag everything is
  local. Never point an environment at prod without being asked to.

## Where to look next

`internal-tools/devenv/README.md` covers how the environment works — seeding and
time rebasing, the Firebase/auth setup, live services, the Elasticsearch tunnel.
`devenv/docs/` has the rest: `troubleshooting.md` (symptoms → fixes),
`onboarding.md` (fresh-machine walkthrough), `agents.md` (sandboxing, parallel
instances), `instances.md` (what named instances share), `fixtures-and-models.md`
(the sample data and the models), `bridgeu.md` (the BridgEU services),
`bluesky.md` (`devctl bsky` and real OAuth), `remote.md` (the environment on
another host), `runbooks.md` (regenerating fixtures/models). `devctl help` lists every
command.

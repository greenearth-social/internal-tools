# internal-tools

Four separate projects that share a repo:

- **`devenv/`**: the local stack. `devctl` runs Elasticsearch seeded with real Bluesky
  posts, plus api, inference-service, the frontend and the Firebase emulators from the
  sibling checkouts, and BridgEU's services when `bridg-eu` is there.
- **`velocity/`**: a library and a notebook that project our GitHub backlog.
- **`posthog-report/`**: one script that a GitHub Action runs weekly to post to Discord.
- **`oncall/`**: a Discord on-call bot on Cloud Run, deployed by hand.

To run the stack or a sibling repo's tests, read `.claude/skills/devenv/SKILL.md`.

## Checks

```bash
pipenv install --dev        # at the root; covers everything but oncall
pipenv run ruff check .
pipenv run ruff format --check .
pipenv run pyright
pipenv run pytest           # or a path, such as devenv/devctlib/stack_test.py

cd oncall && pipenv install --dev && pipenv run python -m pytest   # Python 3.11
```

CI runs these, on the host, with no stack. Ruff also covers `oncall/`; pyright
and the root `pytest` don't.

## How devenv fits together

- `devctl` is a small bash launcher for the Python package `devctlib/`. `cli.py`
  dispatches, and each command area has its module (`stack.py`, `info.py`, `live.py`...).
- Commands take a `Ctx` (`ctx.py`): the instance, its ports and the environment for
  docker compose. Everything external goes through `ctx.run`, so tests use
  `testing.FakeRunner` and check the commands.
- `docker-compose.yml` and `docker-compose.bridgeu.yml` form one compose project. BridgEU
  services go in the second, on the `bridgeu` network only: the one mysky service they
  may reach is the api.
- `devctl seed` moves the fixture's timestamps to now, then loads it with ingex's own
  binaries and the scripts in `seed/`.
- `fixtures/generate_sample.py` is the command that builds a fixture. Its two sources
  are `source_prod_es.py` and `source_megastream.py`; `fixture_set.py` writes the files.

## Things that break easily

- **Container scripts can't share modules.** `seed/`, `bridgeu-db-init/`, `dev-auth/`,
  `firebase/`, `perspective-stub/` and `inference/` are mounted into containers one by one,
  so a script sees only its own directory (`dev-auth` also gets `firebase/`). The `es-init`
  image holds only `init.py`: a new file there needs a `COPY` in its Dockerfile.
  Some code is repeated for this reason. `fixtures/` and `models/` run on the host.
- **Script names must be unique.** Outside the `devctlib` and `velocity` packages, tests
  import scripts by bare name, so the same file name in two directories would clash.
- **Fixture helpers that look alike differ on purpose.** `generate_graph.py` has its own
  `iso_z`, `write_jsonl_gz` and `synth_did`, with other precision and gzip settings.
- **The api, inference and bridgeu-api containers don't reload.** Run `devctl restart`
  after an edit.
- **A new post tower or fixture needs a new `devctl seed`**, or feeds come out thin.
- **Merging a file in `oncall/runbooks/` makes it live.** Its name must match the alert
  policy. See `oncall/README.md`.
- **This repo is public**, and so are its Action logs: no secrets, and the PostHog
  workflow never prints its numbers.

## What devenv uses from other repos

Renaming any of these in its own repo breaks devenv, and CI won't notice:

- **api**: `src.app.main:app`, `app.feeds.FEEDS`, `app.documents.ApiKeyDocument`,
  `init_firestore_client`, `upsert_user` and `user_doc_id` in `app.lib.firestore`, the key
  helpers in `app.lib.api_keys`, `src/app/internal_users.json`, and
  `scripts/{feed_view,publish_feed,manage_ux_posts}.py`.
- **bridg-eu**: the api's `src.app.main:app`, `app.lib.feed_publishing` and
  `scripts/publish_feeds.py`; `db/*.sql`, `graph/internal/store/migrations`,
  `algo/Dockerfile`, the `pipeline` jobs, and `algo/tests/test_lake.py`, which
  `devctl test` skips by path.
- **ingex**: `ingest/cmd/{megastream_ingest,jetstream_ingest,backfill_quality_index}` and
  the templates in `index/deploy/k8s/base/templates`.
- **frontend**: `firebase.json`, `firestore.rules`, `functions/`, and the npm scripts
  `dev` and `test:unit`.
- **inference-service**: `app:app`.

More: `devenv/README.md`, `devenv/docs/`, and a README in each project.

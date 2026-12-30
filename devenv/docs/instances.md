# Running more than one environment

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
[the README](../README.md) describes — on the documented ports, with no offset.
Named instances take the next free block of ports: the first gets `+10` (api
8310, frontend 3010, Elasticsearch 9211), the second `+20`, and so on. The
allocation is made once and remembered in the instance's runtime directory, so
an instance's ports don't move between restarts.

## Each instance can mount its own working copy

By default every instance bind-mounts the same sibling checkouts. That's fine
for one task at a time, but the point of instances is parallel work — and
parallel work wants parallel code. `up --repo-root <dir>` points an instance at
a different directory of checkouts (a second clone, or git worktrees — see the
recipe in [agents.md](agents.md)):

```bash
./devctl up --name agent1 --repo-root ~/src/ge-agent1
```

The choice is remembered per instance, exactly like the `--live` and
`--dedicated-es` choices: every later command (`exec`, `test`, `nuke`) acts on
the recorded working copy, a later bare `up` recreates against it rather than
reverting to the default, and `devctl ls` shows which instance mounts what.
Pass `--repo-root` again to move an instance; `nuke` forgets it.

## A named instance shares `dev`'s Elasticsearch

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

## When you need your own cluster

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

## What's shared, and why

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

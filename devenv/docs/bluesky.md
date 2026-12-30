# Real Bluesky accounts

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
owed a `bsky down`. (Known bug,
[internal-tools#129](https://github.com/greenearth-social/internal-tools/issues/129):
`down` and `nuke` currently leave the tunnel running. Run `devctl bsky down`
first.)

**Security.** The tunnel is public while up. Don't leave a session running —
`devctl bsky down` (or `devctl bsky status` to check) — and treat the exposure
the same way as `GE_DEV_BIND=0.0.0.0` in [remote.md](remote.md).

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

## Working on real Bluesky auth

> If you just want real sign-in working against a running feed, `devctl bsky up`
> (see [Serving a local feed on real Bluesky](#serving-a-local-feed-on-real-bluesky))
> does everything below for you — tunnel, `APP_ORIGIN`, allowed hosts, and a
> generated dev keypair. This section is the manual version, for working on the
> OAuth flow itself.

The `dev-auth` shim ([Signing in](../README.md#signing-in)) is for *using* the
app. To work on the OAuth flow itself, take `dev-auth` out of the path so
`/auth/bluesky` reaches the real function again:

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

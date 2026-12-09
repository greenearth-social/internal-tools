"""`devctl migrate`: bring a running instance's BridgEU database up to the checkout.

`devctl up` applies every BridgEU migration (bridgeu-db-init/init.sh), but a
`git pull` that brings a new one doesn't need a whole `up`: `devctl migrate`
runs the same initializer against the running database. Every migration is
idempotent, so it applies all of them, in one transaction, as `up` does.

The initializer records each file it applied, with its hash, in
devenv.schema_migrations. A migration is pending when the checkout has a file
that table doesn't, or one whose contents changed since (a migration edited on
a branch). `devctl migrate --check` lists them; `doctor` and `pull` mention
them.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .bridgeu import BRIDGEU_REPO, clone_hint, have_bridgeu
from .compose import compose, compose_exec, service_running
from .ctx import Ctx, die

# Where the initializer finds each set (docker-compose.bridgeu.yml), and the
# prefix it records the set's files under.
MIGRATION_DIRS = (
    ("graph", Path(BRIDGEU_REPO, "graph", "internal", "store", "migrations")),
    ("db", Path(BRIDGEU_REPO, "db")),
)

APPLIED_SQL = "SELECT name, sha256 FROM devenv.schema_migrations"


def checkout_migrations(ctx: Ctx) -> dict[str, str]:
    """Each migration in the checkout, as the initializer names it, to its sha256."""
    found = {}
    for prefix, directory in MIGRATION_DIRS:
        for path in sorted((ctx.repo_root / directory).glob("*.sql")):
            found[f"{prefix}/{path.name}"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def applied_migrations(ctx: Ctx) -> dict[str, str]:
    """What the initializer last applied to this instance; empty before its first record."""
    result = compose_exec(
        ctx,
        "bridgeu-postgres",
        "psql",
        "-U",
        "bridgeu",
        "-d",
        "bridgeu",
        "-At",
        "-F",
        " ",
        "-c",
        APPLIED_SQL,
        check=False,
        capture=True,
        quiet_err=True,
    )
    # No table yet: a volume the initializer last saw before it kept a record.
    if not result.ok:
        return {}
    applied = {}
    for line in result.stdout.splitlines():
        name, _, sha = line.partition(" ")
        if name:
            applied[name] = sha
    return applied


def pending_migrations(ctx: Ctx) -> list[str]:
    """The checkout's migrations this instance hasn't applied in their current form."""
    applied = applied_migrations(ctx)
    return [name for name, sha in checkout_migrations(ctx).items() if applied.get(name) != sha]


def apply_migrations(ctx: Ctx) -> None:
    # --no-deps: the database is already running (cmd_migrate checks), and a
    # changed compose definition must not recreate it under a running stack.
    compose(ctx, "run", "--rm", "--no-deps", "bridgeu-db-init")


def cmd_migrate(ctx: Ctx, args: list[str]) -> None:
    #   devctl migrate            # apply what the checkout has and the database doesn't
    #   devctl migrate --check    # list it; exit 1 if there is any
    check = False
    for arg in args:
        if arg != "--check":
            die("usage: devctl migrate [--check]")
        check = True
    if not have_bridgeu(ctx):
        die(f"migrations are BridgEU's; check out {BRIDGEU_REPO}:\n        {clone_hint(ctx)}")
    if not service_running(ctx, "bridgeu-postgres"):
        die("bridgeu-postgres isn't running — devctl up applies every migration as it starts")

    pending = pending_migrations(ctx)
    if not pending:
        print(f"devctl: BridgEU's database is up to date{ctx.label()}.")
        return
    print(f"devctl: {len(pending)} pending migration(s){ctx.label()}:")
    for name in pending:
        print(f"  {name}")
    if check:
        print("Apply them with: devctl migrate")
        raise SystemExit(1)
    apply_migrations(ctx)
    print("devctl: applied. Restart what reads the new schema: devctl restart bridgeu-api")

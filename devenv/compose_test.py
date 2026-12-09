"""What the compose files promise, read from the files themselves."""

from pathlib import Path

import yaml

DEVENV_DIR = Path(__file__).parent
COMPOSE_FILE = DEVENV_DIR / "docker-compose.yml"
BRIDGEU_COMPOSE_FILE = DEVENV_DIR / "docker-compose.bridgeu.yml"


def test_quality_backfill_uses_local_es_and_the_ingest_checkout():
    services = yaml.safe_load(COMPOSE_FILE.read_text())["services"]
    quality = services["seed-quality"]
    ingest = services["seed-megastream"]

    assert quality["command"] == ["go", "run", "./cmd/backfill_quality_index"]
    assert "GE_ELASTICSEARCH_URL=http://elasticsearch:9200" in quality["environment"]
    assert "GE_INDEX_PERIOD=week" in quality["environment"]
    assert quality["env_file"] == ingest["env_file"]
    assert "${GE_DEV_REPO_ROOT:-../..}/ingex/ingest:/src" in quality["volumes"]
    assert "inference" not in quality.get("depends_on", {})


def test_compose_forwards_authtoken_without_running_ngrok_as_root():
    compose = yaml.safe_load(COMPOSE_FILE.read_text())
    ngrok = compose["services"]["ngrok"]

    assert ngrok["environment"] == ["NGROK_AUTHTOKEN"]
    assert "user" not in ngrok
    assert ngrok["volumes"] == ["${GE_DEV_RUNTIME:-./.runtime}/ngrok.yml:/etc/ngrok.yml:ro"]


def test_compose_tunnels_into_the_gateway_and_starts_neither_by_default():
    compose = yaml.safe_load(COMPOSE_FILE.read_text())
    gateway = compose["services"]["gateway"]

    assert gateway["profiles"] == ["bsky"]
    assert compose["services"]["ngrok"]["profiles"] == ["bsky"]
    assert gateway["volumes"] == ["${GE_DEV_RUNTIME:-./.runtime}/Caddyfile:/etc/caddy/Caddyfile:ro"]
    # The gateway is only reachable from the compose network: the tunnel is the
    # one way in, so nothing is exposed on the host when no session is up.
    assert "ports" not in gateway


def test_bridgeu_services_reach_mysky_only_through_the_api():
    """BridgEU talks to mysky over the api's HTTP surface and nothing else.

    In production the two run on different clouds; here the network layout is
    what keeps a BridgEU service from quietly depending on mysky's
    Elasticsearch or Firestore. Mysky services stay on the default network
    (they declare none), BridgEU services sit only on `bridgeu`, and the api is
    the single service on both.
    """
    mysky = yaml.safe_load(COMPOSE_FILE.read_text())["services"]
    bridgeu = yaml.safe_load(BRIDGEU_COMPOSE_FILE.read_text())["services"]

    assert all("networks" not in svc for svc in mysky.values())

    api = bridgeu.pop("api")
    assert set(api) == {"networks"}, "the BridgEU file only adds the api to its network"
    assert set(api["networks"]) == {"default", "bridgeu"}
    assert api["networks"]["bridgeu"]["aliases"] == ["mysky-api"]

    # The tunnel gateway joins too, to route a `devctl eurosky` session to
    # bridgeu-api. It's a profile-gated reverse proxy that never runs by default.
    gateway = bridgeu.pop("gateway")
    assert gateway == {"networks": {"default": {}, "bridgeu": {}}}
    assert mysky["gateway"]["profiles"] == ["bsky"]

    assert bridgeu, "expected at least one BridgEU service"
    for name, svc in bridgeu.items():
        assert name.startswith("bridgeu-"), name
        assert name not in mysky, f"{name} would merge into a mysky service"
        assert svc["networks"] == ["bridgeu"], name
        assert "depends_on" not in svc or set(svc["depends_on"]) <= set(bridgeu), name
        env = " ".join(svc.get("environment", []))
        for mysky_store in ("elasticsearch", "firebase:"):
            assert mysky_store not in env, f"{name} addresses {mysky_store} directly"


def test_bridgeu_api_runs_from_its_service_directory():
    compose = yaml.safe_load(BRIDGEU_COMPOSE_FILE.read_text())
    api = compose["services"]["bridgeu-api"]

    assert api["working_dir"] == "/app/api"
    # Publishing dev feeds needs the parent checkout's .git directory.
    assert "${GE_DEV_REPO_ROOT:-../..}/bridg-eu:/app" in api["volumes"]
    assert "PIPENV_VENV_IN_PROJECT=1" in api["environment"]
    assert "ENVIRONMENT=local" in api["environment"]
    assert "bridgeu_api_venv:/app/api/.venv" in api["volumes"]
    assert "bridgeu_api_venv" in compose["volumes"]


def test_bridgeu_postgres_is_local_and_its_data_belongs_to_the_instance():
    compose = yaml.safe_load(BRIDGEU_COMPOSE_FILE.read_text())
    postgres = compose["services"]["bridgeu-postgres"]

    assert postgres["image"] == "postgres:18"
    assert set(postgres["environment"]) == {
        "POSTGRES_USER=bridgeu",
        "POSTGRES_PASSWORD=bridgeu",
        "POSTGRES_DB=bridgeu",
    }
    assert "env_file" not in postgres
    assert postgres["ports"] == [
        "${GE_DEV_BIND:-127.0.0.1}:${GE_DEV_PORT_BRIDGEU_POSTGRES:-55432}:5432"
    ]
    assert postgres["volumes"] == ["bridgeu_pgdata:/var/lib/postgresql"]
    # Orphaned healthcheck processes must not be reaped by the postmaster.
    assert postgres["init"] is True
    # Explicit global names would make separate devctl instances share data or containers.
    assert "container_name" not in postgres
    assert compose["volumes"]["bridgeu_pgdata"] is None
    assert postgres["healthcheck"]["test"] == [
        "CMD-SHELL",
        "pg_isready -h 127.0.0.1 -U bridgeu -d bridgeu",
    ]


def test_bridgeu_schema_init_applies_the_checkout_sql_to_the_local_database():
    services = yaml.safe_load(BRIDGEU_COMPOSE_FILE.read_text())["services"]
    init = services["bridgeu-db-init"]

    # setup already pulls the server image; schema setup needs no extra build.
    assert init["image"] == services["bridgeu-postgres"]["image"]
    assert init["profiles"] == ["tools"]
    assert init["depends_on"] == {"bridgeu-postgres": {"condition": "service_healthy"}}
    assert init["volumes"] == [
        "${GE_DEV_REPO_ROOT:-../..}/bridg-eu/db:/schema:ro",
        "${GE_DEV_REPO_ROOT:-../..}/bridg-eu/graph/internal/store/migrations:/graph-migrations:ro",
        "./bridgeu-db-init:/db-init:ro",
    ]
    assert "env_file" not in init
    assert init["command"] == ["sh", "/db-init/init.sh"]
    # The graph migrations in order, then BridgEU's migrations, the logins, and
    # the record `devctl migrate` reads, in one transaction.
    script = (DEVENV_DIR / "bridgeu-db-init" / "init.sh").read_text()
    assert "set -- /graph-migrations/*.sql /schema/*.sql" in script
    assert '--file=/db-init/logins.sql --file="$record"' in script
    assert "devenv.schema_migrations" in script
    assert "--single-transaction" in script
    assert "--set=ON_ERROR_STOP=1" in script
    assert "postgresql://bridgeu:bridgeu@bridgeu-postgres:5432/bridgeu?sslmode=disable" in script


def test_bridgeu_api_reaches_settings_through_the_settings_login_alone():
    services = yaml.safe_load(BRIDGEU_COMPOSE_FILE.read_text())["services"]
    env = services["bridgeu-api"]["environment"]
    assert (
        "BRIDGEU_SETTINGS_DATABASE_URL=postgresql://bridgeu_settings:bridgeu_settings"
        "@bridgeu-postgres:5432/bridgeu?sslmode=disable"
    ) in env
    # The integration tests CI runs, against this instance's own database.
    assert (
        "BRIDGEU_TEST_DATABASE_URL=postgresql://bridgeu:bridgeu@bridgeu-postgres:5432/bridgeu"
        "?sslmode=disable"
    ) in env
    logins = (DEVENV_DIR / "bridgeu-db-init" / "logins.sql").read_text()
    assert "CREATE ROLE bridgeu_settings LOGIN PASSWORD 'bridgeu_settings'" in logins
    assert (
        "GRANT SELECT, INSERT, UPDATE, DELETE ON public.feed_settings TO bridgeu_settings" in logins
    )


def test_bridgeu_da_pipeline_builds_the_checkout_image_and_writes_only_local_stores():
    services = yaml.safe_load(BRIDGEU_COMPOSE_FILE.read_text())["services"]
    pipeline = services["bridgeu-da-pipeline"]
    local = "postgresql://bridgeu:bridgeu@bridgeu-postgres:5432/bridgeu?sslmode=disable"

    assert pipeline["build"]["context"] == "${GE_DEV_REPO_ROOT:-../..}/bridg-eu"
    assert pipeline["build"]["dockerfile"] == "algo/Dockerfile"
    # graph-tool has no arm64 build; DuckDB's extension signatures fail emulated.
    assert pipeline["platform"] == "linux/amd64"
    assert pipeline["build"]["args"] == {"DUCKDB_PREINSTALL_EXTENSIONS": "0"}
    assert pipeline["profiles"] == ["tools"]
    assert pipeline["depends_on"] == {"bridgeu-postgres": {"condition": "service_healthy"}}
    env = dict(item.split("=", 1) for item in pipeline["environment"])
    assert env["GRAPH_DATABASE_URL"] == local
    assert env["BRIDGEU_DATABASE_URL"] == local
    assert env["PIPELINE_STORE_URL"] == "file:///store"
    assert "${GE_DEV_REPO_ROOT:-../..}/bridg-eu/algo:/app/algo:ro" in pipeline["volumes"]
    assert "bridgeu_pipeline_store:/store" in pipeline["volumes"]
    assert (
        yaml.safe_load(BRIDGEU_COMPOSE_FILE.read_text())["volumes"]["bridgeu_pipeline_store"]
        is None
    )


def test_bridgeu_api_database_url_overrides_the_checkouts_env_with_its_local_database():
    api = yaml.safe_load(BRIDGEU_COMPOSE_FILE.read_text())["services"]["bridgeu-api"]

    assert "PIPENV_DONT_LOAD_ENV=1" in api["environment"]
    assert (
        "BRIDGEU_DATABASE_URL=postgresql://bridgeu:bridgeu@bridgeu-postgres:5432/bridgeu?sslmode=disable"
        in api["environment"]
    )


def test_bridgeu_da_seed_reuses_api_dependencies_and_reads_only_rebased_fixtures():
    services = yaml.safe_load(BRIDGEU_COMPOSE_FILE.read_text())["services"]
    seed = services["bridgeu-seed-da-scores"]

    assert seed["build"] == services["bridgeu-api"]["build"]
    assert seed["working_dir"] == "/app/api"
    assert seed["profiles"] == ["tools"]
    assert seed["depends_on"] == {"bridgeu-postgres": {"condition": "service_healthy"}}
    assert seed["networks"] == ["bridgeu"]
    assert seed["volumes"] == [
        "${GE_DEV_REPO_ROOT:-../..}/bridg-eu:/app",
        "bridgeu_api_venv:/app/api/.venv",
        "./seed:/seedscripts:ro",
        "${GE_DEV_RUNTIME:-./.runtime}/seed:/runtime/seed:ro",
    ]
    assert "PIPENV_DONT_LOAD_ENV=1" in seed["environment"]
    assert "PIPENV_VENV_IN_PROJECT=1" in seed["environment"]
    assert "env_file" not in seed
    assert "pipenv install --dev" in seed["command"][2]
    assert "exec pipenv run python /seedscripts/load_da_scores.py" in seed["command"][2]


def test_bridgeu_key_issuer_is_a_mysky_side_tool():
    """The key lives in the api's Firestore, so the job writing it is mysky's."""
    mysky = yaml.safe_load(COMPOSE_FILE.read_text())["services"]
    issuer = mysky["issue-bridgeu-key"]
    assert issuer["profiles"] == ["tools"]
    assert "GE_DEV_BRIDGEU_MYSKY_API_KEY=${GE_DEV_BRIDGEU_MYSKY_API_KEY:-}" in issuer["environment"]

    bridgeu_api = yaml.safe_load(BRIDGEU_COMPOSE_FILE.read_text())["services"]["bridgeu-api"]
    assert "BRIDGEU_MYSKY_API_KEY=${GE_DEV_BRIDGEU_MYSKY_API_KEY:-}" in bridgeu_api["environment"]

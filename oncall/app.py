import asyncio
import logging
import os
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlsplit

import google.cloud.firestore as fs
from discord_utils import (
    edit_original_interaction_response,
    format_ts,
    send_channel_message,
    verify_discord_request,
)
from fastapi import FastAPI, Request, Response
from firestore import (
    ack_alert,
    create_alert,
    get_current_oncall,
    get_stale_alerts,
    get_user,
    list_registered_users,
    register_user,
    resolve_alert,
    set_current_oncall,
)
from github_utils import (
    add_pr_to_project,
    create_runbook_pr,
    request_pr_reviewers,
    set_project_item_status,
)
from runbooks import fetch_runbook, policy_name_to_slug, runbook_url

logger = logging.getLogger(__name__)

DISCORD_APPLICATION_ID = os.environ["GE_DISCORD_APPLICATION_ID"]
DISCORD_BOT_TOKEN = os.environ["GE_DISCORD_BOT_TOKEN"]
DISCORD_ONCALL_CHANNEL_ID = os.environ["GE_DISCORD_ONCALL_CHANNEL_ID"]
DISCORD_PUBLIC_KEY = os.environ["GE_DISCORD_PUBLIC_KEY"]
RUNBOOKS_BRANCH = os.environ.get("GE_ONCALL_RUNBOOKS_BRANCH", "main")
GITHUB_TOKEN = os.environ["GE_GITHUB_TOKEN"]
RUNBOOK_PROJECT_ID = os.environ["GE_ONCALL_RUNBOOK_PROJECT_ID"]
RUNBOOK_STATUS_FIELD_ID = os.environ["GE_ONCALL_RUNBOOK_STATUS_FIELD_ID"]
RUNBOOK_STATUS_INREVIEW_OPTION_ID = os.environ["GE_ONCALL_RUNBOOK_STATUS_INREVIEW_OPTION_ID"]

# Interaction types
_PING = 1
_APPLICATION_COMMAND = 2
_MODAL_SUBMIT = 5

# Response types
_PONG = 1
_MESSAGE = 4
_DEFERRED_MESSAGE = 5
_MODAL = 9

ESCALATION_THRESHOLD_MINUTES = 15
DISCORD_MESSAGE_LIMIT = 2000

# These production policies monitor one service and drop its labels when aggregating.
_SINGLE_SERVICE_POLICIES = {
    "api-5xx-error-rate-high": "greenearth-api-prod",
    "feed-low-fulfillment": "greenearth-api-prod",
    "low-candidate-generator-fill-share": "greenearth-api-prod",
}


@asynccontextmanager
async def lifespan(application):
    # Explicit project + database. Local dev routes to the emulator via
    # GE_FIRESTORE_EMULATOR_HOST regardless of either value.
    application.state.db = fs.Client(
        project=os.environ["GE_FIRESTORE_PROJECT_ID"],
        database=os.environ["GE_FIRESTORE_DATABASE_ID"],
    )
    yield


app = FastAPI(lifespan=lifespan)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/check-escalations")
async def check_escalations(request: Request):
    db = request.app.state.db
    threshold = datetime.now(UTC) - timedelta(minutes=ESCALATION_THRESHOLD_MINUTES)
    stale = get_stale_alerts(db, threshold)

    oncall = get_current_oncall(db) if stale else None
    oncall_name = None
    if oncall:
        user = get_user(db, oncall["user_id"])
        oncall_name = user["name"] if user else oncall["user_id"]

    for alert in stale:
        alert_id = alert["id"]
        policy_name = alert.get("policy_name", "Unknown alert")
        fired_at = datetime.fromisoformat(alert["fired_at"])
        minutes_ago = int((datetime.now(UTC) - fired_at).total_seconds() / 60)
        mention = f"**{oncall_name}**" if oncall_name else "*(no oncall set)*"
        message = (
            f"⚠️ Unacknowledged critical alert: **{policy_name}** (fired {minutes_ago}min ago)\n"
            f"{mention} — please `/ack {alert_id}`"
        )
        try:
            send_channel_message(DISCORD_ONCALL_CHANNEL_ID, DISCORD_BOT_TOKEN, message)
        except Exception:
            logger.exception("Failed to send escalation ping for alert %s", alert_id)

    return {"escalated": len(stale)}


def _webhook_object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _alert_label(value: object) -> str:
    if isinstance(value, str):
        label = value.strip()
        if label.isprintable() and "`" not in label:
            return label
    return ""


def _monitoring_url(value: object) -> str:
    if not isinstance(value, str) or any(
        char.isspace() or not char.isprintable() or char in '<>"`\\' for char in value
    ):
        return ""

    try:
        url = urlsplit(value)
    except ValueError:
        return ""
    if url.scheme == "https" and url.netloc.lower() == "console.cloud.google.com":
        return value
    return ""


def _investigation_lines(incident: dict, policy_name: str) -> list[str]:
    resource = _webhook_object(incident.get("resource"))
    resource_labels = _webhook_object(resource.get("labels"))
    metric = _webhook_object(incident.get("metric"))
    metric_labels = _webhook_object(metric.get("labels"))
    policy_labels = _webhook_object(incident.get("policy_user_labels"))

    service_name = (
        _alert_label(resource_labels.get("service_name"))
        or _alert_label(metric_labels.get("service_name"))
        or _alert_label(policy_labels.get("service_name"))
    )
    if not service_name and resource.get("type") == "generic_task":
        service_name = _alert_label(resource_labels.get("job"))
    service_name = service_name or _SINGLE_SERVICE_POLICIES.get(
        policy_name_to_slug(policy_name), ""
    )

    lines = []
    if service_name:
        lines.append(f"Service: `{service_name}`")
    else:
        resource_name = (
            _alert_label(metric_labels.get("cluster"))
            or _alert_label(incident.get("resource_display_name"))
            or _alert_label(incident.get("resource_name"))
        )
        if resource_name:
            lines.append(f"Resource: `{resource_name}`")

    url = _monitoring_url(incident.get("url"))
    if url:
        lines.append(f"Alert details: <{url}>")
    return lines


def _discord_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _shorten_discord_text(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    encoded = text.encode("utf-16-le")
    if len(encoded) <= limit * 2:
        return text
    return encoded[: (limit - 1) * 2].decode("utf-16-le", errors="ignore") + "…"


def _alert_message(
    prefix: str, summary: str, investigation_lines: list[str], runbook_section: str
) -> str:
    details = "".join(f"\n{line}" for line in investigation_lines)
    suffix = f"{details}\n\n{runbook_section}"
    if _discord_length(prefix + suffix) > DISCORD_MESSAGE_LIMIT:
        # The service and incident link take priority over the runbook and summary.
        suffix = details

    budget = DISCORD_MESSAGE_LIMIT - _discord_length(suffix)
    prefix = _shorten_discord_text(prefix, budget)
    separator = " | "
    available = budget - _discord_length(prefix) - len(separator)
    if summary and available > 0:
        prefix += separator + _shorten_discord_text(summary, available)
    return prefix + suffix


@app.post("/alert")
async def alert(request: Request):
    payload = await request.json()
    incident = payload.get("incident", {})

    if incident.get("state") != "open":
        return {"status": "ignored"}

    alert_id = incident["incident_id"]
    # Runbooks and /runbook add use policy display names, not metric condition names.
    policy_name = incident.get("policy_name") or incident.get("condition_name", "Unknown alert")
    severity = incident.get("severity", "WARNING").upper()
    started_at = datetime.fromtimestamp(incident.get("started_at", 0), tz=UTC)
    summary = str(incident.get("summary") or "")
    alert_id_line = f"Alert ID: `{alert_id}`"

    found, _ = fetch_runbook(policy_name, RUNBOOKS_BRANCH)
    rb_url = runbook_url(policy_name, RUNBOOKS_BRANCH)

    if severity == "CRITICAL":
        oncall = get_current_oncall(request.app.state.db)
        if oncall:
            user = get_user(request.app.state.db, oncall["user_id"])
            name_str = user["name"] if user else oncall["user_id"]
            until_dt = datetime.fromisoformat(oncall["until"])
            oncall_line = (
                f"Oncall: {name_str} (until {format_ts(until_dt)})"
                f" - use `/ack {alert_id}` to acknowledge"
            )
        else:
            oncall_line = "no oncall set - run `/oncall set` to assign someone"

        runbook_section = (
            f"Runbook: {rb_url}"
            if found
            else "No runbook found - run `/runbook add` to capture the fix."
        )

        prefix = f"🚨 **[CRITICAL]** {policy_name}\n{oncall_line}\n{alert_id_line}"

        try:
            create_alert(request.app.state.db, alert_id, policy_name, "critical", found, started_at)
        except Exception:
            logger.exception("Firestore write failed for alert %s", alert_id)

    else:
        runbook_section = f"Runbook: {rb_url}" if found else "No runbook found."
        prefix = f"⚠️ **[WARNING]** {policy_name}\n{alert_id_line}"

    message = _alert_message(
        prefix, summary, _investigation_lines(incident, policy_name), runbook_section
    )
    try:
        send_channel_message(DISCORD_ONCALL_CHANNEL_ID, DISCORD_BOT_TOKEN, message)
    except Exception:
        logger.exception("Failed to post alert %s to Discord", alert_id)

    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Discord interaction helpers
# ---------------------------------------------------------------------------


def _interaction_response(rtype: int, content: str = "", **extra) -> dict:
    if rtype == _PONG:
        return {"type": _PONG}
    return {"type": rtype, "data": {"content": content, **extra}}


def _end_of_week_utc() -> datetime:
    today = date.today()
    days_until_sunday = (6 - today.weekday()) % 7 or 7
    end = today + timedelta(days=days_until_sunday)
    return datetime(end.year, end.month, end.day, 23, 59, 59, tzinfo=UTC)


@app.post("/discord/interactions")
async def discord_interactions(request: Request):
    body = await request.body()
    sig = request.headers.get("X-Signature-Ed25519", "")
    ts = request.headers.get("X-Signature-Timestamp", "")
    if not verify_discord_request(DISCORD_PUBLIC_KEY, sig, ts, body):
        return Response(status_code=401)

    payload = await request.json()
    itype = payload.get("type")

    if itype == _PING:
        return _interaction_response(_PONG)

    if itype == _APPLICATION_COMMAND:
        return await _handle_command(request, payload)

    if itype == _MODAL_SUBMIT:
        return await _handle_modal_submit(request, payload)

    return _interaction_response(_MESSAGE, "Unknown interaction type.")


async def _handle_command(request: Request, payload: dict) -> dict:
    db = request.app.state.db
    name = payload["data"]["name"]
    member = payload.get("member", {})
    user = member.get("user", {})
    user_id = user.get("id", "")
    username = user.get("username", "")
    display_name = user.get("global_name") or username

    if name == "register":
        opts = {o["name"]: o["value"] for o in payload["data"].get("options", [])}
        github_handle = opts["github_handle"]
        register_user(db, user_id, display_name, username, github_handle)
        return _interaction_response(
            _MESSAGE,
            f"Registered **{display_name}** (GitHub: `{github_handle}`) in the oncall system.",
        )

    if name == "oncall":
        subcommand = payload["data"]["options"][0]
        sub_name = subcommand["name"]

        if sub_name == "who":
            oncall = get_current_oncall(db)
            if not oncall:
                return _interaction_response(
                    _MESSAGE, "No oncall set — run `/oncall set` to assign someone."
                )
            oncall_user = get_user(db, oncall["user_id"])
            until_dt = datetime.fromisoformat(oncall["until"])
            name_str = oncall_user["name"] if oncall_user else oncall["user_id"]
            return _interaction_response(
                _MESSAGE,
                f"**Current oncall:** {name_str} — until {format_ts(until_dt)}",
            )

        if sub_name == "set":
            opts = {o["name"]: o["value"] for o in subcommand.get("options", [])}
            target_user_id = opts["user"]
            resolved_users = payload["data"].get("resolved", {}).get("users", {})
            target_info = resolved_users.get(target_user_id, {})
            target_name = target_info.get("global_name") or target_info.get(
                "username", target_user_id
            )

            if "until" in opts:
                y, m, d = (int(p) for p in opts["until"].split("-"))
                until_dt = datetime(y, m, d, 23, 59, 59, tzinfo=UTC)
            else:
                until_dt = _end_of_week_utc()

            set_current_oncall(db, target_user_id, until_dt)
            return _interaction_response(
                _MESSAGE,
                f"**{target_name}** is now oncall until {format_ts(until_dt)}",
            )

    if name == "ack":
        alert_id = payload["data"]["options"][0]["value"]
        old = ack_alert(db, alert_id, user_id)
        if old is None:
            return _interaction_response(_MESSAGE, f"Alert `{alert_id}` not found.")
        return _interaction_response(
            _MESSAGE, f"✓ Acknowledged by **{display_name}** — escalation stopped."
        )

    if name == "resolve":
        alert_id = payload["data"]["options"][0]["value"]
        old = resolve_alert(db, alert_id)
        if old is None:
            return _interaction_response(_MESSAGE, f"Alert `{alert_id}` not found.")
        if not old.get("runbook_found", True):
            return _interaction_response(
                _MESSAGE,
                "✓ Resolved. No runbook matched this alert — run `/runbook add` to capture the fix.",  # noqa: E501
            )
        return _interaction_response(_MESSAGE, "✓ Resolved.")

    if name == "runbook":
        subcommand = payload["data"]["options"][0]
        if subcommand["name"] == "add":
            return {
                "type": _MODAL,
                "data": {
                    "custom_id": "runbook_add_modal",
                    "title": "Add Runbook",
                    "components": [
                        {
                            "type": 1,
                            "components": [
                                {
                                    "type": 4,
                                    "custom_id": "policy_name",
                                    "label": "Alert policy name",
                                    "style": 1,
                                    "placeholder": "feed-low-fulfillment",
                                    "required": True,
                                }
                            ],
                        },
                        {
                            "type": 1,
                            "components": [
                                {
                                    "type": 4,
                                    "custom_id": "title",
                                    "label": "Title",
                                    "style": 1,
                                    "placeholder": "ES Storage > 80%",
                                    "required": True,
                                }
                            ],
                        },
                        {
                            "type": 1,
                            "components": [
                                {
                                    "type": 4,
                                    "custom_id": "content",
                                    "label": "Content (Markdown)",
                                    "style": 2,
                                    "placeholder": "## Likely cause\n...\n\n## Steps\n1. ...",
                                    "required": True,
                                    "max_length": 3000,
                                }
                            ],
                        },
                    ],
                },
            }

    return _interaction_response(_MESSAGE, f"Unknown command: {name}")


async def _handle_modal_submit(request: Request, payload: dict) -> dict:
    if payload["data"]["custom_id"] != "runbook_add_modal":
        return _interaction_response(_MESSAGE, "Unknown modal.")

    fields = {
        c["components"][0]["custom_id"]: c["components"][0]["value"]
        for c in payload["data"]["components"]
    }
    submitter = payload.get("member", {}).get("user") or payload.get("user", {})
    _schedule_finalize(
        db=request.app.state.db,
        interaction_token=payload["token"],
        submitter_user_id=submitter.get("id", ""),
        policy_name=fields["policy_name"],
        title=fields["title"],
        content=fields["content"],
    )
    return {"type": _DEFERRED_MESSAGE}


def _schedule_finalize(**kwargs) -> None:
    """Kick off the background finalize task.

    Wrapped in its own function so tests can patch this instead of
    wrestling with asyncio.create_task and unawaited coroutines.
    """
    asyncio.create_task(_finalize_runbook_pr(**kwargs))


def _reviewer_handles(db, submitter_user_id: str) -> list[str]:
    handles = []
    for user in list_registered_users(db):
        if user["user_id"] == submitter_user_id:
            continue
        handle = user.get("github_handle")
        if handle:
            handles.append(handle)
    return handles


def _followup(interaction_token: str, content: str) -> None:
    try:
        edit_original_interaction_response(DISCORD_APPLICATION_ID, interaction_token, content)
    except Exception:
        logger.exception("Failed to send Discord follow-up")


async def _finalize_runbook_pr(
    db,
    interaction_token: str,
    submitter_user_id: str,
    policy_name: str,
    title: str,
    content: str,
) -> None:
    try:
        pr = create_runbook_pr(GITHUB_TOKEN, policy_name, title, content)
    except Exception:
        logger.exception("Failed to create runbook PR")
        _followup(interaction_token, "Failed to open PR — check logs.")
        return

    pr_url = pr["html_url"]
    warnings: list[str] = []

    reviewers = _reviewer_handles(db, submitter_user_id)
    if reviewers:
        try:
            request_pr_reviewers(GITHUB_TOKEN, pr["number"], reviewers)
        except Exception:
            logger.exception("Failed to request reviewers for PR %s", pr_url)
            warnings.append("couldn't attach reviewers")

    try:
        item_id = add_pr_to_project(GITHUB_TOKEN, RUNBOOK_PROJECT_ID, pr["node_id"])
        set_project_item_status(
            GITHUB_TOKEN,
            RUNBOOK_PROJECT_ID,
            item_id,
            RUNBOOK_STATUS_FIELD_ID,
            RUNBOOK_STATUS_INREVIEW_OPTION_ID,
        )
    except Exception:
        logger.exception("Failed to attach PR %s to project", pr_url)
        warnings.append("couldn't attach to project")

    if warnings:
        message = (
            f"⚠ Runbook PR opened: {pr_url} — but "
            + " and ".join(warnings)
            + ". Please fix manually."
        )
    else:
        message = f"✓ Runbook PR opened: {pr_url}"
    _followup(interaction_token, message)

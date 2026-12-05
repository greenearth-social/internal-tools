import json
import os
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


GCP_CRITICAL_PAYLOAD = {
    "incident": {
        "incident_id": "inc-abc123",
        "policy_name": "ES Disk Usage Exceeding Capacity",
        "condition_name": "Disk Uitlization Above 85%",
        "severity": "CRITICAL",
        "state": "open",
        "started_at": 1723320000,
        "summary": "Storage at 85%",
    }
}

GCP_WARNING_PAYLOAD = {
    "incident": {
        "incident_id": "inc-warn01",
        "policy_name": "feed-low-fulfillment",
        "condition_name": "Generic Task - feed.snapshot.posts_fulfilled_ratio",
        "severity": "WARNING",
        "state": "open",
        "started_at": 1723320000,
        "summary": "Feed fulfillment below 50%",
    }
}

GCP_CLOSED_PAYLOAD = {
    "incident": {
        "incident_id": "inc-abc123",
        "condition_name": "ES Storage > 80%",
        "severity": "CRITICAL",
        "state": "closed",
        "started_at": 1723320000,
        "summary": "Resolved",
    }
}


def test_alert_critical_posts_to_discord_and_stores(client, mock_db):
    oncall_doc = MagicMock()
    oncall_doc.exists = True
    oncall_doc.to_dict.return_value = {"user_id": "uid1", "until": "2029-08-15T23:59:59+00:00"}
    user_doc = MagicMock()
    user_doc.exists = True
    user_doc.to_dict.return_value = {"name": "Inseon", "discord_handle": "inthree3"}
    mock_db.collection.return_value.document.return_value.get.side_effect = [oncall_doc, user_doc]

    with (
        patch(
            "app.fetch_runbook", return_value=(True, "## Steps\n1. Check storage.")
        ) as mock_fetch,
        patch("app.send_channel_message") as mock_send,
        patch("app.create_alert") as mock_create,
    ):
        response = client.post("/alert", json=GCP_CRITICAL_PAYLOAD)

    assert response.status_code == 200
    mock_send.assert_called_once()
    sent_content = mock_send.call_args[0][2]
    assert "CRITICAL" in sent_content
    assert "Inseon" in sent_content
    assert "inc-abc123" in sent_content
    assert "ES Disk Usage Exceeding Capacity" in sent_content
    assert (
        "Runbook: https://github.com/greenearth-social/internal-tools/blob/main/oncall/runbooks/es-disk-usage-exceeding-capacity.md"
        in sent_content
    )
    mock_fetch.assert_called_once_with("ES Disk Usage Exceeding Capacity", "main")
    mock_create.assert_called_once()
    assert mock_create.call_args[0][2] == "ES Disk Usage Exceeding Capacity"


def test_alert_warning_posts_without_mention_no_firestore(client, mock_db):
    with (
        patch("app.fetch_runbook", return_value=(False, "")),
        patch("app.send_channel_message") as mock_send,
        patch("app.create_alert") as mock_create,
    ):
        response = client.post("/alert", json=GCP_WARNING_PAYLOAD)

    assert response.status_code == 200
    mock_send.assert_called_once()
    sent_content = mock_send.call_args[0][2]
    assert "WARNING" in sent_content
    assert "@" not in sent_content
    assert "Service: `greenearth-api-prod`" in sent_content
    assert "Resource:" not in sent_content
    assert "Alert details:" not in sent_content
    mock_create.assert_not_called()


@pytest.mark.parametrize(
    ("severity", "service_name"),
    [("WARNING", "megastream-ingest-prod"), ("CRITICAL", "greenearth-api-prod")],
)
def test_alert_posts_service_and_link_for_shared_policy(client, mock_db, severity, service_name):
    policy = "Persistent Service Memory High"
    url = "https://console.cloud.google.com/monitoring/alerting/incidents/inc-warn01?project=prod"
    incident = {
        **GCP_WARNING_PAYLOAD["incident"],
        "policy_name": policy,
        "severity": severity,
        "summary": "Memory utilization exceeded threshold",
        "resource": {"type": "cloud_run_revision", "labels": {"service_name": service_name}},
        "metric": {"labels": {"service_name": "fallback-service"}},
        "policy_user_labels": {"service_name": "policy-service"},
        "url": url,
    }

    with (
        patch(
            "app.get_current_oncall",
            return_value={"user_id": "uid1", "until": "2026-08-15T23:59:59+00:00"},
        ),
        patch("app.get_user", return_value={"name": "Inseon"}),
        patch("app.fetch_runbook", return_value=(True, "## Steps")) as mock_fetch,
        patch("app.send_channel_message") as mock_send,
        patch("app.create_alert") as mock_create,
    ):
        response = client.post("/alert", json={"incident": incident})

    assert response.status_code == 200
    mock_send.assert_called_once()
    content = mock_send.call_args.args[2]
    assert f"**[{severity}]** {policy}" in content
    assert (
        f"Alert ID: `inc-warn01` | {incident['summary']}\n"
        f"Service: `{service_name}`\n"
        f"Alert details: <{url}>\n\n"
        "Runbook: https://github.com/greenearth-social/internal-tools/blob/main/"
        "oncall/runbooks/persistent-service-memory-high.md"
    ) in content
    mock_fetch.assert_called_once_with(policy, "main")

    if severity == "CRITICAL":
        assert "`/ack inc-warn01`" in content
        mock_create.assert_called_once_with(
            mock_db,
            "inc-warn01",
            policy,
            "critical",
            True,
            datetime.fromtimestamp(incident["started_at"], tz=UTC),
        )
    else:
        assert "`/ack inc-warn01`" not in content
        mock_create.assert_not_called()


@pytest.mark.parametrize(
    ("policy_name", "resource_type", "metric", "policy_labels", "expected_service"),
    [
        (
            "api-5xx-error-rate-high",
            "prometheus_target",
            {"type": "run.googleapis.com/request_count", "labels": {"value": "5.2"}},
            {},
            "greenearth-api-prod",
        ),
        (
            "API 5xx Error Rate High",
            "prometheus_target",
            {},
            {},
            "greenearth-api-prod",
        ),
        (
            "low-candidate-generator-fill-share",
            "prometheus_target",
            {"labels": {"generator_name": "llm_query_vector", "value": "0"}},
            {},
            "greenearth-api-prod",
        ),
        (
            "feed-low-fulfillment",
            "generic_task",
            {"type": "custom.googleapis.com/greenearth-api/feed.snapshot.posts_fulfilled_ratio"},
            {},
            "greenearth-api-prod",
        ),
        (
            "api-5xx-error-rate-high",
            "prometheus_target",
            {},
            {"service_name": "greenearth-api-stage"},
            "greenearth-api-stage",
        ),
    ],
)
def test_alert_identifies_service_after_aggregation(
    client, policy_name, resource_type, metric, policy_labels, expected_service
):
    url = "https://console.cloud.google.com/monitoring/alerting/incidents/inc-warn01?project=prod"
    incident = {
        **GCP_WARNING_PAYLOAD["incident"],
        "policy_name": policy_name,
        "metric": metric,
        "resource": {"type": resource_type},
        "policy_user_labels": policy_labels,
        "url": url,
    }
    with (
        patch("app.fetch_runbook", return_value=(False, "")),
        patch("app.send_channel_message") as mock_send,
    ):
        response = client.post("/alert", json={"incident": incident})

    assert response.status_code == 200
    mock_send.assert_called_once()
    content = mock_send.call_args.args[2]
    assert f"Service: `{expected_service}`\nAlert details: <{url}>" in content


@pytest.mark.parametrize(
    ("severity", "summary"),
    [("CRITICAL", "Memory utilization exceeded. " * 80), ("WARNING", "🚀" * 1200)],
)
def test_long_alert_reaches_discord_with_service_and_link(client, severity, summary):
    url = "https://console.cloud.google.com/monitoring/alerting/incidents/inc-warn01?project=prod"
    incident = {
        **GCP_WARNING_PAYLOAD["incident"],
        "policy_name": "persistent-service-memory-high",
        "severity": severity,
        "summary": summary,
        "resource": {
            "type": "cloud_run_revision",
            "labels": {"service_name": "jetstream-ingest-prod"},
        },
        "url": url,
    }
    accepted = []

    def discord_post(request_url, *, headers, json):
        content = json["content"]
        over_limit = len(content.encode("utf-16-le")) // 2 > 2000
        if not over_limit:
            accepted.append(content)
        return httpx.Response(
            400 if over_limit else 200, request=httpx.Request("POST", request_url)
        )

    with (
        patch("app.fetch_runbook", return_value=(True, "## Steps")),
        patch(
            "app.get_current_oncall",
            return_value={"user_id": "uid1", "until": "2026-08-15T23:59:59+00:00"},
        ),
        patch("app.get_user", return_value={"name": "Inseon"}),
        patch("app.create_alert"),
        patch("discord_utils.httpx.post", side_effect=discord_post) as mock_post,
    ):
        response = client.post("/alert", json={"incident": incident})

    assert response.json() == {"status": "ok"}
    mock_post.assert_called_once()
    (content,) = accepted
    assert f"**[{severity}]** persistent-service-memory-high" in content
    assert f"Alert ID: `inc-warn01` | {summary[:20]}" in content
    assert f"…\nService: `jetstream-ingest-prod`\nAlert details: <{url}>" in content
    assert "oncall/runbooks/persistent-service-memory-high.md" in content
    if severity == "CRITICAL":
        assert "`/ack inc-warn01`" in content


@pytest.mark.parametrize(
    ("metadata", "expected_line"),
    [
        (
            {
                "resource": {"type": "generic_task", "labels": {"job": "megastream-ingest"}},
                "metric": {"labels": {"service_name": "greenearth-api"}},
            },
            "Service: `greenearth-api`",
        ),
        (
            {
                "resource": {"type": "generic_task", "labels": {"job": "megastream-ingest"}},
                "metric": {"labels": {"service_name": " "}},
            },
            "Service: `megastream-ingest`",
        ),
        (
            {
                "resource": {"type": "prometheus_target", "labels": {"job": "exporter"}},
                "metric": {"labels": {"cluster": "greenearth-stage-cluster"}},
                "resource_display_name": "exporter-123",
            },
            "Resource: `greenearth-stage-cluster`",
        ),
        (
            {
                "resource": {"labels": None},
                "metric": {"labels": "invalid"},
                "resource_display_name": " Elasticsearch node ",
                "resource_name": "elasticsearch-0",
            },
            "Resource: `Elasticsearch node`",
        ),
        (
            {"resource": None, "resource_display_name": 42, "resource_name": "elasticsearch-0"},
            "Resource: `elasticsearch-0`",
        ),
        ({"resource": [], "metric": "invalid", "resource_name": " "}, None),
        ({}, None),
    ],
)
def test_alert_handles_fallback_resource_metadata(client, metadata, expected_line):
    url = "https://console.cloud.google.com/monitoring/alerting/incidents/inc-warn01?project=prod"
    incident = {
        **GCP_WARNING_PAYLOAD["incident"],
        "policy_name": "Unknown policy",
        **metadata,
        "url": url,
    }
    with (
        patch("app.fetch_runbook", return_value=(False, "")),
        patch("app.send_channel_message") as mock_send,
    ):
        response = client.post("/alert", json={"incident": incident})

    assert response.status_code == 200
    mock_send.assert_called_once()
    lines = mock_send.call_args.args[2].splitlines()
    identity_lines = [line for line in lines if line.startswith(("Service:", "Resource:"))]
    assert identity_lines == ([expected_line] if expected_line else [])
    assert f"Alert details: <{url}>" in lines


@pytest.mark.parametrize(
    "url",
    [
        None,
        123,
        " ",
        "http://console.cloud.google.com/monitoring/alerting/incidents/id",
        "https://console.cloud.google.com.example.org/monitoring/alerting/incidents/id",
        "https://console.cloud.google.com@other.example/monitoring/alerting/incidents/id",
        "https://console.cloud.google.com/monitoring/alerting/incidents/>id",
        "https://[broken",
    ],
)
def test_alert_omits_invalid_details_link(client, url):
    incident = {
        **GCP_WARNING_PAYLOAD["incident"],
        "resource": {"labels": {"service_name": "greenearth-api-prod"}},
        "url": url,
    }
    with (
        patch("app.fetch_runbook", return_value=(False, "")),
        patch("app.send_channel_message") as mock_send,
    ):
        response = client.post("/alert", json={"incident": incident})

    assert response.status_code == 200
    mock_send.assert_called_once()
    content = mock_send.call_args.args[2]
    assert "Service: `greenearth-api-prod`" in content
    assert "Alert details:" not in content


@pytest.mark.parametrize(
    ("policy_name", "condition_name", "filename"),
    [
        (
            "feed-low-fulfillment",
            "Generic Task - feed.snapshot.posts_fulfilled_ratio",
            "feed-low-fulfillment.md",
        ),
        (
            "low-candidate-generator-fill-share",
            "low candidate generator fill share",
            "low-candidate-generator-fill-share.md",
        ),
        (
            "ES Disk Usage Exceeding Capacity",
            "Disk Uitlization Above 85%",
            "es-disk-usage-exceeding-capacity.md",
        ),
        ("feeds-degraded", "Feed render failures", "feeds-degraded.md"),
    ],
)
def test_alert_fetches_existing_runbook_by_policy_name(
    client, policy_name, condition_name, filename
):
    # Different policy and condition names must still resolve the checked-in runbook.
    payload = {
        "incident": {
            **GCP_WARNING_PAYLOAD["incident"],
            "policy_name": policy_name,
            "condition_name": condition_name,
        }
    }
    runbook = (Path(__file__).parent / "runbooks" / filename).read_text()
    mock_response = MagicMock(status_code=200, text=runbook)
    with (
        patch("runbooks.httpx.get", return_value=mock_response) as mock_get,
        patch("app.send_channel_message") as mock_send,
    ):
        response = client.post("/alert", json=payload)

    assert response.status_code == 200
    mock_get.assert_called_once_with(
        f"https://raw.githubusercontent.com/greenearth-social/internal-tools/main/oncall/runbooks/{filename}",
        timeout=5.0,
    )
    sent_content = mock_send.call_args[0][2]
    assert policy_name in sent_content
    assert (
        f"Runbook: https://github.com/greenearth-social/internal-tools/blob/main/oncall/runbooks/{filename}"
        in sent_content
    )
    assert "alert_id:" not in sent_content


def test_alert_falls_back_to_condition_name_when_policy_name_missing(client):
    incident = {**GCP_WARNING_PAYLOAD["incident"]}
    del incident["policy_name"]
    with (
        patch("app.fetch_runbook", return_value=(False, "")) as mock_fetch,
        patch("app.send_channel_message") as mock_send,
    ):
        response = client.post("/alert", json={"incident": incident})

    assert response.status_code == 200
    mock_fetch.assert_called_once_with(incident["condition_name"], "main")
    assert incident["condition_name"] in mock_send.call_args[0][2]


def test_alert_closed_is_ignored(client):
    with patch("app.send_channel_message") as mock_send:
        response = client.post("/alert", json=GCP_CLOSED_PAYLOAD)
    assert response.status_code == 200
    mock_send.assert_not_called()


def test_alert_critical_no_oncall_posts_without_mention(client, mock_db):
    oncall_doc = MagicMock()
    oncall_doc.exists = False
    mock_db.collection.return_value.document.return_value.get.return_value = oncall_doc

    with (
        patch("app.fetch_runbook", return_value=(False, "")),
        patch("app.send_channel_message") as mock_send,
        patch("app.create_alert"),
    ):
        response = client.post("/alert", json=GCP_CRITICAL_PAYLOAD)

    assert response.status_code == 200
    sent_content = mock_send.call_args[0][2]
    assert "no oncall set" in sent_content


def test_alert_critical_oncall_user_missing_still_alerts(client, mock_db):
    """Test that missing user doc doesn't crash /alert CRITICAL path — falls back to user_id."""
    oncall_val = {"user_id": "uid-missing", "until": "2026-08-15T23:59:59+00:00"}
    with (
        patch("app.get_current_oncall", return_value=oncall_val),
        patch("app.get_user", return_value=None),
        patch("app.fetch_runbook", return_value=(False, "")),
        patch("app.send_channel_message") as mock_send,
        patch("app.create_alert"),
    ):
        response = client.post("/alert", json=GCP_CRITICAL_PAYLOAD)

    assert response.status_code == 200
    mock_send.assert_called_once()
    sent_content = mock_send.call_args[0][2]
    assert "CRITICAL" in sent_content
    assert "uid-missing" in sent_content  # Falls back to user_id when user doc is None


# ---------------------------------------------------------------------------
# Discord interactions tests
# ---------------------------------------------------------------------------

DISCORD_PUBLIC_KEY = os.environ["GE_DISCORD_PUBLIC_KEY"]


def _discord_headers(body: bytes) -> dict:
    # For tests we bypass real Ed25519 by patching verify_discord_request
    return {
        "X-Signature-Ed25519": "aa" * 64,
        "X-Signature-Timestamp": "1234567890",
    }


PING_PAYLOAD = {"type": 1}

REGISTER_PAYLOAD = {
    "type": 2,
    "data": {
        "name": "register",
        "options": [{"name": "github_handle", "value": "inseon-hwang"}],
    },
    "member": {"user": {"id": "uid1", "username": "inthree3", "global_name": "Inseon"}},
}

ONCALL_WHO_PAYLOAD = {
    "type": 2,
    "data": {
        "name": "oncall",
        "options": [{"name": "who", "type": 1, "options": []}],
    },
    "member": {"user": {"id": "uid1", "username": "inthree3", "global_name": "Inseon"}},
}

ONCALL_SET_PAYLOAD = {
    "type": 2,
    "data": {
        "name": "oncall",
        "options": [
            {
                "name": "set",
                "type": 1,
                "options": [
                    {"name": "user", "value": "uid2"},
                    {"name": "until", "value": "2026-08-15"},
                ],
            }
        ],
        "resolved": {
            "users": {"uid2": {"id": "uid2", "username": "raindrift", "global_name": "Ian"}},
        },
    },
    "member": {"user": {"id": "uid1", "username": "inthree3", "global_name": "Inseon"}},
}

ONCALL_LIST_PAYLOAD = {
    "type": 2,
    "data": {
        "name": "oncall",
        "options": [{"name": "list", "type": 1, "options": []}],
    },
    "member": {"user": {"id": "uid1", "username": "inthree3", "global_name": "Inseon"}},
}


def _post_interaction(client, payload):
    body = json.dumps(payload).encode()
    with patch("app.verify_discord_request", return_value=True):
        return client.post(
            "/discord/interactions",
            content=body,
            headers={**_discord_headers(body), "Content-Type": "application/json"},
        )


def test_discord_ping_returns_pong(client):
    response = _post_interaction(client, PING_PAYLOAD)
    assert response.status_code == 200
    assert response.json()["type"] == 1


def test_discord_invalid_signature_returns_401(client):
    body = json.dumps(PING_PAYLOAD).encode()
    with patch("app.verify_discord_request", return_value=False):
        response = client.post(
            "/discord/interactions",
            content=body,
            headers={**_discord_headers(body), "Content-Type": "application/json"},
        )
    assert response.status_code == 401


def test_register_stores_user_and_replies(client, mock_db):
    with patch("app.register_user") as mock_reg:
        response = _post_interaction(client, REGISTER_PAYLOAD)
    assert response.status_code == 200
    data = response.json()
    assert data["type"] == 4
    assert "Inseon" in data["data"]["content"]
    assert "inseon-hwang" in data["data"]["content"]
    mock_reg.assert_called_once_with(mock_db, "uid1", "Inseon", "inthree3", "inseon-hwang")


def test_oncall_who_no_oncall_set(client, mock_db):
    mock_db.collection.return_value.document.return_value.get.return_value.exists = False
    response = _post_interaction(client, ONCALL_WHO_PAYLOAD)
    assert response.status_code == 200
    assert "no oncall" in response.json()["data"]["content"].lower()


def test_oncall_who_shows_next_in_line(client, mock_db):
    oncall = {
        "user_id": "uid2",
        "until": "2029-08-15T23:59:59+00:00",
        "rotation_queue": ["uid3", "uid1"],
    }
    user_ian = {"name": "Ian", "discord_handle": "raindrift"}
    user_max = {"name": "Max", "discord_handle": "maxdisc"}

    with (
        patch("app.get_current_oncall", return_value=oncall),
        patch("app.get_user", side_effect=lambda db, uid: user_ian if uid == "uid2" else user_max),
    ):
        response = _post_interaction(client, ONCALL_WHO_PAYLOAD)

    assert response.status_code == 200
    content = response.json()["data"]["content"]
    assert "Current oncall:** Ian" in content
    assert "Next in line:** Max" in content


def test_oncall_set_unregistered_user_fails(client, mock_db):
    with (
        patch("app.get_user", return_value=None),
        patch("app.set_current_oncall") as mock_set,
    ):
        response = _post_interaction(client, ONCALL_SET_PAYLOAD)

    assert response.status_code == 200
    content = response.json()["data"]["content"]
    assert "not registered in the oncall system" in content
    assert "/register" in content
    mock_set.assert_not_called()


def test_oncall_set_stores_and_replies(client, mock_db):
    user_ian = {"name": "Ian", "discord_handle": "raindrift", "github_handle": "ian-gh"}
    user_max = {"name": "Max", "discord_handle": "maxdisc", "github_handle": "max-gh"}

    with (
        patch("app.get_user", side_effect=lambda db, uid: user_ian if uid == "uid2" else user_max),
        patch("app.sync_rotation_queue", return_value=["uid3", "uid1"]),
        patch("app.set_current_oncall") as mock_set,
    ):
        response = _post_interaction(client, ONCALL_SET_PAYLOAD)

    assert response.status_code == 200
    data = response.json()
    assert data["type"] == 4
    assert "Ian" in data["data"]["content"]
    assert "Next in line: **Max**" in data["data"]["content"]
    mock_set.assert_called_once()
    args = mock_set.call_args[0]
    kwargs = mock_set.call_args[1]
    assert args[1] == "uid2"
    assert args[2].year == 2026 and args[2].month == 8 and args[2].day == 15
    assert kwargs.get("rotation_queue") == ["uid3", "uid1"]


def test_oncall_list_empty(client, mock_db):
    with patch("app.list_registered_users", return_value=[]):
        response = _post_interaction(client, ONCALL_LIST_PAYLOAD)

    assert response.status_code == 200
    content = response.json()["data"]["content"]
    assert "No registered oncall engineers" in content
    assert "/register" in content


def test_oncall_list_with_current_and_upcoming_sequence(client, mock_db):
    users = [
        {
            "user_id": "uid1",
            "name": "Inseon",
            "discord_handle": "inthree3",
            "github_handle": "inseon-hwang",
        },
        {
            "user_id": "uid2",
            "name": "Ian",
            "discord_handle": "raindrift",
            "github_handle": "ian-gh",
        },
        {"user_id": "uid3", "name": "Max", "discord_handle": "maxdisc", "github_handle": "max-gh"},
    ]
    current = {
        "user_id": "uid1",
        "until": "2029-08-15T23:59:59+00:00",
        "rotation_queue": ["uid2", "uid3"],
    }
    with (
        patch("app.list_registered_users", return_value=users),
        patch("app.get_current_oncall", return_value=current),
    ):
        response = _post_interaction(client, ONCALL_LIST_PAYLOAD)

    assert response.status_code == 200
    content = response.json()["data"]["content"]
    assert "Current Oncall:" in content
    assert "Inseon" in content
    assert "@inthree3" in content
    assert "inseon-hwang" in content
    assert "Upcoming Rotation Sequence:" in content
    assert "1. **Ian** (@raindrift | GitHub: `ian-gh`)" in content
    assert "2. **Max** (@maxdisc | GitHub: `max-gh`)" in content


ACK_PAYLOAD = {
    "type": 2,
    "data": {
        "name": "ack",
        "options": [{"name": "alert_id", "value": "inc-abc123"}],
    },
    "member": {"user": {"id": "uid1", "username": "inthree3", "global_name": "Inseon"}},
}

RESOLVE_PAYLOAD_WITH_RUNBOOK = {
    "type": 2,
    "data": {
        "name": "resolve",
        "options": [{"name": "alert_id", "value": "inc-abc123"}],
    },
    "member": {"user": {"id": "uid1", "username": "inthree3", "global_name": "Inseon"}},
}

RESOLVE_PAYLOAD_NO_RUNBOOK = {
    "type": 2,
    "data": {
        "name": "resolve",
        "options": [{"name": "alert_id", "value": "inc-abc123"}],
    },
    "member": {"user": {"id": "uid1", "username": "inthree3", "global_name": "Inseon"}},
}


def test_ack_updates_alert_and_replies(client, mock_db):
    ack_val = {"status": "open", "policy_name": "es-storage-high"}
    with patch("app.ack_alert", return_value=ack_val) as mock_ack:
        response = _post_interaction(client, ACK_PAYLOAD)
    assert response.status_code == 200
    content = response.json()["data"]["content"]
    assert "Acknowledged" in content
    assert "Inseon" in content
    mock_ack.assert_called_once_with(mock_db, "inc-abc123", "uid1")


def test_ack_unknown_alert_replies_gracefully(client, mock_db):
    with patch("app.ack_alert", return_value=None):
        response = _post_interaction(client, ACK_PAYLOAD)
    assert response.status_code == 200
    assert "not found" in response.json()["data"]["content"].lower()


def test_resolve_with_runbook_confirms(client, mock_db):
    with patch("app.resolve_alert", return_value={"status": "acked", "runbook_found": True}):
        response = _post_interaction(client, RESOLVE_PAYLOAD_WITH_RUNBOOK)
    assert response.status_code == 200
    assert "Resolved" in response.json()["data"]["content"]
    assert "runbook add" not in response.json()["data"]["content"]


def test_resolve_without_runbook_prompts_add(client, mock_db):
    with patch("app.resolve_alert", return_value={"status": "acked", "runbook_found": False}):
        response = _post_interaction(client, RESOLVE_PAYLOAD_NO_RUNBOOK)
    assert response.status_code == 200
    assert "/runbook add" in response.json()["data"]["content"]


# ---------------------------------------------------------------------------
# /runbook add modal + modal submit tests
# ---------------------------------------------------------------------------

RUNBOOK_ADD_PAYLOAD = {
    "type": 2,
    "data": {
        "name": "runbook",
        "options": [{"name": "add", "type": 1, "options": []}],
    },
    "member": {"user": {"id": "uid1", "username": "inthree3", "global_name": "Inseon"}},
}

MODAL_SUBMIT_PAYLOAD = {
    "type": 5,
    "token": "int_token_abc",
    "data": {
        "custom_id": "runbook_add_modal",
        "components": [
            {"type": 1, "components": [{"custom_id": "policy_name", "value": "es-storage-high"}]},
            {"type": 1, "components": [{"custom_id": "title", "value": "ES Storage > 80%"}]},
            {"type": 1, "components": [{"custom_id": "content", "value": "## Steps\n1. Check."}]},
        ],
    },
    "member": {"user": {"id": "uid1", "username": "inthree3", "global_name": "Inseon"}},
}


def test_runbook_add_returns_modal(client):
    response = _post_interaction(client, RUNBOOK_ADD_PAYLOAD)
    assert response.status_code == 200
    data = response.json()
    assert data["type"] == 9  # MODAL
    assert data["data"]["custom_id"] == "runbook_add_modal"


def test_modal_submit_returns_deferred_and_schedules_finalize(client, mock_db):
    with patch("app._schedule_finalize") as mock_sched:
        response = _post_interaction(client, MODAL_SUBMIT_PAYLOAD)

    assert response.status_code == 200
    assert response.json() == {"type": 5}  # DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE
    mock_sched.assert_called_once_with(
        db=mock_db,
        interaction_token="int_token_abc",
        submitter_user_id="uid1",
        policy_name="es-storage-high",
        title="ES Storage > 80%",
        content="## Steps\n1. Check.",
    )


# ---------------------------------------------------------------------------
# _finalize_runbook_pr tests
# ---------------------------------------------------------------------------

import asyncio  # noqa: E402

import app as app_module  # noqa: E402

_PR_RESULT = {
    "html_url": "https://github.com/greenearth-social/internal-tools/pull/42",
    "node_id": "PR_kwDO_abc",
    "number": 42,
}

_USERS = [
    {
        "user_id": "uid1",
        "name": "Inseon",
        "discord_handle": "inthree3",
        "github_handle": "inseon-hwang",
    },
    {"user_id": "uid2", "name": "Ian", "discord_handle": "raindrift", "github_handle": "ian-gh"},
    {"user_id": "uid3", "name": "Max", "discord_handle": "maxdisc", "github_handle": "max-gh"},
]


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _finalize(mock_db, submitter_user_id="uid1"):
    return app_module._finalize_runbook_pr(
        db=mock_db,
        interaction_token="int_token_abc",
        submitter_user_id=submitter_user_id,
        policy_name="es-storage-high",
        title="ES Storage > 80%",
        content="## Steps\n1. Check.",
    )


def test_finalize_happy_path_posts_success(mock_db):
    with (
        patch("app.create_runbook_pr", return_value=_PR_RESULT) as mock_pr,
        patch("app.list_registered_users", return_value=_USERS),
        patch("app.request_pr_reviewers") as mock_reviewers,
        patch("app.edit_original_interaction_response") as mock_edit,
    ):
        _run(_finalize(mock_db))

    mock_pr.assert_called_once()
    mock_reviewers.assert_called_once_with(os.environ["GE_GITHUB_TOKEN"], 42, ["ian-gh", "max-gh"])
    mock_edit.assert_called_once()
    followup_content = mock_edit.call_args.args[2]
    assert followup_content.startswith("✓ Runbook PR opened:")
    assert _PR_RESULT["html_url"] in followup_content


def test_finalize_excludes_submitter_from_reviewers(mock_db):
    with (
        patch("app.create_runbook_pr", return_value=_PR_RESULT),
        patch("app.list_registered_users", return_value=_USERS),
        patch("app.request_pr_reviewers") as mock_reviewers,
        patch("app.edit_original_interaction_response"),
    ):
        _run(_finalize(mock_db, submitter_user_id="uid2"))  # Ian submits

    mock_reviewers.assert_called_once_with(
        os.environ["GE_GITHUB_TOKEN"], 42, ["inseon-hwang", "max-gh"]
    )


def test_finalize_pr_creation_failure_reports_failure(mock_db):
    with (
        patch("app.create_runbook_pr", side_effect=RuntimeError("boom")),
        patch("app.request_pr_reviewers") as mock_reviewers,
        patch("app.edit_original_interaction_response") as mock_edit,
    ):
        _run(_finalize(mock_db))

    mock_reviewers.assert_not_called()
    mock_edit.assert_called_once()
    assert "Failed to open PR" in mock_edit.call_args.args[2]


def test_finalize_reviewer_failure_reported_but_pr_still_succeeds(mock_db):
    with (
        patch("app.create_runbook_pr", return_value=_PR_RESULT),
        patch("app.list_registered_users", return_value=_USERS),
        patch("app.request_pr_reviewers", side_effect=RuntimeError("no perms")),
        patch("app.edit_original_interaction_response") as mock_edit,
    ):
        _run(_finalize(mock_db))

    content = mock_edit.call_args.args[2]
    assert _PR_RESULT["html_url"] in content
    assert "reviewers" in content
    assert content.startswith("⚠")


def test_finalize_no_registered_users_skips_reviewer_request(mock_db):
    """Solo submitter — reviewer pool empty after filtering out submitter."""
    with (
        patch("app.create_runbook_pr", return_value=_PR_RESULT),
        patch("app.list_registered_users", return_value=[_USERS[0]]),
        patch("app.request_pr_reviewers") as mock_reviewers,
        patch("app.edit_original_interaction_response") as mock_edit,
    ):
        _run(_finalize(mock_db))

    mock_reviewers.assert_not_called()
    assert mock_edit.call_args.args[2].startswith("✓")


# ---------------------------------------------------------------------------
# /check-escalations tests
# ---------------------------------------------------------------------------


def test_check_escalations_pings_for_stale_alerts(client, mock_db):
    stale = [
        {
            "id": "inc-abc123",
            "policy_name": "ES Storage > 80%",
            "fired_at": "2026-08-10T19:00:00+00:00",
            "severity": "critical",
            "status": "open",
        }
    ]
    oncall = {"user_id": "uid1", "until": "2026-08-15T23:59:59+00:00"}

    with (
        patch("app.get_stale_alerts", return_value=stale),
        patch("app.get_current_oncall", return_value=oncall),
        patch("app.get_user", return_value={"name": "Inseon", "discord_handle": "inthree3"}),
        patch("app.send_channel_message") as mock_send,
    ):
        response = client.post("/check-escalations")

    assert response.status_code == 200
    mock_send.assert_called_once()
    content = mock_send.call_args[0][2]
    assert "inc-abc123" in content
    assert "Inseon" in content


def test_check_escalations_no_stale_alerts_sends_nothing(client, mock_db):
    with (
        patch("app.get_stale_alerts", return_value=[]),
        patch("app.send_channel_message") as mock_send,
    ):
        response = client.post("/check-escalations")
    assert response.status_code == 200
    mock_send.assert_not_called()


def test_check_rotation_endpoint_when_not_expired(client):
    with patch("app.rotate_oncall_schedule", return_value=(None, None)):
        response = client.post("/check-rotation")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "rotated": False}


def test_check_rotation_endpoint_when_rotated(client):
    new_oncall = {"user_id": "uid2", "until": "2029-08-22T23:59:59+00:00"}
    prev_oncall = {"user_id": "uid1"}
    with (
        patch("app.rotate_oncall_schedule", return_value=(new_oncall, prev_oncall)),
        patch(
            "app.get_user",
            side_effect=lambda db, uid: {"name": "Ian" if uid == "uid2" else "Inseon"},
        ),
        patch("app.send_channel_message") as mock_send,
    ):
        response = client.post("/check-rotation")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "rotated": True}
    mock_send.assert_called_once()
    msg = mock_send.call_args[0][2]
    assert "Oncall Rotation Hand-off" in msg
    assert "Inseon" in msg
    assert "Ian" in msg


def test_check_escalations_triggers_rotation_handoff(client):
    new_oncall = {"user_id": "uid2", "until": "2029-08-22T23:59:59+00:00"}
    prev_oncall = {"user_id": "uid1"}
    with (
        patch("app.rotate_oncall_schedule", return_value=(new_oncall, prev_oncall)),
        patch(
            "app.get_user",
            side_effect=lambda db, uid: {"name": "Ian" if uid == "uid2" else "Inseon"},
        ),
        patch("app.get_stale_alerts", return_value=[]),
        patch("app.send_channel_message") as mock_send,
    ):
        response = client.post("/check-escalations")

    assert response.status_code == 200
    mock_send.assert_called_once()
    msg = mock_send.call_args[0][2]
    assert "Oncall Rotation Hand-off" in msg

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

pytestmark = pytest.mark.postgres


def _seed_pilot():
    from incident_atlas.db import SessionLocal
    from incident_atlas.pilot_cli import seed

    with SessionLocal() as db:
        seed(db)


def _headers(subject: str) -> dict[str, str]:
    return {"X-Atlas-Dev-User": subject}


def _metrics_request(*, service_name: str, timestamp: datetime, value: float):
    from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
        ExportMetricsServiceRequest,
    )

    request = ExportMetricsServiceRequest()
    group = request.resource_metrics.add()
    service = group.resource.attributes.add()
    service.key = "service.name"
    service.value.string_value = service_name
    metric = group.scope_metrics.add().metrics.add()
    metric.name = "checkout.request.duration"
    metric.unit = "ms"
    point = metric.gauge.data_points.add()
    point.time_unix_nano = int(timestamp.timestamp() * 1_000_000_000)
    point.as_double = value
    label = point.attributes.add()
    label.key = "http.route"
    label.value.string_value = "/checkout"
    return request


def _record(
    db,
    *,
    incident_id: str,
    evidence_id: str,
    kind: str,
    source: str,
    at: datetime,
    payload: dict,
    service_id: str = "checkout-service",
):
    from incident_atlas.models import PilotEvidence

    db.add(
        PilotEvidence(
            id=evidence_id,
            workspace_id="payments-team",
            incident_id=incident_id,
            service_id=service_id,
            kind=kind,
            source=source,
            source_record_id=evidence_id,
            occurred_at=at,
            payload=payload,
            created_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
    )
    db.flush()


def test_workspaces_and_incidents_are_hidden_across_memberships(pg_client: TestClient) -> None:
    from incident_atlas.db import SessionLocal
    from incident_atlas.models import PilotIncident

    _seed_pilot()
    with SessionLocal() as db:
        alpha_incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "payments-team")
        )
        beta_incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "platform-team")
        )
        assert alpha_incident and beta_incident
        alpha_id, beta_id = alpha_incident.id, beta_incident.id

    alpha = pg_client.get("/api/v1/pilot/workspaces", headers=_headers("pilot.payments.viewer"))
    assert alpha.status_code == 200
    assert [row["id"] for row in alpha.json()["items"]] == ["payments-team"]
    assert (
        pg_client.get(
            f"/api/v1/pilot/workspaces/platform-team/incidents/{beta_id}",
            headers=_headers("pilot.payments.viewer"),
        ).status_code
        == 404
    )
    assert (
        pg_client.get(
            f"/api/v1/incidents/{alpha_id}", headers=_headers("pilot.payments.viewer")
        ).status_code
        == 404
    )
    assert (
        pg_client.post(
            f"/api/v1/pilot/workspaces/payments-team/incidents/{alpha_id}/investigations",
            headers=_headers("pilot.payments.viewer"),
            json={},
        ).status_code
        == 403
    )


def test_role_change_is_audited_and_revocation_applies_on_next_request(
    pg_client: TestClient,
) -> None:
    from incident_atlas.db import SessionLocal
    from incident_atlas.models import PilotIncident

    _seed_pilot()
    with SessionLocal() as db:
        incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "payments-team")
        )
        assert incident is not None
        incident_id = incident.id
        db.commit()

    updated = pg_client.put(
        "/api/v1/pilot/workspaces/payments-team/members/pilot.payments.editor",
        headers=_headers("pilot.payments.owner"),
        json={"role": "viewer"},
    )
    assert updated.status_code == 200
    denied = pg_client.post(
        f"/api/v1/pilot/workspaces/payments-team/incidents/{incident_id}/investigations",
        headers=_headers("pilot.payments.editor"),
        json={},
    )
    assert denied.status_code == 403
    audit = pg_client.get(
        "/api/v1/pilot/workspaces/payments-team/audit", headers=_headers("pilot.payments.owner")
    )
    assert audit.status_code == 200
    assert any(item["action"] == "member_role_changed" for item in audit.json()["items"])

    removed = pg_client.delete(
        "/api/v1/pilot/workspaces/payments-team/members/pilot.payments.editor",
        headers=_headers("pilot.payments.owner"),
    )
    assert removed.status_code == 204
    assert (
        pg_client.get(
            "/api/v1/pilot/workspaces/payments-team/incidents",
            headers=_headers("pilot.payments.editor"),
        ).status_code
        == 404
    )
    audit = pg_client.get(
        "/api/v1/pilot/workspaces/payments-team/audit",
        headers=_headers("pilot.payments.owner"),
    )
    assert any(item["action"] == "member_removed" for item in audit.json()["items"])

    no_owner = pg_client.put(
        "/api/v1/pilot/workspaces/payments-team/members/pilot.payments.owner",
        headers=_headers("pilot.payments.owner"),
        json={"role": "viewer"},
    )
    assert no_owner.status_code == 409


def test_saved_report_read_and_citations_work_with_live_provider_disabled(
    pg_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from incident_atlas import provider
    from incident_atlas.db import SessionLocal
    from incident_atlas.models import PilotEvidence, PilotIncident

    def provider_outage(*_args, **_kwargs):
        raise RuntimeError("simulated model-provider outage")

    monkeypatch.setattr(provider, "run_responses_inference", provider_outage)
    _seed_pilot()
    now = datetime.now(UTC)
    with SessionLocal() as db:
        incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "payments-team")
        )
        assert incident is not None
        incident_id = incident.id
        _record(
            db,
            incident_id=incident_id,
            evidence_id="deploy-one",
            kind="deploy",
            source="github",
            at=now,
            payload={"title": "Deployment succeeded", "summary": "Change deployed."},
        )
        _record(
            db,
            incident_id=incident_id,
            evidence_id="metric-before",
            kind="metric",
            source="otel",
            at=now - timedelta(seconds=1),
            payload={"metric_name": "checkout.request.duration", "value": 30, "unit": "ms"},
        )
        _record(
            db,
            incident_id=incident_id,
            evidence_id="metric-after",
            kind="metric",
            source="otel",
            at=now + timedelta(seconds=1),
            payload={"metric_name": "checkout.request.duration", "value": 180, "unit": "ms"},
        )
        _record(
            db,
            incident_id=incident_id,
            evidence_id="trace-after",
            kind="trace",
            source="otel",
            at=now + timedelta(seconds=2),
            payload={"operation": "GET /checkout", "duration_ms": 180},
        )
        db.commit()

    response = pg_client.post(
        f"/api/v1/pilot/workspaces/payments-team/incidents/{incident_id}/investigations",
        headers=_headers("pilot.payments.editor"),
        json={},
    )
    assert response.status_code == 201
    report = response.json()
    saved = pg_client.get(
        f"/api/v1/pilot/workspaces/payments-team/reports/{report['id']}",
        headers=_headers("pilot.payments.viewer"),
    )
    assert saved.status_code == 200
    assert saved.json() == report
    assert report["source"] == "rules_fresh_analysis"
    assert report["model_call_made"] is False
    assert report["hypotheses"]
    assert "deploy-one" in report["hypotheses"][0]["supporting_evidence_ids"]
    evidence_url = (
        "/api/v1/pilot/workspaces/payments-team/snapshots/"
        f"{report['evidence_snapshot_id']}/evidence/metric-after"
    )
    captured = pg_client.get(evidence_url, headers=_headers("pilot.payments.viewer"))
    assert captured.status_code == 200
    original_sha = captured.json()["snapshot_sha256"]
    assert captured.json()["payload"]["value"] == 180
    with SessionLocal() as db:
        record = db.get(PilotEvidence, "metric-after")
        assert record is not None
        record.payload = {"metric_name": "checkout.request.duration", "value": 1, "unit": "ms"}
        db.commit()

    after = pg_client.get(evidence_url, headers=_headers("pilot.payments.viewer"))
    assert after.status_code == 200
    assert after.json()["payload"]["value"] == 180
    assert after.json()["snapshot_sha256"] == original_sha
    cross_workspace = pg_client.get(
        f"/api/v1/pilot/workspaces/platform-team/snapshots/{report['evidence_snapshot_id']}/evidence/metric-after",
        headers=_headers("pilot.platform.viewer"),
    )
    assert cross_workspace.status_code == 404


def test_rules_report_uses_only_matching_primary_service_series(pg_client: TestClient) -> None:
    from incident_atlas.db import SessionLocal
    from incident_atlas.models import PilotIncident, PilotService

    _seed_pilot()
    now = datetime.now(UTC)
    with SessionLocal() as db:
        incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "payments-team")
        )
        assert incident is not None
        incident_id = incident.id
        db.add(
            PilotService(
                id="worker-service",
                workspace_id="payments-team",
                service_name="worker-service",
                owner_team="Platform",
                description="Unrelated service used to test metric isolation.",
                created_at=now,
            )
        )
        db.flush()
        _record(
            db,
            incident_id=incident_id,
            evidence_id="deploy-primary",
            kind="deploy",
            source="github",
            at=now,
            payload={"title": "Checkout deployment"},
        )
        for evidence_id, at, value in (
            ("metric-primary-before", now - timedelta(seconds=1), 30),
            ("metric-primary-after", now + timedelta(seconds=1), 180),
            ("metric-other-unit-after", now + timedelta(seconds=2), 9000),
        ):
            _record(
                db,
                incident_id=incident_id,
                evidence_id=evidence_id,
                kind="metric",
                source="otel",
                at=at,
                payload={
                    "metric_name": "checkout-service.request.duration",
                    "value": value,
                    "unit": "s" if evidence_id == "metric-other-unit-after" else "ms",
                    "statistic": "gauge",
                    "labels": {
                        "http.route": "/checkout",
                        "deployment.version": (
                            "baseline"
                            if evidence_id == "metric-primary-before"
                            else "exercise-regression"
                        ),
                    },
                },
            )
        for evidence_id, at, value in (
            ("metric-instrumentation-before", now - timedelta(seconds=1), 25),
            ("metric-instrumentation-after", now + timedelta(seconds=1), 150),
        ):
            _record(
                db,
                incident_id=incident_id,
                evidence_id=evidence_id,
                kind="metric",
                source="otel",
                at=at,
                payload={
                    "metric_name": "http.server.duration",
                    "value": value,
                    "unit": "ms",
                    "statistic": "histogram",
                    "labels": {"http.route": "/checkout"},
                },
            )
        _record(
            db,
            incident_id=incident_id,
            evidence_id="metric-worker-before",
            kind="metric",
            source="otel",
            at=now - timedelta(seconds=1),
            service_id="worker-service",
            payload={
                "metric_name": "checkout.request.duration",
                "value": 1,
                "unit": "ms",
                "statistic": "gauge",
                "labels": {"http.route": "/checkout"},
            },
        )
        _record(
            db,
            incident_id=incident_id,
            evidence_id="metric-worker-after",
            kind="metric",
            source="otel",
            at=now + timedelta(seconds=1),
            service_id="worker-service",
            payload={
                "metric_name": "checkout.request.duration",
                "value": 10000,
                "unit": "ms",
                "statistic": "gauge",
                "labels": {"http.route": "/checkout"},
            },
        )
        db.commit()

    response = pg_client.post(
        f"/api/v1/pilot/workspaces/payments-team/incidents/{incident_id}/investigations",
        headers=_headers("pilot.payments.editor"),
        json={},
    )
    assert response.status_code == 201
    report = response.json()
    assert len(report["hypotheses"]) == 1
    hypothesis = report["hypotheses"][0]
    assert "6.0×" in hypothesis["confidence_note"]
    assert "series across deployment versions" in hypothesis["confidence_note"]
    assert "metric-primary-after" in hypothesis["supporting_evidence_ids"]
    assert "metric-worker-after" not in hypothesis["supporting_evidence_ids"]
    assert "metric-other-unit-after" not in hypothesis["supporting_evidence_ids"]
    assert "metric-instrumentation-after" not in hypothesis["supporting_evidence_ids"]


def test_rules_report_abstains_when_multiple_metric_series_match(pg_client: TestClient) -> None:
    from incident_atlas.db import SessionLocal
    from incident_atlas.models import PilotIncident

    _seed_pilot()
    now = datetime.now(UTC)
    with SessionLocal() as db:
        incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "payments-team")
        )
        assert incident is not None
        incident_id = incident.id
        _record(
            db,
            incident_id=incident_id,
            evidence_id="deploy-ambiguous",
            kind="deploy",
            source="github",
            at=now,
            payload={"title": "Checkout deployment"},
        )
        for evidence_id, at, value, route in (
            ("metric-series-a-before", now - timedelta(seconds=1), 30, "/checkout"),
            ("metric-series-a-after", now + timedelta(seconds=1), 180, "/checkout"),
            ("metric-series-b-before", now - timedelta(seconds=1), 30, "/checkout-v2"),
            ("metric-series-b-after", now + timedelta(seconds=1), 180, "/checkout-v2"),
        ):
            _record(
                db,
                incident_id=incident_id,
                evidence_id=evidence_id,
                kind="metric",
                source="otel",
                at=at,
                payload={
                    "metric_name": "checkout.request.duration",
                    "value": value,
                    "unit": "ms",
                    "statistic": "gauge",
                    "labels": {"http.route": route},
                },
            )
        db.commit()

    response = pg_client.post(
        f"/api/v1/pilot/workspaces/payments-team/incidents/{incident_id}/investigations",
        headers=_headers("pilot.payments.editor"),
        json={},
    )
    assert response.status_code == 201
    assert response.json()["hypotheses"] == []
    assert "multiple primary-service metric series" in response.json()["uncertainty"]


def test_workspace_evidence_quota_rejects_new_records_atomically(
    pg_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from incident_atlas.db import SessionLocal
    from incident_atlas.models import PilotEvidence, PilotIncident
    from incident_atlas.pilot_cli import issue_token

    monkeypatch.setenv("PILOT_MAX_WORKSPACE_EVIDENCE_RECORDS", "1")
    _seed_pilot()
    with SessionLocal() as db:
        incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "payments-team")
        )
        assert incident is not None
        incident_id = incident.id
        token, _ = issue_token(db, "payments-team", "checkout-service")

    now = datetime.now(UTC)
    first = _metrics_request(
        service_name="checkout-service", timestamp=now - timedelta(seconds=1), value=31
    )
    second = _metrics_request(service_name="checkout-service", timestamp=now, value=42)
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Atlas-Incident-Id": incident_id,
    }
    assert (
        pg_client.post(
            "/api/v1/pilot/ingest/otel/v1/metrics",
            content=first.SerializeToString(),
            headers=headers,
        ).status_code
        == 200
    )
    blocked = pg_client.post(
        "/api/v1/pilot/ingest/otel/v1/metrics",
        content=second.SerializeToString(),
        headers=headers,
    )
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "workspace_evidence_quota_reached"
    with SessionLocal() as db:
        active = db.scalars(
            select(PilotEvidence.id).where(PilotEvidence.workspace_id == "payments-team")
        ).all()
    assert len(active) == 1


def test_workspace_report_quota_limits_saved_snapshots(
    pg_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from incident_atlas.db import SessionLocal
    from incident_atlas.models import PilotIncident

    monkeypatch.setenv("PILOT_MAX_WORKSPACE_REPORTS", "1")
    _seed_pilot()
    with SessionLocal() as db:
        incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "payments-team")
        )
        assert incident is not None
        incident_id = incident.id

    url = f"/api/v1/pilot/workspaces/payments-team/incidents/{incident_id}/investigations"
    headers = _headers("pilot.payments.editor")
    assert pg_client.post(url, headers=headers, json={}).status_code == 201
    blocked = pg_client.post(url, headers=headers, json={})
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "workspace_report_quota_reached"


def test_investigation_rate_limit_is_per_workspace_member(
    pg_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from incident_atlas.db import SessionLocal
    from incident_atlas.models import PilotIncident

    monkeypatch.setenv("PILOT_INVESTIGATIONS_PER_MINUTE", "1")
    _seed_pilot()
    with SessionLocal() as db:
        incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "payments-team")
        )
        assert incident is not None
        incident_id = incident.id

    url = f"/api/v1/pilot/workspaces/payments-team/incidents/{incident_id}/investigations"
    headers = _headers("pilot.payments.editor")
    assert pg_client.post(url, headers=headers, json={}).status_code == 201
    blocked = pg_client.post(url, headers=headers, json={})
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "pilot_rate_limited"


def test_expired_evidence_reports_and_snapshot_citations_are_hidden(
    pg_client: TestClient,
) -> None:
    from incident_atlas.db import SessionLocal
    from incident_atlas.models import (
        PilotEvidence,
        PilotIncident,
        PilotReport,
        PilotSnapshot,
    )

    _seed_pilot()
    now = datetime.now(UTC)
    with SessionLocal() as db:
        incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "payments-team")
        )
        assert incident is not None
        incident_id = incident.id
        _record(
            db,
            incident_id=incident_id,
            evidence_id="expired-evidence",
            kind="log",
            source="otel",
            at=now - timedelta(days=31),
            payload={"message": "Expired synthetic record"},
        )
        expired = db.get(PilotEvidence, "expired-evidence")
        assert expired is not None
        expired.expires_at = now - timedelta(seconds=1)
        _record(
            db,
            incident_id=incident_id,
            evidence_id="retained-deployment",
            kind="deploy",
            source="github",
            at=now,
            payload={"title": "Deployment succeeded", "summary": "Synthetic exercise."},
        )
        db.commit()

    incident_response = pg_client.get(
        f"/api/v1/pilot/workspaces/payments-team/incidents/{incident_id}",
        headers=_headers("pilot.payments.viewer"),
    )
    assert incident_response.status_code == 200
    assert incident_response.json()["signal_counts"] == {"deploy": 1}
    timeline = pg_client.get(
        f"/api/v1/pilot/workspaces/payments-team/incidents/{incident_id}/timeline",
        headers=_headers("pilot.payments.viewer"),
    )
    assert "expired-evidence" not in {row["evidence_id"] for row in timeline.json()["items"]}

    report_response = pg_client.post(
        f"/api/v1/pilot/workspaces/payments-team/incidents/{incident_id}/investigations",
        headers=_headers("pilot.payments.editor"),
        json={},
    )
    assert report_response.status_code == 201
    report = report_response.json()
    with SessionLocal() as db:
        saved_report = db.get(PilotReport, report["id"])
        snapshot = db.get(PilotSnapshot, report["evidence_snapshot_id"])
        assert saved_report is not None and snapshot is not None
        saved_report.expires_at = now - timedelta(seconds=1)
        snapshot.expires_at = now - timedelta(seconds=1)
        db.commit()

    report_url = f"/api/v1/pilot/workspaces/payments-team/reports/{report['id']}"
    assert pg_client.get(report_url, headers=_headers("pilot.payments.viewer")).status_code == 404
    listed = pg_client.get(
        f"/api/v1/pilot/workspaces/payments-team/incidents/{incident_id}/reports",
        headers=_headers("pilot.payments.viewer"),
    )
    assert listed.json()["items"] == []
    citation_url = (
        "/api/v1/pilot/workspaces/payments-team/snapshots/"
        f"{report['evidence_snapshot_id']}/evidence/retained-deployment"
    )
    assert pg_client.get(citation_url, headers=_headers("pilot.payments.viewer")).status_code == 404


def test_prune_uses_configured_retention_and_removes_expired_tokens(
    pg_client: TestClient,
) -> None:
    from incident_atlas.db import SessionLocal
    from incident_atlas.models import (
        PilotEvidence,
        PilotIncident,
        PilotIngestBatch,
        PilotIngestToken,
    )
    from incident_atlas.pilot_cli import prune

    _seed_pilot()
    now = datetime.now(UTC)
    with SessionLocal() as db:
        incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "payments-team")
        )
        assert incident is not None
        db.add(
            PilotIngestBatch(
                id="expired-batch",
                workspace_id="payments-team",
                incident_id=incident.id,
                signal="metrics",
                idempotency_key="expired-batch-key",
                payload_sha256="a" * 64,
                accepted_count=0,
                duplicate_count=0,
                rejected_count=0,
                created_at=now - timedelta(days=8),
            )
        )
        db.add(
            PilotIngestToken(
                id="expired-token",
                workspace_id="payments-team",
                service_id="checkout-service",
                token_hash="b" * 64,
                created_at=now - timedelta(days=10),
                expires_at=now - timedelta(seconds=1),
            )
        )
        db.add(
            PilotEvidence(
                id="expired-prune-evidence",
                workspace_id="payments-team",
                incident_id=incident.id,
                service_id="checkout-service",
                kind="log",
                source="otel",
                source_record_id="expired-prune-evidence",
                occurred_at=now - timedelta(days=8),
                payload={"message": "Synthetic expired row"},
                created_at=now - timedelta(days=8),
                expires_at=now - timedelta(seconds=1),
            )
        )
        db.commit()

        counts = prune(db, retention_days=7)

    assert counts["ingest_batches"] == 1
    assert counts["ingest_tokens"] == 1
    assert counts["evidence"] == 1

def test_otlp_ingestion_is_bounded_retry_safe_partial_and_reports_late_data(
    pg_client: TestClient,
) -> None:
    from incident_atlas.db import SessionLocal
    from incident_atlas.models import PilotIncident
    from incident_atlas.pilot_cli import issue_token

    _seed_pilot()
    with SessionLocal() as db:
        incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "payments-team")
        )
        assert incident is not None
        incident_id = incident.id
        token, _ = issue_token(db, "payments-team", "checkout-service")

    now = datetime.now(UTC)
    message = _metrics_request(
        service_name="checkout-service", timestamp=now - timedelta(minutes=20), value=31
    )
    message.MergeFrom(_metrics_request(service_name="unknown-service", timestamp=now, value=99))
    message.MergeFrom(
        _metrics_request(
            service_name="checkout-service", timestamp=now - timedelta(days=45), value=4
        )
    )
    body = message.SerializeToString()
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Atlas-Incident-Id": incident_id,
        "Idempotency-Key": "first-metric-batch",
    }
    first = pg_client.post("/api/v1/pilot/ingest/otel/v1/metrics", content=body, headers=headers)
    assert first.status_code == 200
    assert first.json() == {
        "signal": "metrics",
        "accepted": 1,
        "duplicates": 0,
        "rejected": 2,
        "idempotent_replay": False,
        "late_arrivals": 1,
    }

    retry = pg_client.post("/api/v1/pilot/ingest/otel/v1/metrics", content=body, headers=headers)
    assert retry.status_code == 200
    assert retry.json()["idempotent_replay"] is True
    assert retry.json()["accepted"] == 0
    assert retry.json()["duplicates"] == 1

    changed = _metrics_request(
        service_name="checkout-service", timestamp=now - timedelta(minutes=20), value=42
    )
    conflict = pg_client.post(
        "/api/v1/pilot/ingest/otel/v1/metrics", content=changed.SerializeToString(), headers=headers
    )
    assert conflict.status_code == 409

    replay_batch = pg_client.post(
        "/api/v1/pilot/ingest/otel/v1/metrics",
        content=changed.SerializeToString(),
        headers={**headers, "Idempotency-Key": "same-record-new-batch"},
    )
    assert replay_batch.status_code == 200
    assert replay_batch.json()["accepted"] == 0
    assert replay_batch.json()["duplicates"] == 1

    incident_response = pg_client.get(
        f"/api/v1/pilot/workspaces/payments-team/incidents/{incident_id}",
        headers=_headers("pilot.payments.viewer"),
    )
    assert incident_response.status_code == 200
    assert incident_response.json()["missing_signals"] == ["log", "trace", "deploy"]

    oversized = pg_client.post(
        "/api/v1/pilot/ingest/otel/v1/metrics",
        content=b"x" * 65_537,
        headers={"Authorization": f"Bearer {token}", "X-Atlas-Incident-Id": incident_id},
    )
    assert oversized.status_code == 413


def test_malformed_numeric_metric_point_returns_validation_error(pg_client: TestClient) -> None:
    from incident_atlas.db import SessionLocal
    from incident_atlas.models import PilotEvidence, PilotIncident
    from incident_atlas.pilot_cli import issue_token

    _seed_pilot()
    with SessionLocal() as db:
        incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "payments-team")
        )
        assert incident is not None
        incident_id = incident.id
        token, _ = issue_token(db, "payments-team", "checkout-service")

    malformed = _metrics_request(
        service_name="checkout-service", timestamp=datetime.now(UTC), value=12
    )
    point = malformed.resource_metrics[0].scope_metrics[0].metrics[0].gauge.data_points[0]
    point.ClearField("as_double")
    response = pg_client.post(
        "/api/v1/pilot/ingest/otel/v1/metrics",
        content=malformed.SerializeToString(),
        headers={
            "Authorization": f"Bearer {token}",
            "X-Atlas-Incident-Id": incident_id,
        },
    )

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_metric_point"
    with SessionLocal() as db:
        assert (
            db.scalar(
                select(PilotEvidence.id).where(
                    PilotEvidence.workspace_id == "payments-team",
                    PilotEvidence.source == "otel",
                )
            )
            is None
        )


def test_non_finite_metric_values_are_rejected(pg_client: TestClient) -> None:
    from incident_atlas.db import SessionLocal
    from incident_atlas.models import PilotEvidence, PilotIncident
    from incident_atlas.pilot_cli import issue_token

    _seed_pilot()
    with SessionLocal() as db:
        incident = db.scalar(
            select(PilotIncident).where(PilotIncident.workspace_id == "payments-team")
        )
        assert incident is not None
        incident_id = incident.id
        token, _ = issue_token(db, "payments-team", "checkout-service")

    malformed = _metrics_request(
        service_name="checkout-service", timestamp=datetime.now(UTC), value=float("nan")
    )
    response = pg_client.post(
        "/api/v1/pilot/ingest/otel/v1/metrics",
        content=malformed.SerializeToString(),
        headers={
            "Authorization": f"Bearer {token}",
            "X-Atlas-Incident-Id": incident_id,
        },
    )

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_metric_point"
    with SessionLocal() as db:
        assert (
            db.scalar(
                select(PilotEvidence.id).where(
                    PilotEvidence.workspace_id == "payments-team",
                    PilotEvidence.source == "otel",
                )
            )
            is None
        )


def test_ingestion_rate_limit_is_atomic_for_concurrent_requests(pg_client: TestClient) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from incident_atlas.db import SessionLocal
    from incident_atlas.errors import ApiError
    from incident_atlas.pilot import _consume_rate_event

    workers = 8
    limit = 3
    barrier = Barrier(workers)

    def consume(_index: int) -> str:
        with SessionLocal() as db:
            barrier.wait(timeout=10)
            try:
                _consume_rate_event(
                    db,
                    "concurrent-test-ingest-token",
                    "pilot_ingest",
                    limit,
                    datetime.now(UTC),
                )
            except ApiError:
                db.rollback()
                return "limited"
            return "accepted"

    with ThreadPoolExecutor(max_workers=workers) as executor:
        outcomes = list(executor.map(consume, range(workers)))

    assert outcomes.count("accepted") == limit
    assert outcomes.count("limited") == workers - limit


def test_github_webhook_signature_delivery_dedup_and_workspace_scope(pg_client: TestClient) -> None:
    from incident_atlas.config import Settings, get_settings
    from incident_atlas.db import SessionLocal
    from incident_atlas.main import app
    from incident_atlas.models import PilotEvidence

    _seed_pilot()
    secret = "test-github-webhook-secret-that-is-long-enough"
    previous = app.dependency_overrides[get_settings]
    app.dependency_overrides[get_settings] = lambda: Settings(
        environment="test",
        database_url="postgresql+psycopg://test:test@localhost:5432/test",
        pilot_enabled=True,
        pilot_dev_auth_enabled=True,
        github_webhook_secrets={"incident-atlas-demo/checkout-service": secret},
    )
    payload = {
        "repository": {"full_name": "incident-atlas-demo/checkout-service"},
        "deployment": {
            "id": 81001,
            "sha": "a" * 40,
            "environment": "pilot",
            "description": "Synthetic checkout latency exercise deployment",
        },
        "deployment_status": {
            "state": "success",
            "description": "Synthetic exercise event.",
            "updated_at": datetime.now(UTC).isoformat(),
        },
    }
    body = json.dumps(payload, separators=(",", ":")).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    url = "/api/v1/pilot/workspaces/payments-team/integrations/github/webhook"
    headers = {
        "X-GitHub-Event": "deployment_status",
        "X-GitHub-Delivery": "delivery-1",
        "X-Hub-Signature-256": signature,
    }
    try:
        first = pg_client.post(url, content=body, headers=headers)
        assert first.status_code == 200
        assert first.json()["accepted"] is True
        replay = pg_client.post(
            url, content=body, headers={**headers, "X-GitHub-Delivery": "delivery-2"}
        )
        assert replay.status_code == 200
        assert replay.json()["deduplicated"] is True

        late_payload = json.loads(body)
        late_payload["deployment"]["id"] = 81002
        late_payload["deployment_status"]["updated_at"] = (
            datetime.now(UTC) - timedelta(minutes=20)
        ).isoformat()
        late_raw = json.dumps(late_payload, separators=(",", ":")).encode()
        late_signature = "sha256=" + hmac.new(secret.encode(), late_raw, hashlib.sha256).hexdigest()
        late_event = pg_client.post(
            url,
            content=late_raw,
            headers={
                **headers,
                "X-GitHub-Delivery": "delivery-late",
                "X-Hub-Signature-256": late_signature,
            },
        )
        assert late_event.status_code == 200
        assert late_event.json()["late_arrival"] is True
        wrong_workspace = pg_client.post(
            "/api/v1/pilot/workspaces/platform-team/integrations/github/webhook",
            content=body,
            headers={**headers, "X-GitHub-Delivery": "delivery-3"},
        )
        assert wrong_workspace.status_code == 404
        bad_signature = pg_client.post(
            url, content=body, headers={**headers, "X-Hub-Signature-256": "sha256=" + "0" * 64}
        )
        assert bad_signature.status_code == 401
        with SessionLocal() as db:
            event = db.get(PilotEvidence, first.json()["evidence_id"])
            assert event is not None
            assert event.workspace_id == "payments-team"
            assert event.payload["integration_source"] == "exercise_fixture"
    finally:
        app.dependency_overrides[get_settings] = previous

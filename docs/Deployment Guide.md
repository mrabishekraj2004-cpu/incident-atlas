# Deployment and recovery runbook

**Status reviewed:** 2026-11-29. The public deployment is the static Vercel demo at [incident-atlas-demo.vercel.app](https://incident-atlas-demo.vercel.app/). The FastAPI pilot API and PostgreSQL database are not deployed. The optional pilot Blueprint in [`render.pilot.yaml`](../render.pilot.yaml) would provision paid resources; it has not been applied.

## Deployment map

| Environment | Web | API and database | Identity | Current state |
|---|---|---|---|---|
| Public demo | Vercel static Vite build, bundled synthetic fixtures | None; browser-local demo approvals | None | Existing keyless demo; not connected to the pilot API |
| Local development | Vite dev server | FastAPI + PostgreSQL via Compose | Development-only seeded identities | Reproducible setup; see the [API README](../api/README.md) |
| Hosted pilot | Existing static demo can point at API when built with `VITE_API_BASE_URL` | Optional Render API + managed PostgreSQL | OIDC | Configuration prepared; requires an authorized operator, identity provider setup, and paid resource approval |

The pilot and public demo use separate paths and feature flags. Static demo URLs and bundled data remain compatible. The pilot never performs a real remediation action. Live model analysis remains disabled.

## Hosted pilot setup

Do this only after the project owner approves the Render account, recurring cost ceiling, region, backup plan, identity provider, and staging origin. No paid resource has been provisioned by this work.

1. Review [`render.pilot.yaml`](../render.pilot.yaml) and current Render prices. Create an empty Render Blueprint review; do not apply until the spend is approved.
2. Set the migration and least-privilege runtime PostgreSQL credentials as described in the existing [database deployment design](System%20Architecture.md). The migration credential is pinned in `MIGRATION_DATABASE_URL`; `DATABASE_URL` is the restricted runtime role. Never place either in Git.
3. Configure `PILOT_OIDC_ISSUER`, `PILOT_OIDC_AUDIENCE`, and HTTPS `PILOT_OIDC_JWKS_URL`. Add the pilot site origin to both `PUBLIC_SITE_ORIGIN` and the one-item `CORS_ALLOWED_ORIGINS` list. Set the matching Vite build variable to the API URL plus `/api/v1`.
4. Keep workspace limits explicit: 100,000 active evidence rows, 100 active saved reports per workspace, and 10 investigation requests per minute per workspace member by default. OTLP and GitHub webhook request limits also remain enabled; tune caps only after observing actual pilot volume. Configure `GITHUB_WEBHOOK_SECRETS` as a JSON object keyed by each exact `owner/repository`, using a unique random secret per repository; provide the secret through the host secret store before applying the Blueprint.
5. Apply the Blueprint only after the approved review and record actual hostnames, commit SHA, deployment IDs, migration result, and smoke result in the release report. Run [`scripts/deployment_smoke.py`](../scripts/deployment_smoke.py). Production seeding creates sample workspaces but intentionally creates no owner memberships. After bootstrap, run these commands in an operator-controlled one-off shell with `MIGRATION_DATABASE_URL` supplied from the host secret store:
   
   ~~~bash
   uv run --no-sync python -m incident_atlas.pilot_cli provision-member --workspace payments-team --subject "<payments-owner-oidc-sub>" --role owner
   uv run --no-sync python -m incident_atlas.pilot_cli provision-member --workspace platform-team --subject "<platform-owner-oidc-sub>" --role owner
   ~~~
   
   Use each designated owner's exact OIDC `sub` claim. Do not put database credentials or real identity tokens in shell history or Git.
6. After the API hostname is available, configure each GitHub repository webhook for the `deployment_status` event and register the repository-to-workspace mapping through the owner-authenticated `POST /api/v1/pilot/workspaces/{workspace_id}/integrations/github` route. Keep the webhook secret in the host secret store; event bodies are bounded and HMAC checked.
7. Keep `LIVE_ANALYSIS_ENABLED=false` and `LIVE_PROVIDER_VERIFIED=false`. Do not add an AI-provider key for this pilot unless the separate model budget and data-access review are approved.

## Rollback

- Static demo: redeploy the last known good Vercel commit. It does not depend on pilot service health.
- Pilot frontend: restore the last build from the API-compatible commit or remove the pilot feature flag. Do not point the static-demo build at the API.
- Pilot API: redeploy the last API image. The server does not migrate on process start. For an additive migration, first roll back the API image; leave additive columns/tables in place until a reviewed follow-up cleanup migration is safe.
- Database: pause ingestion, capture a provider/database incident note, restore the latest verified backup into a disposable database first, and compare workspace/evidence/report counts before any recovery cutover. Keep the original database immutable until the owner accepts the recovery result.
- Identity or GitHub outage: continue to use the Vercel synthetic demo. Existing API-hosted snapshot/report reads need the API and database but do not call GitHub or the model provider.

## Readiness checks

Run local checks from the repository root:

```bash
cd api && uv run alembic upgrade head
cd ..
cd web && npm ci && npm test && npm run typecheck
```

The full CI workflow also builds the API container, starts PostgreSQL-backed browser tests, runs the Vercel-safe static build, executes the browser demo, and runs backup/restore verification in a disposable database. A green local static build is not evidence that the hosted pilot has deployed.

## Local exercise and pilot package

The exact local two-workspace exercise, facilitator protocol, participant notes, and blank results table are in [Reproducible incident scenarios](Incident%20Scenarios.md#two-team-pilot-exercise-package). It uses synthetic telemetry and a locally signed GitHub-shaped event; it makes no request to a real GitHub account. The separate hosted setup below remains pending approval and is not needed to run the local exercise.

## Proposed service targets and observed results

These are proposed pilot targets, not measured service guarantees. Measure each only after a hosted API exists.

| Signal | Proposed target | Measurement |
|---|---:|---|
| API availability | 99.5% monthly | External 60-second probe of /readyz; count successful 200 responses over scheduled probes. Report probe coverage and maintenance windows separately. |
| Ingestion lag | p95 ≤ 30 seconds | For accepted telemetry and deployment events, compare database created_at with source occurred_at over a rolling hour. Report future-dated records separately; late arrivals remain in the lag distribution. |
| Rules investigation latency | p95 ≤ 2 seconds | Time the authenticated investigation POST from API ingress to response over a rolling hour. Exclude browser rendering; include database snapshot creation and rules evaluation. |

**Observed (2026-11-29):** no hosted pilot exists, so availability, ingestion-lag, investigation-latency, or hosted-recovery results have not been measured. The previously merged `main` workflow passed all five CI jobs; see the [current Actions runs](https://github.com/mrabishekraj2004-cpu/incident-atlas/actions) for live status. CI includes a disposable PostgreSQL backup/restore check. The local browser flow now creates a rules report, reloads the page, opens the stored report, and resolves a citation while live model analysis is disabled. This verifies the provider-independent report-read path; it is not a hosted provider-outage drill.

### Operator checks and queries

Check liveness and database readiness from the API host:

~~~bash
PILOT_API_ORIGIN=https://pilot-api.example.invalid
curl -fsS "$PILOT_API_ORIGIN/healthz"
curl -fsS "$PILOT_API_ORIGIN/readyz"
~~~

Run the following read-only query with an authorized operator database connection to inspect the last hour of accepted signal lag by workspace. Keep this query in an operator-only environment; never expose database credentials in browser code.

~~~sql
SELECT workspace_id,
       count(*) FILTER (WHERE occurred_at > created_at) AS future_dated_records,
       percentile_cont(0.95) WITHIN GROUP (
         ORDER BY extract(epoch FROM (created_at - occurred_at))
       ) FILTER (WHERE occurred_at <= created_at) AS p95_lag_seconds
FROM pilot_evidence
WHERE source IN ('otel', 'github')
  AND created_at >= now() - interval '1 hour'
GROUP BY workspace_id
ORDER BY workspace_id;
~~~

For signal coverage and ingest volume, group pilot_evidence by workspace_id, incident_id, source, and kind over the same time window. For investigation latency, use the HTTPS ingress or API request-duration telemetry for POST /api/v1/pilot/workspaces/{workspace_id}/incidents/{incident_id}/investigations; do not infer request latency from report creation timestamps. The current Blueprint does not select a hosted metrics vendor, so no dashboard URL exists yet.

### Incident response runbook

**Ingestion failures**

1. Check /healthz and /readyz. If readiness fails, follow the database recovery steps below before retrying.
2. Check API logs by request ID. Confirm the workspace/service mapping and that the scoped ingest token is active and unexpired.
3. Confirm the sender uses OTLP/HTTP protobuf, is within the configured 65,536-byte and 500-record limits, and sends supported traces, metrics, or logs.
4. Retry the same batch with its original idempotency identity. The API deduplicates accepted source record IDs and returns duplicate/partial-rejection counts; do not generate new source IDs to force a replay.
5. For webhook failures, verify the exact repository mapping, event type deployment_status, HMAC SHA-256 signature over the raw request body, and delivery ID. A repeated delivery ID is deduplicated.
6. Refresh the incident timeline. Late records retain their source event time and are labeled as late; missing signal families remain visible in the UI.

**Model provider outage**

The public Vercel demo, stored replays, and pilot rules-baseline reports do not need a model provider. Keep LIVE_ANALYSIS_ENABLED=false for the pilot. During a provider outage, keep using the static demo and the pilot's existing evidence/report reads while the API and database remain healthy. Do not label a stored report as fresh analysis. If a future live-provider route is enabled, disable that feature flag during the outage and preserve request IDs and safe error categories for the operator.

**Database outage or recovery**

1. Pause telemetry senders and deployment webhook delivery, and record the incident time and latest known backup.
2. Restore the backup to a disposable PostgreSQL database using the same major version. Do not overwrite the source database during validation.
3. Verify Alembic revision, workspace/service/incident counts, evidence/report counts, and sample citation resolution in the disposable copy.
4. Compare the restored copy with the source backup and obtain owner acceptance before switching the API connection.
5. After cutover, confirm /readyz, workspace isolation, evidence reads, saved report reads, and one synthetic ingestion before resuming senders.

Run the checked-in disposable restore test from api/ with Docker available:

~~~bash
uv run pytest -q tests/test_pilot_backup_restore.py
~~~

That CI test creates a temporary PostgreSQL database, dumps a unique workspace marker, restores it into another disposable database, verifies the marker, and removes its temporary objects. It is not a hosted backup recovery drill. The retention job connects with the restricted runtime database credential and calls a migration-owned SECURITY DEFINER function limited to expired pilot rows; it no longer needs the migration credential. Retention is 30 days by default for telemetry, snapshots, and reports (operator-configurable 7–365 days); audit events retain for 365 days.

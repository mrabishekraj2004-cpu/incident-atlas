# Reproducible incident scenarios

**Status:** Approved deterministic synthetic public dataset (Steps 1–5)  
**Fixture version:** `1.0.0`  
**Reviewed:** 2026-11-22

These are deterministic synthetic incidents shaped like OpenTelemetry metrics, logs, and spans. They are authored in `data/incidents/scenarios.json` and `data/incidents/replays.json`; they were not imported from the OpenTelemetry Demo repository or captured from a running service. The generation path is the checked-in JSON plus `incident_atlas.fixtures.build_evidence_items` and the idempotent `seed-runtime` command. It does not access external telemetry or a service stack. The same scenario seed, event ordering, values, and evidence IDs produce identical fixture rows and replay output. A scenario's `T0` is its displayed incident start; fixture timestamps are fixed UTC instants and the UI shows **simulated fixture time**.

The scenario dataset is synthetic and project-authored, fixture version `1.0.0`. Evaluation truth is sourced separately from `data/evaluation/labels.json`; runtime seeding never loads it and the API/model packet do not expose it. These examples illustrate OTel-like semantics but are not OpenTelemetry Demo scenarios, production customer telemetry, or a live telemetry import.

Each fixture has a 15-minute investigation window: `T-5m` baseline and `T0` through `T+10m` incident behavior. Metrics are one-minute samples. Trace and log IDs below are part of the expected stable evidence set. `expected_primary_label` is ground truth for evaluation only and must never be returned by a runtime API or included in the model packet.

## Scenario A — Cache key version mismatch

| Field | Definition |
|---|---|
| Fixture ID / seed | `inc-cache-collapse-001` / `atlas-cache-v1-seed-241` |
| Primary affected service | `catalog`; dependency path `checkout → catalog → redis` and `catalog → catalog-db` |
| Symptoms | Catalog p95 rises from 85 ms baseline to 1.4 s within two minutes of T0; checkout timeout rate rises from 0.2% to 8%; catalog DB read rate increases while Redis remains reachable. |
| Synthetic trigger / known cause | At T0, deployment marker `deploy-catalog-042` changes the cache key prefix from `catalog:v3:` to `catalog:v4:` while prewarmed keys remain under v3. Requests miss the cache and fall through to the database. |
| Telemetry | `catalog.cache.hit_ratio`: 0.97 baseline, 0.21 by T+2m; `catalog.http.server.duration.p95`: 85→1400 ms; `catalog-db.query.duration.p95`: 18→310 ms; Redis spans remain `OK` but record `cache.result=miss`; catalog `SELECT product_by_id` spans lengthen. |
| Expected evidence IDs | `ev-deploy-catalog-042`, `ev-cache-hit-ratio-drop`, `ev-catalog-p95-rise`, `ev-catalog-db-read-rise`, `ev-trace-cache-miss-17`, `ev-trace-db-query-17`, `ev-log-cache-prefix-v4`. |
| Decoys / counterevidence | Redis availability and error rate remain normal; DB CPU is elevated but follows miss-rate change. A standalone DB-capacity claim does not explain the cache evidence. |
| Evaluation label | `cache_key_version_mismatch`; acceptable secondary `cache_warmup_mismatch`. Expected ranking: cache/key explanation first; no claim that the deployment alone proves causality. |
| Rules baseline | Rank the cache label when hit ratio drops by at least 50 percentage points after a deploy marker and DB p95 rises at least 3×. |

## Scenario B — Inventory connection pool exhaustion

| Field | Definition |
|---|---|
| Fixture ID / seed | `inc-inventory-pool-002` / `atlas-pool-v1-seed-582` |
| Primary affected service | `inventory`; dependency path `checkout → inventory → inventory-db` |
| Symptoms | Inventory request p95 rises from 90 ms to 2.2 s; checkout receives inventory timeouts and order failures rise from 0.3% to 11%; database CPU and query p95 remain near baseline. |
| Synthetic trigger / known cause | A worker release at T0 leaves acquired database connections checked out on an error path. New requests queue waiting for a connection until the pool is exhausted. |
| Telemetry | `inventory.db.pool.in_use`: 12/40 to 40/40; `inventory.db.pool.wait_ms.p95`: 4→1800 ms; `inventory.http.server.duration.p95`: 90→2200 ms; `inventory-db.query.duration.p95`: 22→25 ms; logs show `PoolTimeout` and `connection_returned=false`; traces show long `db.acquire` wait spans before fast SQL execution. |
| Expected evidence IDs | `ev-worker-release-118`, `ev-pool-in-use-full`, `ev-pool-wait-rise`, `ev-log-pool-timeout-9`, `ev-trace-db-acquire-31`, `ev-inventory-p95-rise`, `ev-db-query-stable`. |
| Decoys / counterevidence | SQL duration and DB CPU remain stable; this weakens the hypothesis of a slow database query. The deploy marker is temporally associated, but the pool evidence is the stronger mechanism. |
| Evaluation label | `inventory_connection_leak`; acceptable secondary `connection_pool_exhaustion`. Explanation must mention pool wait/utilization rather than blame the database's query engine. |
| Rules baseline | Rank pool exhaustion when pool use is ≥95%, acquisition wait exceeds 500 ms, and the DB query p95 is less than 2× baseline. |

## Scenario C — Slow payment gateway and retry amplification

| Field | Definition |
|---|---|
| Fixture ID / seed | `inc-payment-gateway-003` / `atlas-gateway-v1-seed-936` |
| Primary affected service | `payment`; dependency path `checkout → payment → card-gateway-sim` |
| Symptoms | Payment authorization p95 rises from 180 ms to 3.4 s; checkout latency and payment failures increase; catalog, inventory, and internal database latency remain stable. |
| Synthetic trigger / known cause | At T0 the synthetic card-gateway dependency begins responding after 3.2 seconds, beyond the 2-second payment deadline. The client retries once, amplifying load and duplicate timeout records. |
| Telemetry | `card_gateway.authorize.duration.p95`: 160→3200 ms; `payment.authorization.timeout_rate`: 0.1%→18%; payment retry count per request: 0.02→0.94; trace trees show a slow downstream `card-gateway-sim.authorize` span followed by one retry; `payment-db.query.duration.p95` remains stable. |
| Expected evidence IDs | `ev-gateway-latency-start`, `ev-payment-timeout-rate`, `ev-payment-retry-rise`, `ev-trace-gateway-slow-44`, `ev-trace-retry-44`, `ev-payment-db-stable`, `ev-checkout-payment-tail`. |
| Decoys / counterevidence | No payment deploy occurs; internal DB health remains stable. A local database regression is inconsistent with the slow gateway child span. |
| Evaluation label | `upstream_payment_gateway_latency`; acceptable secondary `retry_amplification`. The report must distinguish the gateway fault signal from retries that amplify symptoms. |
| Rules baseline | Rank upstream dependency latency when a downstream span exceeds its deadline, parent timeouts rise, retries increase, and the service's own database remains stable. |

## Reproducibility contract

- Scenario fixtures are checked in under `data/incidents/scenarios.json` and stored replay fixtures under `data/incidents/replays.json`; evaluation labels remain separate under `data/evaluation/`.
- Seeded data has fixed `fixture_version`, `scenario_seed`, UTC timestamps, sample values, ordered events, trace IDs, and evidence IDs. Re-running the seed is an upsert that produces the same logical rows and snapshot hash.
- Baseline windows and incident windows use the same durations and metric sampling interval for all scenarios.
- Every evidence item must link to a scenario row and be selectable from its timeline/telemetry display.
- A stable stored replay is generated against one named model/prompt/schema version, or authored as a canonical response fixture. Its UI label always identifies it as a replay; the model used to create it does not imply a current model call.
- Evaluation variants may hide one expected key item or add one unrelated decoy. The original full case remains unchanged and is the reproducibility source of truth.

## Two-team pilot exercise package

**Readiness:** ready to run locally with generated credentials and synthetic telemetry. No external participants have run these exercises and no participant findings or timings are available. The CI browser journey is automated workflow verification, not a human pilot.

### Exercise comparison protocol

The two exercises use the same service shape, telemetry types, event sequence, and investigation UI:

| Exercise | Workspace | Service | Incident | Normal workflow comparison |
|---|---|---|---|---|
| A | Payments Team | checkout-service | Checkout latency regression after deploy | Group 1 uses its usual tools; Group 2 uses Incident Atlas |
| B | Platform Team | catalog-service | Catalog latency regression after deploy | Group 1 uses Incident Atlas; Group 2 uses its usual tools |

Sequence Group 1: Scenario A with the usual workflow, then Scenario B with Incident Atlas. Sequence Group 2: Scenario B with the usual workflow, then Scenario A with Incident Atlas. Each scenario is therefore used once per workflow across the two groups, and scenario order is reversed. If only one group participates, alternate the order on a later session and mark the practice effect as a limitation. Use synthetic data only; the exercise helper signs a local GitHub-shaped deployment event and does not contact GitHub.

### Reproduce locally

Requirements: Docker Compose, Python 3.12, and uv. Run from the repository root.

~~~bash
docker compose up --build -d
docker compose exec api uv run --no-sync python -m incident_atlas.pilot_cli bootstrap-local-env --output /tmp/.env.pilot
docker compose cp api:/tmp/.env.pilot .env.pilot
chmod 600 .env.pilot
set -a
source .env.pilot
set +a
docker compose up -d --force-recreate api web
cd api
uv sync --locked --extra dev --extra observability
cd ..
~~~

Keep the generated .env.pilot file private and untracked. It contains short-lived local ingest tokens and webhook secrets.

In Terminal 1, start the sample service for Payments:

~~~bash
set -a
source .env.pilot
set +a
OTEL_SERVICE_NAME="$PILOT_SERVICE_NAME_ALPHA" PILOT_INGEST_TOKEN="$PILOT_INGEST_TOKEN_ALPHA" PILOT_INCIDENT_ID="$PILOT_INCIDENT_ID_ALPHA" uv --project api run --extra observability python -m uvicorn samples.checkout_service.app:app --host 127.0.0.1 --port 8100
~~~

In Terminal 2, reset and trigger the Payments exercise:

~~~bash
set -a
source .env.pilot
set +a
docker compose exec api uv run --no-sync python -m incident_atlas.pilot_cli reset --workspace payments-team --incident-key checkout-latency-regression
python scripts/pilot_exercise.py --workspace payments-team
~~~

Open http://localhost:5173/pilot?workspace=payments-team. Choose the local seeded identity pilot.payments.editor, refresh evidence, then select Open investigation. Review the deployment event, metrics, logs, traces, evidence gaps, hypothesis uncertainty, and supporting citations. Select a citation ID to resolve it from the report's immutable snapshot. Reopen the saved report to confirm it remains available.

For the Platform exercise, stop the sample process in Terminal 1, then start it with the BRAVO environment values:

~~~bash
set -a
source .env.pilot
set +a
OTEL_SERVICE_NAME="$PILOT_SERVICE_NAME_BRAVO" PILOT_INGEST_TOKEN="$PILOT_INGEST_TOKEN_BRAVO" PILOT_INCIDENT_ID="$PILOT_INCIDENT_ID_BRAVO" uv --project api run --extra observability python -m uvicorn samples.checkout_service.app:app --host 127.0.0.1 --port 8100
~~~

In Terminal 2:

~~~bash
set -a
source .env.pilot
set +a
docker compose exec api uv run --no-sync python -m incident_atlas.pilot_cli reset --workspace platform-team --incident-key catalog-latency-regression
python scripts/pilot_exercise.py --workspace platform-team
~~~

Open http://localhost:5173/pilot?workspace=platform-team and choose pilot.platform.editor. Repeat the same evidence-to-report workflow. To run only the end-to-end flow after starting the services and sample, use python scripts/pilot_exercise.py --workspace payments-team or --workspace platform-team.

### Facilitator and participant notes

1. Start timing when the facilitator presents the incident alert. Do not reveal the synthetic trigger or expected cause.
2. In the usual-tools condition, participants use their team's current incident workflow. In the Incident Atlas condition, use the relevant local workspace. Do not provide extra clues in only one condition.
3. Record time to first useful evidence (a signal the participant says changed their next step), time to a defensible hypothesis (cause plus supporting and contradicting evidence), and citation quality.
4. Score citation quality consistently: 0 = no source; 1 = source named but not traceable; 2 = at least one resolvable supporting citation; 3 = traceable supporting and counterevidence with uncertainty stated.
5. Record missing signals noticed, confusing labels, workflow friction, and whether the participant would take a read-only follow-up step. Do not collect production data, credentials, or personal incident details.

### Blank results template

| Group / anonymized participant | Scenario | Order | Workflow | Time to useful evidence | Time to defensible hypothesis | Citation score (0–3) | Evidence gaps noticed | Friction / notes |
|---|---|---:|---|---|---|---:|---|---|
|  |  |  | Usual tools / Incident Atlas |  |  |  |  |  |
|  |  |  | Usual tools / Incident Atlas |  |  |  |  |  |

Do not fill this table with CI timings or invented participant feedback. Mark a row as not run until a human session has been completed.

### Reset and stop

Reset either scenario without deleting workspace membership:

~~~bash
docker compose exec api uv run --no-sync python -m incident_atlas.pilot_cli reset --workspace payments-team --incident-key checkout-latency-regression
docker compose exec api uv run --no-sync python -m incident_atlas.pilot_cli reset --workspace platform-team --incident-key catalog-latency-regression
~~~

Stop containers but keep local database data with docker compose down. Remove the local database volume as well as credentials only when you intend a full local reset: docker compose down --volumes && rm -f .env.pilot.

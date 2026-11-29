# Node 3 -> Node 4 -> dashboard contract (schema version 1)

Node 4 listens on port 8004. All bodies are JSON.

| Situation | Endpoint | Result |
|---|---|---|
| Equipment cause **unknown** | `POST /api/v1/review-anomaly` | Diagnostic advice only, no actuator parameters |
| Equipment cause **verified** | `POST /api/v1/attributed-alert` | Full council, safety gate, human approval |

Schemas (generated from the code by `scripts/export_contracts.py`) and examples:

| | Request schema | Response schema | Example request | Example response |
|---|---|---|---|---|
| Unknown | [schema](unattributed_request.schema.json) | [schema](unattributed_response.schema.json) | [2 Wafer_08 events](examples/unattributed_requests.jsonl) | [responses](examples/unattributed_responses.jsonl) |
| Verified | [schema](attributed_request.schema.json) | [schema](attributed_response.schema.json) | [demo fixture](examples/attributed_request.demo.json) | [response](examples/attributed_response.demo.json) |

## Path 1: unknown cause

Request: `event_id`, `wafer_id`, `status: "manual_review"`, `evidence_ref`,
`signals.{name}.{before_mean, event_mean}`, and optionally `graph_trace` and
`peer_reference` (`observed_regime`, `reference`, `peer_count`, `at_alert`,
`peer_ranges`).

Response:

| Field | Meaning |
|---|---|
| `disposition` | Always `manual_review` |
| `event_id`, `evidence_ref`, `graph_trace` | Returned unchanged |
| `peer_summary` | Peer comparison in one paragraph, or `null` |
| `findings` | **New.** One line per reading outside the peer range or notably changed |
| `diagnostic_next_step` | What to check next, derived from the telemetry and peers |
| `requires_human_approval` | Always `true` |

A change counts as notable at 20% or more against the preceding window, or when a
signal moves from or to near zero. The advice comes from fixed rules; no AI model is
used on this path, and nothing is broadcast on the WebSocket.

## Path 2: verified cause

| Request field | Rule |
|---|---|
| `schema_version` | `1` |
| `event_id`, `evidence_ref` | Non-empty; returned unchanged |
| `status` | `"attributed"` |
| `evidence_source` | `"verified_record"` or `"demo_fixture"` |
| `attribution` | `verified: true`, `method`, `verified_by` |
| `drift_alert` | A complete `DRIFT_ALERT` |
| `graph_rag_context` | Root cause, prior resolution, OEM limits, `graph_trace`; optional `prior_resolution_parameters` |

The request is rejected with HTTP 422 if the context's chamber, subsystem or anomaly
signature differs from the alert, if `graph_trace` omits the chamber or subsystem, if
it is a safe-fallback context, if there are unknown top-level fields, or if the
evidence is a `demo_fixture` while `ALLOW_DEMO_EVIDENCE` is not `true`.

Response: `schema_version`, `event_id`, `disposition: "council_review"`,
`evidence_ref`, `evidence_source`, `graph_trace`, `requires_human_approval: true` and
`recommendation` (a `COPILOT_RECOMMENDATION`).

### For the dashboard

- The same `recommendation` is broadcast on `WS /ws/recommendations`. Its new
  `evidence` object holds `event_id`, `evidence_ref`, `evidence_source` and
  `verified_by`; it is `null` for ordinary alerts.
- Offer approval of setpoints only when
  `recommendation.operational_assessment.recommended_action` is `MITIGATE`. Otherwise
  all three setpoints are `0`, meaning no change.
- Label `demo_fixture` results as simulated.

### For Node 3

`node3_graph/replay.py` does not yet produce this request. Two parts are missing:

1. A `drift_alert`: drift velocity, time to threshold, confidence and pressure window
   in mTorr. Its drift events do not contain these values.
2. `chamber_id`, `suspected_subsystem` and `anomaly_signature` inside the context.
   Its retrieved evidence otherwise matches `graph_rag_context`.

The demo example pairs the sample alert (not measured from that wafer) with the
seeded incident and OEM limits. Both are fixtures.

## Duplicates

Add `?force=true` to bypass. The `X-Council-Status` header reports what happened.
Within `DUPLICATE_WINDOW_SEC` (60 s):

- An identical request returns the stored response (`duplicate`) without re-running or
  re-broadcasting.
- New or changed evidence is always re-evaluated, never answered from the cache.

Runs, reviews and duplicates are recorded in the audit log.

## Trust

Node 4 cannot check that an attribution is true; it relies on Node 3's declaration.
There is no authentication, so run it on a trusted network only. Node 4's hard limits
still apply to supplied OEM limits.

## Test results (2026-11-29)

| Check | Result |
|---|---|
| `pytest` | 62 passed |
| `scripts/run_scenarios.py` | 9/9 passed |
| Both Wafer_08 events, live | `manual_review`; IDs and trace preserved; no actuator parameters |
| Demo attributed event, live with Ollama | `council_review`, `MITIGATE`, both agents used the model, 14.5 s |
| Repeated attributed and review requests | `duplicate`; no second run or broadcast |
| `scripts/test_local_council.py` | Passed |
| Against a live Neo4j, or Node 3's scripts end to end | Not tested |

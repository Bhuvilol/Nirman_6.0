# NanoShield Node 4: Multi-Agent Council

Turns a `DRIFT_ALERT` into a `COPILOT_RECOMMENDATION` for a human operator. It never
executes anything.

```
alert -> orchestrator guard -> fetch_rag -> orchestrator triage
      -> (yield || throughput) -> safety -> synthesizer -> HTTP + WebSocket + audit log
```

## Run

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                    # optional; defaults work offline
python -m app.main                      # terminal 1
python scripts/test_local_council.py    # terminal 2
```

Browser testing: <http://127.0.0.1:8004/docs>.

## Integration

| Purpose | Endpoint |
|---|---|
| Send an alert | `POST /api/v1/trigger-council` (add `?force=true` to bypass the duplicate guard) |
| Receive recommendations | `WS /ws/recommendations` |
| Node 3: event with unknown cause | `POST /api/v1/review-anomaly` |
| Node 3: event with verified cause and evidence | `POST /api/v1/attributed-alert` |
| Status | `GET /health` |

Sample messages are in `mocks/`. Node 3 handoff schemas and examples are in
[contracts/](contracts/README.md).

### Fields added to `COPILOT_RECOMMENDATION`

The original fields keep their names and types.

| Field | Content |
|---|---|
| `operational_assessment.operational_posture` | `URGENT_IMMINENT`, `ELEVATED_DRIFT`, `STABLE_WATCH` or `LOW_CONFIDENCE_ADVISORY` |
| `operational_assessment.urgency` | Urgency alone, even when confidence is low |
| `operational_assessment.data_confidence` | `HIGH` or `LOW` |
| `operational_assessment.recommended_action` | `MITIGATE`, `INVESTIGATE` or `PREPARE_ABORT` |
| `operational_assessment.reasons`, `data_quality_flags` | Why |
| `clamped_fields` | Proposed values that exceeded a limit: field, proposed, clamped_to, limit_source, reason |
| `trade_off` | Three options, one `selected`, each with a rationale |
| `trace_metadata` | `rag_ms`, `council_ms`, `total_ms`, and per node `llm`, `fallback` or `deterministic` |

**Consumers must check `recommended_action`.** Unless it is `MITIGATE`, all three values
in `execution_parameters` are `0`, meaning "no actuator change". Only `MITIGATE` should
offer an approve button for setpoints.

### Duplicate guard

The `X-Council-Status` response header is `new`, `forced`, `escalated`, `duplicate`,
`suppressed` or `superseded`. `duplicate` and `suppressed` return an existing
recommendation (a suppressed one may carry an earlier `alert_id`) and are not broadcast
again. A worsening or materially changed alert is re-evaluated. The guard is held in
memory by one server process.

## Decision rules

1. `PREPARE_ABORT`: threshold reached, no time left, or the purge cannot finish in time.
2. Otherwise `INVESTIGATE`: low alert confidence, no verified Graph-RAG context,
   contradictory readings, or supplied limits beyond Node 4's hard limits.
3. Otherwise `MITIGATE`, with values clamped to the limits.

Triage thresholds and hard limits in `.env.example` are **provisional placeholders**.
A process engineer must confirm them before use on real equipment.

## Testing and replay

```bash
pip install -r requirements-dev.txt
pytest                                   # automated tests
python scripts/run_scenarios.py          # scenarios/*.json, no server needed
python scripts/run_scenarios.py --llm    # same, with Ollama narratives
python scripts/replay_audit.py --last 5  # re-run recorded alerts and compare decisions
```

Every run is appended to `runs/council_audit.jsonl` (gitignored).

## Known limitations

- No authentication; use a trusted network only.
- No endpoint records the operator's approve or reject decision.
- The Neo4j query has not been run against a real database.
- Narrative validation checks format and numbers, not whether the reasoning is correct.

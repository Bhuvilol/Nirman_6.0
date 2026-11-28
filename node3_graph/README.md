# Node 3 CSV replay

Replay turns consecutive chamber-drift predictions into observations in Neo4j.
The demo maps one observed run to the Node 4 fixture. The mapping and OEM
limits are simulated. The JSONL export is the handoff for Node 4's agents.

## Replay

Start Neo4j and Ollama in Docker with Bolt and the Ollama API bound to
localhost. The replay defaults to ports 7687 and 11434 and model `qwen3:1.7b`.
Set `NEO4J_PASSWORD` in your shell. Run from the repository root.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r node3_graph/requirements.txt
python node3_graph/replay.py --output /tmp/nirman-assessments.jsonl
```

Use `--all` to include every sustained chamber-drift run. Unmapped runs receive
`manual_review`. A run must span at least three seconds, with at most 1.5
seconds between adjacent samples. The built-in demo mapping applies to wafer
`Day_2024_08_01_Wafer_02` from 430 to 507 seconds.

## Explore

Open Neo4j Browser at <http://127.0.0.1:7474>. After replaying with `--all`,
this query shows all stored drift events for the selected wafer in Graph view.

```cypher
MATCH p = (:Wafer {id: 'Day_2024_08_01_Wafer_02'})-[:HAS_DRIFT_EVENT]->(e:DriftEvent)
RETURN p
ORDER BY e.start_sec
```

To see event counts across wafers, run the following in Table view.

```cypher
MATCH (w:Wafer)-[:HAS_DRIFT_EVENT]->(e:DriftEvent)
RETURN w.id AS wafer, count(DISTINCT e) AS drift_events
ORDER BY drift_events DESC
```

This query shows the evidence for the single explicitly mapped demo event.

```cypher
MATCH observed = (:Wafer)-[:HAS_DRIFT_EVENT]->(:DriftEvent)-[:DEMO_MAPPED_TO]->(s:Subsystem)
MATCH chamber = (:Chamber)-[:HAS_SUBSYSTEM]->(s)
MATCH incident = (s)-[:HAS_INCIDENT]->(:Incident)
MATCH rule = (s)-[:GOVERNED_BY]->(:OEMSpec)
RETURN observed, chamber, incident, rule
```

The handoff includes model observations, retrieved provenance, and the LLM
assessment. Review `status` before handing an event to Node 4. This replay
writes a file for the council integration.

## Replay Node 2 anomaly alerts

Pass `--anomaly-alerts` with a Node 2 dashboard score CSV containing
`wafer_id`, `time_sec`, `anomaly_score`, `above_threshold`, and `alert_started`.
The replay creates one `AnomalyEvent` per marked interval and exports a
manual-review handoff when equipment attribution is unavailable.

```sh
python node3_graph/replay.py --anomaly-alerts \
  --csv node2_kaggle/results/wafer_review/wafer_08_baseline_demo_alerts.csv \
  --output /tmp/node3-baseline-handoff.jsonl
```

```cypher
MATCH p = (:Wafer {id: 'Day_2024_07_02_Wafer_08'})-[:HAS_ANOMALY_EVENT]->(e:AnomalyEvent)
RETURN p ORDER BY e.alert_started_sec
```

## Request a Node 4 advisory

With Node 4 running and the anomaly events imported, run from the repo root.
The enrichment script also requires pandas.

```sh
python node3_graph/review_handoff.py \
  --handoff /tmp/node3-baseline-handoff.jsonl \
  --telemetry node2_kaggle/node2_enriched_dataset.csv.gz \
  --output /tmp/node4-reviewed-handoff.jsonl
python dashboard/build_replay.py \
  --scores node2_kaggle/results/wafer_review/wafer_08_baseline_demo_alerts.csv \
  --handoff /tmp/node4-reviewed-handoff.jsonl \
  --threshold 0.6303748673648933 --output /tmp/nirman-dashboard.html
```

Node 4's advisory route returns manual review and a diagnostic check for events
with unknown equipment attribution. The replay stores each telemetry summary
in Neo4j. Its comparison uses the preceding 12 seconds, with recipe phase
unverified.

For the two Wafer 08 demo alerts, the enrichment also compares nine same-day
peers at the same elapsed time after a detected RF turn-on. The early alert
uses the low-power RF transition. The late alert uses the RF restart with
Gas1Flow near 200 and low Gas5Flow. This is a signal-based comparison. Exact
recipe phase and known-good status require separate run records.

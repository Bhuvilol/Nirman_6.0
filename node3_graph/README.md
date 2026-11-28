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

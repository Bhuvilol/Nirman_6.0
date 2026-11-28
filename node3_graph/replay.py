"""Replay wafer predictions and produce Neo4j-grounded assessments."""
import argparse
import csv
import hashlib
import json
import os
from itertools import groupby
from pathlib import Path
from statistics import mean
from urllib.error import URLError
from urllib.request import Request, urlopen

from neo4j import GraphDatabase, Query
from neo4j.exceptions import DriverError, Neo4jError

ROOT = Path(__file__).resolve().parents[1]
DEMO_EVENT = ("Day_2024_08_01_Wafer_02", 430.0, 507.0)
FIXTURE = ROOT / "node4_council/mocks/sample_graph_rag.json"
RECORD_EVENT = """
MERGE (w:Wafer {id: $wafer_id})
MERGE (e:DriftEvent {id: $event_id})
SET e += $properties
MERGE (w)-[:HAS_DRIFT_EVENT]->(e)
"""
RECORD_ANOMALY = """
MERGE (w:Wafer {id: $wafer_id})
MERGE (e:AnomalyEvent {id: $event_id})
SET e += $properties
MERGE (w)-[:HAS_ANOMALY_EVENT]->(e)
"""
SEED_DEMO = """
MERGE (c:Chamber {id: $chamber_id})
MERGE (s:Subsystem {id: $suspected_subsystem})
MERGE (i:Incident {id: $incident_id})
SET i += $incident
MERGE (o:OEMSpec {id: $oem_id})
SET o += $oem
MERGE (c)-[:HAS_SUBSYSTEM]->(s)
MERGE (s)-[:HAS_INCIDENT]->(i)
MERGE (s)-[:GOVERNED_BY]->(o)
MERGE (r:Resolution {id: $resolution_id})
SET r.summary = $resolution_summary, r.source = 'demo_fixture'
MERGE (i)-[:RESOLVED_BY]->(r)
"""
LINK_DEMO_EVENT = """
MATCH (e:DriftEvent {id: $event_id})
MATCH (c:Chamber {id: $chamber_id})-[:HAS_SUBSYSTEM]->(s:Subsystem {id: $suspected_subsystem})
MERGE (e)-[:DEMO_MAPPED_TO]->(s)
SET e.chamber_id = $chamber_id, e.anomaly_signature = $signature
"""
RETRIEVE = """
MATCH (e:DriftEvent {id: $event_id})-[:DEMO_MAPPED_TO]->(s:Subsystem)
MATCH (c:Chamber)-[:HAS_SUBSYSTEM]->(s)
WHERE c.id = e.chamber_id
MATCH (s)-[:HAS_INCIDENT]->(i:Incident)
MATCH (s)-[:GOVERNED_BY]->(o:OEMSpec)
MATCH (i)-[:RESOLVED_BY]->(r:Resolution {source: "demo_fixture"})
WHERE i.anomaly_signature = e.anomaly_signature
  AND o.anomaly_signature = e.anomaly_signature
  AND i.source = 'demo_fixture' AND o.source = 'demo_fixture'
RETURN i.root_cause AS historical_root_cause,
       r.summary AS prior_resolution_summary,
       {max_valve_adjustment_pct: o.max_valve_adjustment_pct,
        purge_flow_range_sccm: [o.purge_flow_min_sccm, o.purge_flow_max_sccm],
        max_purge_duration_sec: o.max_purge_duration_sec} AS oem_safety_bounds,
       [c.id, s.id, i.id, o.id, r.id] AS graph_trace,
       'demo_fixture' AS source
ORDER BY i.id, o.id
LIMIT 1
"""
FIELDS = ("likely_cause", "supporting_evidence", "uncertainty", "proposed_next_step")


def drift_events(path):
    with path.open(newline="", encoding="utf-8-sig") as source:
        rows = sorted(csv.DictReader(source), key=lambda r: (r["wafer_id"], float(r["time_sec"])))
    for wafer, group in groupby(rows, key=lambda row: row["wafer_id"]):
        run = []
        for row in group:
            if run and (row["predicted_state"] != "Chamber_Drift"
                        or not 0 < float(row["time_sec"]) - float(run[-1]["time_sec"]) <= 1.5):
                yield from summarize(wafer, run)
                run = []
            if row["predicted_state"] == "Chamber_Drift":
                run.append(row)
        if run:
            yield from summarize(wafer, run)


def summarize(wafer, run):
    start, end = float(run[0]["time_sec"]), float(run[-1]["time_sec"])
    if end - start < 3:
        return
    key = json.dumps([wafer, start, end], separators=(",", ":"))
    yield {
        "event_id": "drift-" + hashlib.sha256(key.encode()).hexdigest()[:20],
        "wafer_id": wafer,
        "start_sec": start,
        "end_sec": end,
        "samples": len(run),
        "mean_drift_probability": round(mean(float(r["prob_chamber_drift"]) for r in run), 4),
        "peak_anomaly_score": max(float(r["anomaly_score"]) for r in run),
        "foreline_pressure_first": float(run[0]["ForeLinePressure"]),
        "foreline_pressure_last": float(run[-1]["ForeLinePressure"]),
    }


def seed_demo(session, event_id=None):
    fixture = json.loads(FIXTURE.read_text())
    _, _, incident_id, oem_id = fixture["graph_trace"]
    bounds = fixture["oem_safety_bounds"]
    low, high = bounds["purge_flow_range_sccm"]
    signature = fixture["anomaly_signature"]
    keys = {"chamber_id": fixture["chamber_id"],
            "suspected_subsystem": fixture["suspected_subsystem"]}
    session.run(
        SEED_DEMO, **keys, incident_id=incident_id, oem_id=oem_id,
        resolution_id="Resolution_2025_09",
        resolution_summary=fixture["prior_resolution_summary"],
        incident={"anomaly_signature": signature, "source": "demo_fixture",
                  "root_cause": fixture["historical_root_cause"],
                  "resolution_summary": fixture["prior_resolution_summary"]},
        oem={"anomaly_signature": signature, "source": "demo_fixture",
             "max_valve_adjustment_pct": bounds["max_valve_adjustment_pct"],
             "purge_flow_min_sccm": low, "purge_flow_max_sccm": high,
             "max_purge_duration_sec": bounds["max_purge_duration_sec"]},
    ).consume()
    if event_id is not None:
        session.run(LINK_DEMO_EVENT, **keys, event_id=event_id, signature=signature).consume()


def assess(event, evidence):
    schema = {
        "type": "object", "required": list(FIELDS), "additionalProperties": False,
        "properties": {field: {"type": "string"} for field in FIELDS},
    }
    body = {
        "model": os.getenv("NODE3_OLLAMA_MODEL", "qwen3:1.7b"),
        "stream": False, "think": False, "format": schema,
        "options": {"temperature": 0, "num_predict": 256, "num_thread": 4},
        "messages": [
            {"role": "system", "content": (
                "Assess a simulated wafer anomaly using only the provided evidence. "
                "The subsystem mapping and incident are demo fixtures. State that the "
                "current cause is unconfirmed. Cite the incident ID, propose diagnostics, "
                "and leave equipment settings and actions to operator review. Use one short sentence per field."
            )},
            {"role": "user", "content": json.dumps({"event": event, "evidence": evidence})},
        ],
    }
    base_url = os.getenv("NODE3_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    request = Request(base_url + "/api/chat", json.dumps(body).encode(),
                      {"Content-Type": "application/json"})
    with urlopen(request, timeout=240) as response:
        result = json.loads(json.load(response)["message"]["content"])
    if not isinstance(result, dict) or set(result) != set(FIELDS) or any(
        not isinstance(result[field], str) or not result[field].strip() for field in FIELDS
    ):
        raise ValueError("Ollama returned an invalid assessment")
    return result


def anomaly_events(path):
    """Summarize the sustained alerts already marked by Node 2."""
    with path.open(newline="", encoding="utf-8-sig") as source:
        rows = sorted(csv.DictReader(source), key=lambda r: (r["wafer_id"], float(r["time_sec"])))
    for wafer, group in groupby(rows, key=lambda row: row["wafer_id"]):
        run = []
        for row in group:
            above = row["above_threshold"].lower() == "true"
            if run and (not above or not 0 < float(row["time_sec"]) - float(run[-1]["time_sec"]) <= 0.5):
                yield from summarize_anomaly(wafer, run)
                run = []
            if above:
                run.append(row)
        if run:
            yield from summarize_anomaly(wafer, run)


def summarize_anomaly(wafer, run):
    alert_times = [float(row["time_sec"]) for row in run if row["alert_started"].lower() == "true"]
    if not alert_times:
        return
    if len(alert_times) != 1:
        raise ValueError(f"Expected one alert marker per sustained interval for {wafer}")
    start, end = float(run[0]["time_sec"]), float(run[-1]["time_sec"])
    key = json.dumps([wafer, start, end], separators=(",", ":"))
    yield {
        "event_id": "anomaly-" + hashlib.sha256(key.encode()).hexdigest()[:20],
        "wafer_id": wafer, "start_sec": start, "end_sec": end,
        "alert_started_sec": alert_times[0], "samples": len(run),
        "peak_anomaly_score": max(float(row["anomaly_score"]) for row in run),
        "source": "node2_anomaly_replay",
    }


def process(session, event, mapped):
    event_id = event["event_id"]
    handoff = {"schema_version": 1, "event_id": event_id, "model_evidence": event,
               "status": "manual_review", "requires_human_approval": True,
               "graph_evidence": None, "assessment": None}
    try:
        is_anomaly = event.get("source") == "node2_anomaly_replay"
        query = RECORD_ANOMALY if is_anomaly else RECORD_EVENT
        session.run(query, event_id=event_id, wafer_id=event["wafer_id"],
                    properties=event).consume()
        if not mapped:
            reason = ("No verified subsystem mapping for this anomaly"
                      if is_anomaly else "No demo mapping for this CSV event")
            return handoff | {"reason": reason}
        seed_demo(session, event_id)
        record = session.run(Query(RETRIEVE, timeout=1.5), event_id=event_id).single()
    except (Neo4jError, DriverError) as exc:
        return handoff | {"reason": f"Graph operation failed ({type(exc).__name__})"}
    if record is None:
        return handoff | {"reason": "No matching graph evidence"}
    evidence = record.data()
    handoff["graph_evidence"] = evidence
    try:
        handoff["assessment"] = assess(event, evidence)
    except (URLError, TimeoutError, ValueError, KeyError) as exc:
        return handoff | {"reason": f"LLM assessment failed ({type(exc).__name__})"}
    return handoff | {"status": "demo_assessed"}


def connect_neo4j(password):
    uri = os.getenv("NODE3_NEO4J_URI", "bolt://127.0.0.1:7687")
    return GraphDatabase.driver(uri, auth=(os.getenv("NEO4J_USER", "neo4j"), password),
                                connection_timeout=1.5, connection_acquisition_timeout=1.5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=ROOT / "data/inference_output.csv")
    parser.add_argument("--anomaly-alerts", action="store_true",
                        help="Import a Node 2 score replay with alert markers")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--seed-demo-only", action="store_true",
                        help="Seed the demo knowledge graph without importing model output")
    parser.add_argument("--all", action="store_true", help="Include unmapped drift events")
    args = parser.parse_args()
    password = os.getenv("NEO4J_PASSWORD")
    if not password:
        parser.error("set NEO4J_PASSWORD to your Docker Neo4j password")
    if args.seed_demo_only:
        with connect_neo4j(password) as driver:
            with driver.session(database=os.getenv("NEO4J_DATABASE", "neo4j")) as session:
                seed_demo(session)
        print("Seeded the demo knowledge graph.")
        return
    if args.output is None:
        parser.error("--output is required for replay")
    if args.anomaly_alerts:
        selected = [(event, False) for event in anomaly_events(args.csv)]
    else:
        events = [(e, (e["wafer_id"], e["start_sec"], e["end_sec"]) == DEMO_EVENT)
                  for e in drift_events(args.csv)]
        selected = [(event, mapped) for event, mapped in events if args.all or mapped]
    if not selected:
        parser.error("no matching events in this CSV")
    if args.csv.resolve() == args.output.resolve():
        parser.error("output must differ from the input CSV")
    with connect_neo4j(password) as driver:
        driver.verify_connectivity()
        with driver.session(database=os.getenv("NEO4J_DATABASE", "neo4j")) as session:
            with args.output.open("w", encoding="utf-8") as output:
                for event, mapped in selected:
                    handoff = process(session, event, mapped)
                    output.write(json.dumps(handoff) + "\n")
                    print(event["event_id"], handoff["status"], handoff.get("reason", ""))
    print(f"Wrote {len(selected)} assessment(s) to {args.output}")


if __name__ == "__main__":
    main()

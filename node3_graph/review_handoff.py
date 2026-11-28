"""Attach replay telemetry to an alert and obtain Node 4's advisory disposition."""
import argparse
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

import pandas as pd
from neo4j import Query

from replay import connect_neo4j

from peer_reference import compare

SENSORS = ["Pressure", "ForeLinePressure", "SourceRFLoadPower",
           "SourceRFReflectedPower", "Gas1Flow", "Gas4Flow", "Gas5Flow"]
STORE = """
MATCH (e:AnomalyEvent {id: $event_id})
MERGE (t:TelemetryEvidence {id: $id})
SET t += $properties
MERGE (e)-[:HAS_TELEMETRY_EVIDENCE]->(t)
FOREACH (peer IN $peers |
  MERGE (w:Wafer {id: peer.wafer_id})
  MERGE (t)-[r:COMPARED_WITH]->(w)
  SET r += peer.signals
)
RETURN t.id AS id
"""
RETRIEVE_CONTEXT = """
MATCH (w:Wafer)-[:HAS_ANOMALY_EVENT]->(e:AnomalyEvent {id: $event_id})
  -[:HAS_TELEMETRY_EVIDENCE]->(t:TelemetryEvidence {id: $evidence_ref})
RETURN [w.id, e.id, t.id] AS graph_trace,
       [(w)-[:HAS_PROCESS_RUN]->(p:ProcessRun) | p {.*}] AS process_runs,
       [(w)-[:HAS_OES_SUMMARY]->(o:OesSummary) | o {.*}] AS oes_summaries,
       [(w)-[:HAS_ETCH_MEASUREMENTS]->(m:EtchMeasurementSummary) | m {.*}] AS etch_summaries,
       [(t)-[r:COMPARED_WITH]->(p:Wafer) | {wafer_id: p.id, signals: properties(r)}] AS peers
"""


def enrich(event, telemetry, source):
    evidence = event["model_evidence"]
    start, end = evidence["start_sec"], evidence["end_sec"]
    rows = telemetry[telemetry["wafer_id"].eq(evidence["wafer_id"])]
    times = rows["time_sec"]
    before = rows[times.ge(start - 12) & times.lt(start)]
    during = rows[times.between(start, end)]
    if before.empty or during.empty:
        raise ValueError(f"Missing telemetry for {event['event_id']}")
    signals = {key: {"before_mean": float(before[key].mean()),
                     "event_mean": float(during[key].mean())} for key in SENSORS}
    peer_reference = compare(evidence, telemetry)
    return {
        "peer_reference": peer_reference,
        "source": source.name, "comparison": "preceding 12 seconds; recipe phase unverified",
        "before_start_sec": float(before["time_sec"].min()),
        "before_end_sec": float(before["time_sec"].max()),
        "event_start_sec": start, "event_end_sec": end, "signals": signals,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--handoff", type=Path, required=True)
    parser.add_argument("--telemetry", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--requests", type=Path, help="Save the exact Node 4 request bodies")
    parser.add_argument("--council-url", default="http://127.0.0.1:8004")
    args = parser.parse_args()
    events = [json.loads(line) for line in args.handoff.read_text().splitlines()]
    telemetry = pd.read_csv(args.telemetry, usecols=["wafer_id", "time_sec", *SENSORS])
    database = os.getenv("NEO4J_DATABASE", "neo4j")
    results, requests = [], []
    with connect_neo4j(os.environ["NEO4J_PASSWORD"]) as driver:
        for event in events:
            detail = enrich(event, telemetry, args.telemetry)
            event_id = event["event_id"]
            evidence_ref = event_id + "-telemetry"
            properties = {
                **detail,
                "signals": json.dumps(detail["signals"], allow_nan=False),
                "peer_reference": json.dumps(detail["peer_reference"], allow_nan=False)
                if detail["peer_reference"] else None,
            }
            peers = [{"wafer_id": wafer, "signals": signals}
                     for wafer, signals in (detail["peer_reference"] or {}).get("peer_samples", {}).items()]
            records, _, _ = driver.execute_query(
                STORE, event_id=event_id, id=evidence_ref, properties=properties,
                peers=peers, database_=database,
            )
            if len(records) != 1:
                raise ValueError(f"Expected one Neo4j event matching {event_id}")
            with driver.session(database=database) as session:
                context_record = session.run(Query(RETRIEVE_CONTEXT, timeout=1.5),
                                             event_id=event_id, evidence_ref=evidence_ref).single(strict=True)
                context = context_record.data()
            payload = {
                "event_id": event_id, "wafer_id": event["model_evidence"]["wafer_id"],
                "status": event["status"], "evidence_ref": evidence_ref,
                "signals": detail["signals"], "graph_trace": context["graph_trace"],
                "peer_reference": detail["peer_reference"],
            }
            requests.append(payload)
            request = Request(
                args.council_url.rstrip("/") + "/api/v1/review-anomaly",
                json.dumps(payload, allow_nan=False).encode(),
                {"Content-Type": "application/json"},
            )
            with urlopen(request, timeout=15) as response:
                advisory = json.load(response)
            if advisory["event_id"] != event_id or advisory["evidence_ref"] != evidence_ref:
                raise ValueError(f"Node 4 response mismatched {event_id}")
            results.append(event | {"telemetry_evidence": detail, "wafer_graph_context": context,
                                    "council": advisory})
    args.output.write_text("".join(json.dumps(record) + "\n" for record in results))
    if args.requests is not None:
        args.requests.write_text("".join(json.dumps(payload) + "\n" for payload in requests))


if __name__ == "__main__":
    main()

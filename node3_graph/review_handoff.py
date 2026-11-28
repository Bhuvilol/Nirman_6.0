"""Attach replay telemetry to an alert and obtain Node 4's advisory disposition."""
import argparse
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

import pandas as pd
from neo4j import GraphDatabase

from peer_reference import compare

SENSORS = ["Pressure", "ForeLinePressure", "SourceRFLoadPower",
           "SourceRFReflectedPower", "Gas1Flow", "Gas4Flow", "Gas5Flow"]
STORE = """
MATCH (e:AnomalyEvent {id: $event_id})
MERGE (t:TelemetryEvidence {id: $id})
SET t += $properties
MERGE (e)-[:HAS_TELEMETRY_EVIDENCE]->(t)
RETURN t.id AS id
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
    parser.add_argument("--council-url", default="http://127.0.0.1:8004")
    args = parser.parse_args()
    events = [json.loads(line) for line in args.handoff.read_text().splitlines()]
    telemetry = pd.read_csv(args.telemetry, usecols=["wafer_id", "time_sec", *SENSORS])
    uri = os.getenv("NODE3_NEO4J_URI", "bolt://127.0.0.1:7687")
    results = []
    with GraphDatabase.driver(uri, auth=(os.getenv("NEO4J_USER", "neo4j"),
                                         os.environ["NEO4J_PASSWORD"])) as driver:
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
            records, _, _ = driver.execute_query(
                STORE, event_id=event_id, id=evidence_ref, properties=properties,
                database_=os.getenv("NEO4J_DATABASE", "neo4j"),
            )
            if len(records) != 1:
                raise ValueError(f"Expected one Neo4j event matching {event_id}")
            request = Request(
                args.council_url.rstrip("/") + "/api/v1/review-anomaly",
                json.dumps({"event_id": event_id, "wafer_id": event["model_evidence"]["wafer_id"],
                            "status": event["status"], "evidence_ref": evidence_ref,
                            "signals": detail["signals"],
                            "peer_reference": detail["peer_reference"]}, allow_nan=False).encode(),
                {"Content-Type": "application/json"},
            )
            with urlopen(request, timeout=15) as response:
                advisory = json.load(response)
            if advisory["event_id"] != event_id or advisory["evidence_ref"] != evidence_ref:
                raise ValueError(f"Node 4 response mismatched {event_id}")
            results.append(event | {"telemetry_evidence": detail, "council": advisory})
    args.output.write_text("".join(json.dumps(record) + "\n" for record in results))


if __name__ == "__main__":
    main()

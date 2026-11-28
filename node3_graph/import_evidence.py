"""Import wafer-level evidence from the enriched Node 2 dataset into Neo4j."""
import argparse
import json
import os
from pathlib import Path

import pandas as pd

from replay import ROOT, connect_neo4j

PROCESS_QUERY = """
UNWIND $rows AS row
MERGE (w:Wafer {id: row.wafer_id})
MERGE (day:ProcessDay {id: row.day_id})
MERGE (w)-[:PROCESSED_ON]->(day)
MERGE (p:ProcessRun {id: row.wafer_id})
SET p += row.properties
MERGE (w)-[:HAS_PROCESS_RUN]->(p)
WITH row, p
UNWIND row.profiles AS profile
MERGE (channel:SensorChannel {id: profile.channel})
MERGE (s:SensorProfile {id: profile.id})
SET s += profile
MERGE (p)-[:HAS_SENSOR_PROFILE]->(s)
MERGE (s)-[:MEASURES_CHANNEL]->(channel)
"""
CONTEXT_QUERY = """
UNWIND $rows AS row
MATCH (w:Wafer {id: row.wafer_id})
FOREACH (_ IN CASE WHEN row.oes IS NULL THEN [] ELSE [1] END |
  MERGE (o:OesSummary {id: row.wafer_id})
  SET o += row.oes
  MERGE (w)-[:HAS_OES_SUMMARY]->(o)
)
FOREACH (measurement IN row.metrology |
  MERGE (m:EtchMeasurementSummary {id: measurement.id})
  SET m += measurement
  MERGE (w)-[:HAS_ETCH_MEASUREMENTS]->(m)
)
"""
PEER_QUERY = """
UNWIND $rows AS row
MATCH (e:TelemetryEvidence {id: row.evidence_id})
MATCH (w:Wafer {id: row.wafer_id})
MERGE (e)-[r:COMPARED_WITH]->(w)
SET r += row.signals
"""


def summary(row, prefix):
    return {k.removeprefix(prefix): float(v) for k, v in row.items()
            if k.startswith(prefix) and pd.notna(v)}


def make_records(data, source):
    raw = [k for k in data if k not in {"wafer_id", "time_sec"}
           and not k.startswith("context_") and not k.endswith(("_mean_5s", "_std_5s"))]
    runs, contexts = [], []
    for wafer, g in data.groupby("wafer_id"):
        stats = g[raw].agg(["count", "min", "mean", "max"])
        profiles = [
            {"id": f"{wafer}:{channel}", "channel": channel, "samples": int(stats[channel]["count"]),
             **{name: float(stats[channel][name]) for name in ("min", "mean", "max")}}
            for channel in raw if stats[channel]["count"]
        ]
        runs.append({
            "wafer_id": wafer, "day_id": wafer.split("_Wafer_")[0].removeprefix("Day_"),
            "properties": {"samples": len(g), "start_sec": float(g.time_sec.min()),
                           "end_sec": float(g.time_sec.max()), "source": source.name},
            "profiles": profiles,
        })
        row = g.iloc[0]
        measurements = []
        for sites in (9, 89):
            values = summary(row, f"context_{sites}pt_")
            if values:
                measurements.append({"id": f"{wafer}:{sites}pt", "campaign_sites": sites,
                                     "source": f"Si_Oxide_etch_{sites}_points.csv", **values})
        oes = summary(row, "context_oes_")
        if oes:
            oes["source"] = wafer.split("_Wafer_")[0] + ".nc"
        contexts.append({"wafer_id": wafer, "oes": oes or None, "metrology": measurements})
    return runs, contexts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path,
                        default=ROOT / "node2_kaggle/node2_enriched_dataset.csv.gz")
    args = parser.parse_args()
    password = os.getenv("NEO4J_PASSWORD")
    if not password:
        parser.error("set NEO4J_PASSWORD")
    runs, contexts = make_records(pd.read_csv(args.dataset), args.dataset)
    database = os.getenv("NEO4J_DATABASE", "neo4j")
    with connect_neo4j(password) as driver:
        for start in range(0, len(runs), 20):
            driver.execute_query(PROCESS_QUERY, rows=runs[start:start + 20], database_=database)
            driver.execute_query(CONTEXT_QUERY, rows=contexts[start:start + 20], database_=database)
        records, _, _ = driver.execute_query(
            "MATCH (e:TelemetryEvidence) WHERE e.peer_reference IS NOT NULL "
            "RETURN e.id AS id, e.peer_reference AS reference", database_=database,
        )
        peers = [
            {"evidence_id": record["id"], "wafer_id": wafer, "signals": signals}
            for record in records
            for wafer, signals in json.loads(record["reference"])["peer_samples"].items()
        ]
        driver.execute_query(PEER_QUERY, rows=peers, database_=database)
    print(f"Imported evidence for {len(runs)} wafers and linked {len(peers)} peer comparisons.")


if __name__ == "__main__":
    main()

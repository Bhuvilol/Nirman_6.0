"""Replay Wafer 08 through the fitted baseline, Neo4j, Node 4 and dashboard."""
import argparse
from pathlib import Path
import subprocess
import sys

import joblib
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from node2_kaggle.evaluate import alerts
from node2_kaggle.score import score

WAFER = "Day_2024_07_02_Wafer_08"
DEMO_THRESHOLD = 0.6303748673648933


def run(script, *arguments):
    subprocess.run([sys.executable, str(ROOT / script), *map(str, arguments)], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--telemetry", type=Path,
                        default=ROOT / "node2_kaggle/node2_enriched_dataset.csv.gz")
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--council-url", default="http://127.0.0.1:8004")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    bundle = joblib.load(args.model)
    telemetry = pd.read_csv(args.telemetry, usecols=["wafer_id", "time_sec", *bundle["features"]])
    wafer = telemetry[telemetry["wafer_id"].eq(WAFER)]
    if wafer.empty:
        parser.error(f"{WAFER} is missing from the telemetry")
    scores = score(wafer, bundle, DEMO_THRESHOLD)
    times = alerts(scores["time_sec"].to_numpy(), scores["anomaly_score"].to_numpy(), DEMO_THRESHOLD)
    scores["alert_started"] = scores["time_sec"].isin(times)
    scores_csv = args.output / "scores.csv"
    scores.to_csv(scores_csv, index=False)

    handoff = args.output / "node3.jsonl"
    reviewed = args.output / "node4.jsonl"
    run("node3_graph/import_evidence.py", "--dataset", args.telemetry)
    run("node3_graph/replay.py", "--anomaly-alerts", "--csv", scores_csv, "--output", handoff)
    run("node3_graph/review_handoff.py", "--handoff", handoff, "--telemetry", args.telemetry,
        "--output", reviewed, "--council-url", args.council_url)
    run("dashboard/build_replay.py", "--scores", scores_csv, "--handoff", reviewed,
        "--threshold", DEMO_THRESHOLD, "--output", args.output / "dashboard.html")
    print(f"{len(scores):,} scores and {len(times)} alerts. Open {args.output / 'dashboard.html'}")


if __name__ == "__main__":
    main()

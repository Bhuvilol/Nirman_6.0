"""Replay Wafer 08 through the fitted baseline, Neo4j, Node 4 and dashboard."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import urlopen

import joblib
import pandas as pd
import sklearn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from node2_kaggle.evaluate import alerts
from node2_kaggle.score import score

WAFER = "Day_2024_07_02_Wafer_08"
DEMO_THRESHOLD = 0.6303748673648933


def run(script, *arguments):
    subprocess.run([sys.executable, str(ROOT / script), *map(str, arguments)], check=True)


@contextmanager
def council_service(url, output):
    if url is not None:
        yield url
        return

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    log = output / "node4-service.log"
    with log.open("w") as stream:
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app",
             "--app-dir", str(ROOT / "node4_council"), "--host", "127.0.0.1", "--port", str(port)],
            env=os.environ | {"LLM_PROVIDER": "mock", "USE_MOCK_GRAPH_RAG": "true"},
            stdout=stream, stderr=subprocess.STDOUT,
        )
        try:
            deadline = monotonic() + 25
            while monotonic() < deadline and process.poll() is None:
                try:
                    with urlopen(url + "/health", timeout=1) as response:
                        if json.load(response).get("service") == "node4-council":
                            break
                except URLError:
                    pass
                sleep(0.2)
            else:
                raise RuntimeError(f"Node 4 failed to start. See {log}")
            yield url
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def load_model(path, telemetry):
    if path.exists():
        bundle = joblib.load(path)
        if bundle["sklearn_version"] != sklearn.__version__:
            raise ValueError(f"Install scikit-learn=={bundle['sklearn_version']} or use a new model path")
        return bundle

    features = json.loads((ROOT / "node2_kaggle/features.json").read_text())["baseline"]
    from node2_kaggle.train import fit

    rows = pd.read_csv(telemetry, usecols=features)
    bundle = {"model": fit(rows, features), "features": features,
              "sklearn_version": sklearn.__version__}
    path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, path)
    return bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--telemetry", type=Path,
                        default=ROOT / "node2_kaggle/node2_enriched_dataset.csv.gz")
    parser.add_argument("--model", type=Path, help="Existing baseline model or destination for refit")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--council-url", help="Use an existing Node 4 service instead of starting a local one")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    if not os.getenv("NEO4J_PASSWORD"):
        parser.error("set NEO4J_PASSWORD for the demo Neo4j database")
    bundle = load_model(args.model or args.output / "node2_baseline.joblib", args.telemetry)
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
    with council_service(args.council_url, args.output) as url:
        run("node3_graph/review_handoff.py", "--handoff", handoff, "--telemetry", args.telemetry,
            "--output", reviewed, "--council-url", url,
            "--requests", args.output / "node4_requests.jsonl")
    run("dashboard/build_replay.py", "--scores", scores_csv, "--handoff", reviewed,
        "--threshold", DEMO_THRESHOLD, "--output", args.output / "dashboard.html")
    print(f"{len(scores):,} scores and {len(times)} alerts. Open {args.output / 'dashboard.html'}")


if __name__ == "__main__":
    main()

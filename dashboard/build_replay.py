"""Build an offline dashboard from Node 2 scores and the Node 3 handoff."""
import argparse
import csv
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scores", type=Path, required=True)
    parser.add_argument("--handoff", type=Path, required=True)
    parser.add_argument("--threshold", type=float, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    with args.scores.open(newline="") as source:
        rows = list(csv.DictReader(source))
    wafers = {row["wafer_id"] for row in rows}
    if len(wafers) != 1:
        parser.error("scores must contain one wafer")
    wafer = wafers.pop()
    points = sorted((float(row["time_sec"]), float(row["anomaly_score"])) for row in rows)
    expected = {float(row["time_sec"]) for row in rows if row["alert_started"].lower() == "true"}
    alerts = []
    for line in args.handoff.read_text().splitlines():
        record = json.loads(line)
        event = record["model_evidence"]
        if event["wafer_id"] == wafer:
            alerts.append({**event, "status": record["status"], "reason": record.get("reason", ""),
                           "council": record.get("council"),
                           "wafer_graph_context": record.get("wafer_graph_context")})
    if len(alerts) != len(expected) or {event["alert_started_sec"] for event in alerts} != expected:
        parser.error("handoff events do not match the score CSV alert markers")
    alerts.sort(key=lambda event: event["alert_started_sec"])

    payload = json.dumps({"wafer": wafer, "threshold": args.threshold,
                          "points": points, "alerts": alerts}, allow_nan=False)
    template = Path(__file__).with_name("replay.html").read_text()
    args.output.write_text(template.replace("__REPLAY_DATA__", payload.replace("<", "\\u003c")))


if __name__ == "__main__":
    main()

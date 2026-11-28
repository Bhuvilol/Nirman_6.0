"""Compare sustained alerts using independently reviewed wafer timelines."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd


def alerts(times, scores, threshold):
    indices = np.flatnonzero(scores >= threshold)
    hits = times[indices]
    breaks = (np.diff(indices) != 1) | (np.diff(hits) > 0.5)
    runs = np.split(hits, np.flatnonzero(breaks) + 1)
    # Report when the alert becomes actionable, after three seconds of evidence.
    return [run[np.searchsorted(run, run[0] + 3 - 1e-8)]
            for run in runs if len(run) and run[-1] - run[0] >= 3 - 1e-8]


def evaluate(wafers, threshold):
    missed = false = 0
    delays = []
    for times, scores, events in wafers:
        remaining = events.copy()
        for time in alerts(times, scores, threshold):
            match = next((i for i, (start, end) in enumerate(remaining) if start <= time <= end), None)
            if match is None:
                false += 1
            else:
                start, _ = remaining.pop(match)
                delays.append(float(time - start))
        missed += len(remaining)
    return {
        "wafers": len(wafers), "detected_events": len(delays), "missed_events": missed,
        "false_alerts": false, "false_alerts_per_wafer": false / len(wafers),
        "median_detection_delay_sec": float(np.median(delays)) if delays else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scores", type=Path, required=True)
    parser.add_argument("--reviewed", type=Path, required=True)
    parser.add_argument("--max-false-alerts-per-wafer", type=float, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not np.isfinite(args.max_false_alerts_per_wafer) or args.max_false_alerts_per_wafer < 0:
        parser.error("False-alert budget must be finite and non-negative")
    scores = pd.read_csv(args.scores)
    reviewed = json.loads(args.reviewed.read_text())
    names = [row["wafer_id"] for row in reviewed]
    if len(names) != len(set(names)) or not set(names) <= set(scores["wafer_id"]):
        parser.error("Reviewed wafer IDs must be unique and present in the score file")
    groups = {key: group.sort_values("time_sec") for key, group in scores.groupby("wafer_id")}
    report = {}
    for name in ("baseline", "candidate"):
        partitions = {"validation": [], "test": []}
        for row in reviewed:
            group = groups[row["wafer_id"]]
            times = group["time_sec"].to_numpy()
            events = sorted(tuple(event) for event in row["events"])
            if any(not times[0] <= start < end <= times[-1] for start, end in events):
                parser.error("Each reviewed event must be inside that wafer's scored timeline")
            if any(previous[1] >= current[0] for previous, current in zip(events, events[1:])):
                parser.error("Reviewed event windows must be non-overlapping")
            partitions[row["split"]].append((times, group[f"{name}_anomaly_score"].to_numpy(), events))
        for split, wafers in partitions.items():
            if not wafers or not any(events for _, _, events in wafers):
                parser.error(f"{split} must include independently reviewed anomaly windows")
        validation = partitions["validation"]
        values = np.concatenate([values for _, values, _ in validation])
        thresholds = np.r_[np.quantile(values, np.linspace(0.5, 1, 101)),
                           np.nextafter(values.max(), np.inf)]
        options = []
        for threshold in np.unique(thresholds):
            metrics = evaluate(validation, threshold)
            if metrics["false_alerts_per_wafer"] <= args.max_false_alerts_per_wafer:
                options.append((float(threshold), metrics))
        threshold, metrics = min(options, key=lambda option: rank(option[1]))
        report[name] = {"threshold_out_of_fold": threshold, "validation": metrics}

    winner = min(report, key=lambda name: rank(report[name]["validation"]))
    # Reveal test metrics only after both operating points and the winner are selected.
    for name, result in report.items():
        test = []
        for row in reviewed:
            if row["split"] == "test":
                group = groups[row["wafer_id"]]
                test.append((group["time_sec"].to_numpy(), group[f"{name}_anomaly_score"].to_numpy(),
                             sorted(tuple(event) for event in row["events"])))
        result["test"] = evaluate(test, result["threshold_out_of_fold"])
    output = {"selected_on_validation": winner, "models": report}
    args.output.write_text(json.dumps(output, indent=2) + "\n")
    print(json.dumps(output, indent=2))


def rank(metrics):
    delay = metrics["median_detection_delay_sec"]
    return metrics["missed_events"], metrics["false_alerts"], float("inf") if delay is None else delay


if __name__ == "__main__":
    main()

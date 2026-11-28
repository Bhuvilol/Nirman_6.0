"""Score an ordered telemetry CSV for a dashboard using a trusted local model."""
import argparse
import re
from pathlib import Path

import joblib
import pandas as pd
import sklearn


def score(rows, bundle, threshold=None):
    keys = ["wafer_id", "time_sec"]
    rows = rows.sort_values(keys).reset_index(drop=True)
    if rows.duplicated(keys).any():
        raise ValueError("Repeated wafer/timestamp in telemetry")
    values = rows.copy()
    for feature in bundle["features"]:
        match = re.fullmatch(r"(.+)_(mean|std)_5s", feature)
        if not match:
            continue
        sensor, statistic = match.groups()
        for _, group in rows.groupby("wafer_id", sort=False):
            series = pd.Series(group[sensor].to_numpy(),
                               index=pd.to_timedelta(group["time_sec"], unit="s"))
            window = series.rolling("5s", min_periods=1)
            result = window.mean() if statistic == "mean" else window.std(ddof=0)
            values.loc[group.index, feature] = result.to_numpy()
    result = rows[keys].copy()
    result["anomaly_score"] = -bundle["model"].score_samples(values[bundle["features"]])
    if threshold is not None:
        result["above_threshold"] = result["anomaly_score"].ge(threshold)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--threshold", type=float)
    args = parser.parse_args()
    bundle = joblib.load(args.model)
    if bundle["sklearn_version"] != sklearn.__version__:
        parser.error(f"Install scikit-learn=={bundle['sklearn_version']} to load this model")
    result = score(pd.read_csv(args.input), bundle, args.threshold)
    result.to_csv(args.output, index=False)
    print(f"Scored {len(result):,} rows to {args.output}")


if __name__ == "__main__":
    main()

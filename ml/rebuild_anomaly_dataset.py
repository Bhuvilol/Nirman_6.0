"""Build a decoded telemetry dataset and score unseen wafers with temporal features."""
import argparse
from pathlib import Path

from netCDF4 import Dataset
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.model_selection import GroupKFold

WINDOW_SECONDS = 5
TEMPORAL_SENSORS = [
    "Pressure", "ForeLinePressure", "HeliumBPFlow", "HeliumBPPressure",
    "SourceRFLoadPower", "SourceRFReflectedPower", "PlatenRFReflectedPower",
    "Gas1Flow", "Gas2Flow", "Gas4Flow", "Gas5Flow",
]


def process_wafers(data_dir):
    with Dataset(data_dir / "Dictionary_process.nc") as dictionary:
        lookup = np.asarray(dictionary["data"][:])
    with Dataset(data_dir / "Process_data.nc") as source:
        for wafer_id, group in source.groups.items():
            features = [f.removeprefix("Stat3_Etch_MV_") for f in group["feature"][:]]
            values = lookup[np.asarray(group["data"][:])]
            frame = pd.DataFrame(values, columns=features)
            frame.insert(0, "time_sec", np.asarray(group["times"][:]))
            frame.insert(0, "wafer_id", wafer_id)
            yield frame.sort_values("time_sec"), features


def temporal_features(frame):
    # Treat timestamps as relative numeric values within each wafer.
    indexed = frame.set_index(pd.to_timedelta(frame["time_sec"], unit="s"))
    sensors = [column for column in TEMPORAL_SENSORS if column in frame]
    values = indexed[sensors]
    window = values.rolling(f"{WINDOW_SECONDS}s", min_periods=1)
    result = frame.copy()
    for column in sensors:
        result[f"{column}_mean_5s"] = window[column].mean().to_numpy()
        result[f"{column}_std_5s"] = window[column].std(ddof=0).to_numpy()
    return result


def metrology_context(data_dir):
    tables = []
    for sites in (9, 89):
        table = pd.read_csv(data_dir / f"Si_Oxide_etch_{sites}_points.csv")
        table = table.dropna(subset=["experiment_key", "wafer_number"])
        date = table["experiment_key"].str.extract(r"^(\d{4}-\d{2}-\d{2})")[0]
        suffix = table["wafer_number"].astype(int).astype(str).str.zfill(2)
        table["wafer_id"] = "Day_" + date.str.replace("-", "_") + "_Wafer_" + suffix
        # The telemetry key cannot distinguish multiple campaigns on one date and wafer.
        if table.groupby("wafer_id")["lot_number"].nunique().gt(1).any():
            raise ValueError("Ambiguous metrology-to-telemetry wafer key")
        summary = table.groupby("wafer_id")[["si_etch", "oxide_etch"]].agg(
            ["count", "mean", "std", "min", "max"]
        )
        summary.columns = [f"context_{sites}pt_{metric}_{stat}" for metric, stat in summary]
        tables.append(summary)
    return pd.concat(tables, axis=1)


def oes_context(data_dir):
    records = []
    with Dataset(data_dir / "Dictionary_OES.nc") as dictionary:
        lookup = np.asarray(dictionary["data"][:])
    for path in sorted(data_dir.glob("Day_*.nc")):
        with Dataset(path) as source:
            for name, group in source.groups.items():
                # Sparse sampling of optical channels and time for descriptive wafer context.
                codes = np.asarray(group["data"][::50, ::64])
                spectra = lookup[codes]
                times = group["times"]
                records.append({
                    "wafer_id": f"{path.stem}_{name}",
                    "context_oes_spectra_count": len(times),
                    "context_oes_duration_sec": float(times[-1] - times[0]),
                    "context_oes_sampled_mean": float(np.mean(spectra)),
                    "context_oes_sampled_std": float(np.std(spectra)),
                })
    return pd.DataFrame.from_records(records).set_index("wafer_id")


def score_held_out(data, raw_features, temporal):
    output = data[["wafer_id", "time_sec"]].copy()
    folds = GroupKFold(n_splits=5)
    for fold, (train, test) in enumerate(folds.split(data, groups=data["wafer_id"]), 1):
        output.loc[test, "held_out_fold"] = fold
        for label, cols in (("baseline", raw_features), ("candidate", raw_features + temporal)):
            model = IsolationForest(n_estimators=100, max_samples=512, random_state=42,
                                    n_jobs=4)
            model.fit(data.loc[train, cols])
            features = data.loc[test, cols]
            output.loc[test, f"{label}_anomaly_score"] = -model.score_samples(features)
    output["held_out_fold"] = output["held_out_fold"].astype(int)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--output-dir", type=Path, default=Path("MODELOUTPUT"))
    args = parser.parse_args()
    frames = []
    shared_features = None
    for frame, columns in process_wafers(args.data_dir):
        columns = set(columns)
        shared_features = columns if shared_features is None else shared_features & columns
        frames.append(temporal_features(frame))
    data = pd.concat(frames, ignore_index=True)
    raw_features = [c for c in data if c in shared_features]
    temporal = [f"{c}_{stat}_5s" for c in TEMPORAL_SENSORS if c in shared_features
                for stat in ("mean", "std")]
    merged = data.join(metrology_context(args.data_dir), on="wafer_id", validate="many_to_one")
    merged = merged.join(oes_context(args.data_dir), on="wafer_id", validate="many_to_one")
    scores = score_held_out(data, raw_features, temporal)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    merged.to_csv(args.output_dir / "node2_enriched_dataset.csv.gz", index=False,
                  float_format="%.9g")
    scores.to_csv(args.output_dir / "node2_recalculated_anomalies.csv", index=False,
                  float_format="%.9g")
    print(f"{len(data):,} rows, {data.wafer_id.nunique()} wafers, "
          f"{len(raw_features)} raw and {len(temporal)} temporal features")
    print("Wafers with context:", {
        c: merged.loc[merged[c].notna(), "wafer_id"].nunique()
        for c in ("context_9pt_si_etch_count", "context_89pt_si_etch_count",
                  "context_oes_spectra_count")
    })


if __name__ == "__main__":
    main()

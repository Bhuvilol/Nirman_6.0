"""Export the checked-in NetCDF telemetry to Node 2's live replay CSV format."""
import argparse
from pathlib import Path

import pandas as pd

from rebuild_anomaly_dataset import process_wafers, temporal_features

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--output", type=Path,
                        default=ROOT / "node2_kaggle/node2_enriched_dataset.csv.gz")
    args = parser.parse_args()
    frames = [temporal_features(frame) for frame, _ in process_wafers(args.data_dir)]
    if not frames:
        parser.error(f"No wafer telemetry found in {args.data_dir}")
    data = pd.concat(frames, ignore_index=True).sort_values(
        ["wafer_id", "time_sec"], kind="stable").reset_index(drop=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    data.to_csv(args.output, index=False, float_format="%.9g")
    print(f"Wrote {len(data):,} raw telemetry rows from {data.wafer_id.nunique()} wafers to {args.output}")


if __name__ == "__main__":
    main()

"""Train isolated wafer folds, combine out-of-fold scores, or refit a selected model."""
import argparse
import json
from pathlib import Path

import joblib
import pandas as pd
import sklearn
from sklearn.ensemble import IsolationForest

KEYS = ["wafer_id", "time_sec"]
MODELS = ("baseline", "candidate")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("fold", "combine", "refit"))
    parser.add_argument("--input", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fold", type=int, choices=range(1, 6))
    parser.add_argument("--model", choices=MODELS)
    args = parser.parse_args()
    if args.mode == "fold" and args.fold is None:
        parser.error("fold mode requires --fold")
    if args.mode == "refit" and args.model is None:
        parser.error("refit mode requires --model")

    manifest = json.loads((args.input / "features.json").read_text())
    assignments = pd.read_csv(args.input / "wafer_folds.csv")
    columns = KEYS + manifest["candidate"]
    if args.mode == "combine":
        columns = KEYS
    dataset_path = next(
        (args.input / name for name in (
            "node2_enriched_dataset.csv.gz", "node2_enriched_dataset.csv"
        ) if (args.input / name).is_file()),
        None,
    )
    if dataset_path is None:
        raise FileNotFoundError(
            f"No node2_enriched_dataset.csv or .csv.gz found in {args.input}"
        )
    rows = pd.read_csv(dataset_path, usecols=columns)
    rows = rows.merge(assignments, on="wafer_id", how="left", validate="many_to_one")
    if rows["fold"].isna().any():
        raise ValueError("Fold manifest does not cover all dataset wafers")
    args.output.mkdir(parents=True, exist_ok=True)

    if args.mode == "combine":
        parts = []
        for fold in range(1, 6):
            part = pd.read_csv(args.output / f"fold_{fold}_scores.csv")
            expected = rows.loc[rows["fold"].eq(fold), KEYS + ["fold"]].reset_index(drop=True)
            pd.testing.assert_frame_equal(part[KEYS + ["fold"]], expected)
            if part[[f"{name}_anomaly_score" for name in MODELS]].isna().any().any():
                raise ValueError(f"Missing anomaly scores in fold {fold}")
            parts.append(part)
        combined = pd.concat(parts, ignore_index=True)
        combined.to_csv(args.output / "out_of_fold_scores.csv", index=False)
        print(f"Combined {len(combined):,} scores across five folds.")
        return

    if args.mode == "refit":
        model = fit(rows, manifest[args.model])
        joblib.dump({"model": model, "features": manifest[args.model],
                     "sklearn_version": sklearn.__version__},
                    args.output / f"node2_{args.model}.joblib")
        print(f"Refit {args.model} on {len(rows):,} samples.")
        return

    held_out = rows["fold"].eq(args.fold)
    train, test = rows.loc[~held_out], rows.loc[held_out]
    if train.empty or test.empty:
        raise ValueError(f"Empty training or test set for fold {args.fold}")
    scores = test[KEYS + ["fold"]].copy()
    for name in MODELS:
        features = manifest[name]
        model = fit(train, features)
        scores[f"{name}_anomaly_score"] = -model.score_samples(test[features])
    path = args.output / f"fold_{args.fold}_scores.csv"
    scores.to_csv(path, index=False)
    print(f"{path}: {len(test):,} samples from {test.wafer_id.nunique()} held-out wafers.")


def fit(rows, features):
    return IsolationForest(n_estimators=100, max_samples=512, random_state=42,
                           n_jobs=4).fit(rows[features])


if __name__ == "__main__":
    main()

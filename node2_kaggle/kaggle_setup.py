"""Stage private Kaggle Dataset and CPU notebook metadata."""
import argparse
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent


def write_json(path, payload):
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", required=True, help="Kaggle username launching the notebooks")
    parser.add_argument("--dataset", required=True, help="Dataset handle, owner/slug")
    parser.add_argument("--license", help="Kaggle license ID for an upload you own")
    parser.add_argument("--folds", type=int, choices=range(1, 6), nargs="+", default=range(1, 6))
    args = parser.parse_args()
    if len(args.dataset.split("/")) != 2 or not all(args.dataset.split("/")):
        parser.error("--dataset must be owner/slug")
    stage = ROOT / "staging"
    if args.license:
        upload = stage / "dataset"
        upload.mkdir(parents=True, exist_ok=True)
        for name in ("node2_enriched_dataset.csv.gz", "features.json", "wafer_folds.csv", "train.py"):
            shutil.copy2(ROOT / name, upload / name)
        write_json(upload / "dataset-metadata.json", {
            "id": args.dataset, "title": "NanoShield Node 2 Training",
            "licenses": [{"name": args.license}],
        })

    for fold in args.folds:
        kernel = stage / f"fold-{fold}"
        kernel.mkdir(parents=True, exist_ok=True)
        notebook = json.loads((ROOT / "train_fold.ipynb").read_text())
        cell = notebook["cells"][1]
        train_script = (ROOT / "train.py").read_text(encoding="utf-8")
        cell["source"] = [
            f"FOLD = {fold}\n" if line.startswith("FOLD =") else
            f"TRAIN_SCRIPT = {train_script!r}\n" if line.startswith("TRAIN_SCRIPT =") else line
            for line in cell["source"]
        ]
        write_json(kernel / "train.ipynb", notebook)
        write_json(kernel / "kernel-metadata.json", {
            "id": f"{args.owner}/nanoshield-node2-fold-{fold}",
            "title": f"NanoShield Node2 Fold {fold}",
            "code_file": "train.ipynb", "language": "python", "kernel_type": "notebook",
            "is_private": "true", "enable_gpu": "false", "enable_internet": "false",
            "dataset_sources": [args.dataset],
        })


if __name__ == "__main__":
    main()

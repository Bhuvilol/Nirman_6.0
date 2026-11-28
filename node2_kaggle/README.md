# Node 2 training from the Kaggle CLI

The package contains 313,169 telemetry samples from 96 wafers. Each fold
compares a 31-sensor baseline with a 53-feature Isolation Forest candidate.
The candidate adds trailing five-second statistics. OES and post-etch
measurements are available as context columns.

## Prepare the dataset on the coordinator machine

The large compressed dataset and daily OES inputs are distributed separately
from Git. Copy an existing `node2_enriched_dataset.csv.gz` into this folder,
or put the daily OES NetCDF files in `data/` and rebuild from the repository root.
The fold runner also accepts an uncompressed `node2_enriched_dataset.csv` from
the shared Kaggle dataset. `kaggle_setup.py` embeds the current `train.py` in
each fold notebook, so training does not depend on the dataset's bundled script version.

```sh
python -m pip install netCDF4 pandas scikit-learn
python ml/rebuild_anomaly_dataset.py
cp MODELOUTPUT/node2_enriched_dataset.csv.gz node2_kaggle/
```

The included fold manifest is for the supplied 96-wafer dataset. If the set of
wafers changes, regenerate the manifest before launching the notebooks.

## 1. Set up each laptop

Copy this folder to the laptops. In a macOS, Linux, WSL, or Git Bash terminal,
run these commands from `node2_kaggle` using Python 3.11 or newer.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade kaggle pandas scikit-learn joblib
kaggle --version
```

Create an API token in Kaggle account settings. Store it in
`~/.kaggle/access_token` or use the `KAGGLE_API_TOKEN` environment variable.
Each teammate uses their own credentials. Verify access with
`kaggle datasets list -m`.
[Official Kaggle CLI setup](https://github.com/Kaggle/kaggle-cli)

## 2. Upload once as a private dataset

The coordinator sets these values. Use the license identifier applicable to
the source data and confirm redistribution rights before uploading.

```sh
export KAGGLE_OWNER='your-kaggle-username'
export KAGGLE_DATASET="$KAGGLE_OWNER/nanoshield-node2-v1"
export DATASET_LICENSE='applicable-kaggle-license-id'

python kaggle_setup.py --owner "$KAGGLE_OWNER" --dataset "$KAGGLE_DATASET" --license "$DATASET_LICENSE"
kaggle datasets create -p staging/dataset --keep-tabular
kaggle datasets status "$KAGGLE_DATASET"
kaggle datasets files "$KAGGLE_DATASET"
```

Wait until the upload is ready. The CLI creates it private by default.
For separate accounts, grant teammates access in the dataset's Kaggle sharing
settings before they launch. Keep this dataset version fixed while the folds
are running. [Kaggle Dataset CLI](https://github.com/Kaggle/kaggle-cli/blob/main/docs/datasets.md)

## 3. Launch the five free CPU notebook runs

On each laptop, set the owner's username to the account authenticated on that
laptop, set the shared dataset handle, and choose a unique fold from 1 to 5.

```sh
export KAGGLE_OWNER='your-own-kaggle-username'
export KAGGLE_DATASET='coordinator-username/nanoshield-node2-v1'
export FOLD=1

python kaggle_setup.py --owner "$KAGGLE_OWNER" --dataset "$KAGGLE_DATASET" --folds "$FOLD"
kaggle kernels push -p "staging/fold-$FOLD"
export KAGGLE_KERNEL="$KAGGLE_OWNER/nanoshield-node2-fold-$FOLD"
kaggle kernels status "$KAGGLE_KERNEL"
```

The push queues a cloud run with GPU and notebook internet disabled. Kaggle
controls scheduling and quota, so all five can be submitted independently
even when some are queued. One coordinator account can also queue all five
with a shell loop if its quota allows.

```sh
python kaggle_setup.py --owner "$KAGGLE_OWNER" --dataset "$KAGGLE_DATASET" --folds 1 2 3 4 5
for fold in 1 2 3 4 5; do
  kaggle kernels push -p "staging/fold-$fold"
done
```

After a run completes, download its output. Run the status command again to
check a queued or running job.

```sh
kaggle kernels output "$KAGGLE_KERNEL" -p results
```

Each teammate sends the coordinator their `fold_N_scores.csv` file.
[Kaggle Kernel CLI](https://github.com/Kaggle/kaggle-cli/blob/main/docs/kernels.md)

## 4. Produce a decision report

Place the five fold files in `results/` and combine them.

```sh
python train.py combine --output results
```

Review a set of full wafer timelines with independent evidence. Create
`reviewed.json` as an array of objects with `wafer_id`, `split` (`validation`
or `test`) and `events` (a list of [start_sec, end_sec] pairs). Use an empty
array only for a fully reviewed wafer with no anomalies. Include confirmed
events in both splits. Keep the test labels out of threshold and model selection.

```sh
python evaluate.py --scores results/out_of_fold_scores.csv \
  --reviewed reviewed.json --max-false-alerts-per-wafer 1 \
  --output results/decision_report.json
```

The budget of 1 in the example is a team choice. The report selects operating
points on validation and shows missed events, false alerts per wafer, and
median detection delay for both models on the test subset of out-of-fold scores.
These are wafer-held-out scores. Use a separately collected lot for a final
deployment test. Without independently reviewed event windows, the combined
scores support visual comparison but leave accuracy unverified.

## 5. Create and use the dashboard model file

Refit the selected model. The example assumes the candidate wins.

```sh
python train.py refit --model candidate --output results
python score.py --model results/node2_candidate.joblib \
  --input telemetry.csv --output results/dashboard_scores.csv
```

The `.joblib` artifact contains the fitted scikit-learn estimator and ordered
features. Load it only from a trusted source, using the scikit-learn version
recorded in the artifact. The input is a CSV with `wafer_id`, `time_sec`, and
the raw sensor names from `features.json`. The scorer computes the rolling
features, so a live Python backend needs the trailing five seconds of history
for each wafer. The dashboard can plot the returned scores over time.
After calibrating the **refitted** model on a separate reference set, pass the
calibrated value using `--threshold` to also output `above_threshold` for display.
Apply the three-second sustained-event rule before creating graph events.

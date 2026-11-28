# NanoShield local replay demo

Start Neo4j with Bolt available and start Node 4 from the repository root.
Use a local Neo4j database for the demo.

```sh
python -m pip install -r node4_council/requirements.txt pandas scikit-learn joblib
python -m uvicorn app.main:app --app-dir node4_council --host 127.0.0.1 --port 8004
```

In a second terminal, set `NEO4J_PASSWORD`. Use the same Python environment
and the training dataset prepared in [the Node 2 runbook](../node2_kaggle/README.md).

```sh
python node2_kaggle/train.py refit --model baseline --output node2_kaggle/results/demo
python dashboard/run_demo.py \
  --model node2_kaggle/results/demo/node2_baseline.joblib \
  --output node2_kaggle/results/demo
```

Open `node2_kaggle/results/demo/dashboard.html` in a browser. The page uses
recorded telemetry and a provisional demo threshold. Select an alert time to
zoom into that event. The table displays the Node 4 advisory and peer evidence.
The route returns a manual-review disposition for unattributed events.

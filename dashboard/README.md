# NanoShield local replay demo

Use the training dataset prepared in [the Node 2 runbook](../node2_kaggle/README.md).
Start a demo Neo4j instance with Bolt available and set `NEO4J_PASSWORD`.
The default Bolt URL is `bolt://127.0.0.1:7687`. Override it with
`NODE3_NEO4J_URI` when needed.

From the repository root, install the dependencies and run the demo.

```sh
python -m pip install -r node4_council/requirements.txt pandas scikit-learn joblib
python dashboard/run_demo.py --output node2_kaggle/results/automatic
```

The command fits the baseline if a saved model is absent, imports the wafer
evidence graph, and starts and stops a local Node 4 advisory service. Provide
`--council-url http://127.0.0.1:8004` to target an already running Node 4
instead. Use `--model` to select a trusted baseline Joblib artifact.

Open `node2_kaggle/results/automatic/dashboard.html`. Select an alert time to
zoom into it. Expand **Graph evidence** to see the event trace and counts of
the records retrieved from Neo4j.

## Handoff to Node 4

`node4_requests.jsonl` contains the exact request bodies sent to the Node 4
advisory endpoint. `node4.jsonl` pairs each response with its graph context.
With the advisory route deployed on the target Node 4, replay the saved
requests from the repository root.

```sh
while IFS= read -r request; do
  curl --fail-with-body --silent --show-error \
    -H 'Content-Type: application/json' --data-binary "$request" \
    http://127.0.0.1:8004/api/v1/review-anomaly || break
  printf '\n'
done < node2_kaggle/results/automatic/node4_requests.jsonl
```

This is recorded telemetry with a provisional threshold. Both demo alerts
route to manual review. An equipment-specific council run requires verified
equipment attribution and the applicable OEM limits.

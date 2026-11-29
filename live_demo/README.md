# NanoShield live replay service

This service replays an allowlisted recorded wafer at one wall-clock second per
update, scores every source sample using the Node 2 Joblib bundle, and streams
one shared run to the browser. Slow per-alert investigations are scheduled off
the replay task.

## Configure and run

The repository does not include the Node 2 refit bundle or its enriched replay
dataset. The checked-in `data/inference_output.csv` is a different 1 Hz output
with 660 Wafer 08 rows; it is not a substitute for the planned 5 Hz feed or its
calibrated Node 2 threshold. Prepare the matching inputs using
`node2_kaggle/README.md`, then point the service at them:

```powershell
$env:LIVE_MODEL_PATH = 'node2_kaggle/results/node2_baseline.joblib'
$env:LIVE_TELEMETRY_PATH = 'node2_kaggle/node2_enriched_dataset.csv.gz'
.venv\Scripts\python -m pip install -r live_demo/requirements.txt
.venv\Scripts\python -m uvicorn live_demo.app:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000`. Set `LIVE_WAFER_ID` to select another wafer from
the same configured dataset. `LIVE_TICK_SECONDS` changes replay speed for local
debugging; keep it at `1` for the demo. Health reports each dependency
separately. `NEO4J_PASSWORD` and `NODE4_BASE_URL` configure investigation
dependencies.

## API

- `GET /health`, `GET /api/v1/scenarios`
- `POST /api/v1/runs`, `POST /api/v1/runs/{run_id}/stop`
- `GET /api/v1/runs/current`, `GET /api/v1/runs/{run_id}`
- `WS /ws/v1/runs/{run_id}`
- `GET /api/v1/runs/{run_id}/alerts/{event_id}/graph`

WebSocket events include `run_id`, monotonic `sequence`, `type`, and `payload`.
Each connection receives a snapshot first; dashboards should reconnect by
fetching the run snapshot and resume after its sequence. This first service
keeps state in one process, so deploy one backend worker for shared screens.

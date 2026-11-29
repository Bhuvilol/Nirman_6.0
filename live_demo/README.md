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

Use `http://localhost:8000/docs` to inspect the API. Set `LIVE_WAFER_ID` to select another wafer from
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

## Council and operator simulation

Run Node 4 with `ALLOW_DEMO_EVIDENCE=true` and `LLM_PROVIDER=mock` for a local
demo. Point `NODE4_BASE_URL` at that service and set a private
`LIVE_OPERATOR_TOKEN` on the live backend. Send the token as an `Authorization: Bearer <token>` header to start, stop,
approve, or reject.

- **Wafer 08** streams recorded 5 Hz data and scores it with the Joblib model.
  Its two events go to manual review.
- **Chamber drift** uses a separate, labeled simulator with ten generated
  readings per second. It sends the attributed fixture to Node 4. Approving
  an eligible simulated recommendation changes the pressure trend in the
  simulator. Rejecting records the decision and leaves the trend rising.
  The response is a fixed simulated recovery curve.

The simulator is local to this process. A restart clears the active run and
operator decisions. For remote use, serve the app over HTTPS, keep Node 4
private, and provision the model and allowed telemetry outside Git.

## Separate screens on the same network

Bind the live service to `0.0.0.0` and open these paths using the host
laptop's LAN address on each device.

- `/operator` for Start, Stop, alert selection, and simulated decisions
- `/display/telemetry` for the live pressure and score charts
- `/display/graph` for the selected alert's Neo4j evidence links
- `/display/council` for the selected alert's advisory or agent findings

The operator selects an alert via the authenticated focus endpoint. Each
display learns the selection through the shared WebSocket or its next
snapshot after reconnecting.

Build the React frontend before opening the displays served by FastAPI.

```sh
cd react
npm ci
npm run build
cd ..
```

For frontend development, `npm run dev` inside `react/` proxies API and
WebSocket traffic to the backend at `127.0.0.1:18051`.

The Evidence display renders the selected alert as a 3D graph. Drag a node to
move it, drag the background to orbit, or scroll to zoom. Select a node to
inspect its readings or summary. The link list and inspector remain available
on devices without WebGL.

### Guided test scenarios

Set `LIVE_LOCAL_OPERATOR=true` for token-free controls on the host laptop
using `127.0.0.1`. Viewers connecting over the LAN still need an operator
token to mutate a run.

The operator can select recorded Wafer 08 or six scripted simulations:
nominal, transient spike, sustained drift, fast drift, insufficient time to
mitigate, and inconsistent sensor readings. Simulated pressure uses a
41.5 mTorr demo threshold with a three-second minimum. The degraded-sensor
scenario explicitly injects an inconsistent-data fixture to test the
council's investigation path.

Node 4 journals actual start and finish events for attributed council work.
The live service polls the private progress route and broadcasts those events
to the Council screen. The UI shows which stages used deterministic or LLM
processing. Recorded evidence also exposes observed signal changes, matched
peer ranges, and the peer-to-range links in the interactive graph.

**Recurring faults** is the presentation scenario. It raises a simulated
alert every 30 seconds, starting at 30 seconds. The graph begins with 11
reference nodes. One event node and its wafer link appear immediately,
followed by two, one, and two simulated evidence links over the next three
seconds. The Council starts once the final links appear.
The Council view automatically restarts the recorded execution sequence for
each new fault, advancing one journal entry every 1.1 seconds. The measured Node 4
durations remain visible. Use **Follow latest** to skip the presentation pace.
Use **Sustained drift** for the separate operator approval and recovery demo.

## Vercel frontend

Use `react/` as the Vercel project root and select Vite. Set
`VITE_BACKEND_ORIGIN` to the public HTTPS origin of the live FastAPI service
before building. The dashboard uses that origin for both HTTP and WebSocket
connections. Leave the variable unset for the existing local, same-origin setup.

On the backend, set `LIVE_FRONTEND_ORIGINS` to the Vercel frontend origin
(comma-separated for multiple deployments), configure `LIVE_OPERATOR_TOKEN`,
and leave `LIVE_LOCAL_OPERATOR` disabled on the public service. Run one live
worker and route WebSocket upgrades to it. Keep Node 4 and Neo4j private.

"""One-second telemetry replay, online scoring, and shared live run state."""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import joblib
import pandas as pd
import sklearn
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel

from node2_kaggle.score import score

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TELEMETRY = ROOT / "node2_kaggle/node2_enriched_dataset.csv.gz"
DEFAULT_MODEL = ROOT / "node2_kaggle/results/node2_baseline.joblib"
THRESHOLD = float(os.getenv("LIVE_DEMO_THRESHOLD", "0.6303748673648933"))
SUSTAIN_SEC = 3.0
MAX_EVENTS = 500


class StartRequest(BaseModel):
    scenario_id: str = "wafer-08-baseline"


class LiveState:
    def __init__(self) -> None:
        self.model_path = Path(os.getenv("LIVE_MODEL_PATH", str(DEFAULT_MODEL)))
        self.telemetry_path = Path(os.getenv("LIVE_TELEMETRY_PATH", str(DEFAULT_TELEMETRY)))
        self.bundle: dict[str, Any] | None = None
        self.telemetry: pd.DataFrame | None = None
        self.clients: set[WebSocket] = set()
        self.run: dict[str, Any] | None = None
        self.lock = asyncio.Lock()
        self.worker: asyncio.Task | None = None
        self.investigations: dict[str, dict[str, Any]] = {}
        self.alert_closed: dict[str, asyncio.Event] = {}
        self.alert_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    def readiness(self) -> dict[str, Any]:
        if self.bundle is None and self.model_path.is_file():
            try:
                bundle = joblib.load(self.model_path)
                if bundle.get("sklearn_version") != sklearn.__version__:
                    raise RuntimeError(f"model needs scikit-learn=={bundle.get('sklearn_version')}")
                if not {"model", "features"} <= bundle.keys():
                    raise RuntimeError("Joblib artifact must contain model and ordered features")
                self.bundle = bundle
            except Exception as exc:
                self.model_error = str(exc)
        if self.telemetry is None and self.telemetry_path.is_file():
            try:
                self.telemetry = pd.read_csv(self.telemetry_path)
                if "time_sec" not in self.telemetry and "timestamp" in self.telemetry:
                    self.telemetry["time_sec"] = pd.to_timedelta(self.telemetry.timestamp).dt.total_seconds()
                if not {"wafer_id", "time_sec"} <= set(self.telemetry.columns):
                    raise RuntimeError("telemetry needs wafer_id and time_sec columns")
            except Exception as exc:
                self.telemetry_error = str(exc)
        return {
            "model": {"ready": self.bundle is not None, "path": str(self.model_path),
                      "error": getattr(self, "model_error", None)},
            "telemetry": {"ready": self.telemetry is not None, "path": str(self.telemetry_path),
                          "error": getattr(self, "telemetry_error", None)},
            "neo4j": {"ready": bool(os.getenv("NEO4J_PASSWORD")), "configured": bool(os.getenv("NEO4J_PASSWORD"))},
            "node4": {"ready": bool(os.getenv("NODE4_BASE_URL")),
                      "url": os.getenv("NODE4_BASE_URL", "http://127.0.0.1:8004")},
        }

    async def emit(self, kind: str, payload: dict[str, Any]) -> None:
        if self.run is None:
            return
        self.run["sequence"] += 1
        event = {"run_id": self.run["run_id"], "sequence": self.run["sequence"],
                 "type": kind, "payload": payload}
        self.run["events"].append(event)
        stale = []
        for socket in tuple(self.clients):
            try:
                await socket.send_json(event)
            except (RuntimeError, WebSocketDisconnect):
                stale.append(socket)
        for socket in stale:
            self.clients.discard(socket)

    def snapshot(self) -> dict[str, Any] | None:
        if self.run is None:
            return None
        return {key: value for key, value in self.run.items() if key != "events"} | {
            "events": list(self.run["events"]), "investigations": self.investigations.copy()}


state = LiveState()


async def investigate(alert: dict[str, Any]) -> None:
    """Do slow graph/council work away from the playback clock."""
    event_id = alert["event_id"]
    closed = state.alert_closed.get(event_id)
    if closed is not None:
        await closed.wait()
    if state.run is not None:
        latest = next((item for item in state.run.get("alerts", [])
                       if item["event_id"] == event_id), None)
        if latest is not None:
            alert.update(latest)
    detail = {"status": "queued", "event_id": event_id}
    state.investigations[event_id] = detail
    try:
        graph_context, signals = await asyncio.to_thread(write_and_retrieve_graph, alert)
        await state.emit("graph.event_written", {"event_id": event_id})
        detail.update(status="context_ready", graph_context=graph_context)
        await state.emit("graph.evidence_linked", {"event_id": event_id})
        await state.emit("graph.context_ready", {"event_id": event_id, "context": graph_context})
        council_url = os.getenv("NODE4_BASE_URL", "http://127.0.0.1:8004").rstrip("/")
        detail["status"] = "council_running"
        await state.emit("council.queued", {"event_id": event_id})
        await state.emit("council.advisory_ready", {"event_id": event_id, "status": "running"})
        # Node 4 receives an attributed event only when a validated contract and
        # equipment mapping are present; recorded wafer alerts stay manual review.
        import httpx
        payload = {"event_id": event_id, "wafer_id": alert["wafer_id"],
                   "status": "manual_review", "evidence_ref": event_id + "-telemetry",
                   "signals": signals, "graph_trace": graph_context["graph_trace"],
                   "peer_reference": None}
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(council_url + "/api/v1/review-anomaly", json=payload)
            response.raise_for_status()
            advisory = response.json()
        detail.update(status="complete", council=advisory)
        await state.emit("council.recommendation_ready", {"event_id": event_id, "advisory": advisory})
    except Exception as exc:
        detail.update(status="failed", error=str(exc))
        await state.emit("stage.failed", {"event_id": event_id, "stage": detail["status"], "error": str(exc)})


def write_and_retrieve_graph(alert: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Persist the live alert and bounded telemetry evidence, then read wafer context."""
    password = os.getenv("NEO4J_PASSWORD")
    if not password:
        raise RuntimeError("NEO4J_PASSWORD is not configured")
    from neo4j import GraphDatabase

    source = state.telemetry
    wafer_rows = source[source.wafer_id.eq(alert["wafer_id"])]
    start, end = float(alert["start_sec"]), float(alert.get("end_sec", alert["alert_started_sec"]))
    before = wafer_rows[wafer_rows.time_sec.between(start - 12, start, inclusive="left")]
    during = wafer_rows[wafer_rows.time_sec.between(start, end)]
    sensors = [name for name in ("Pressure", "ForeLinePressure", "SourceRFLoadPower",
                                  "SourceRFReflectedPower", "Gas1Flow", "Gas4Flow", "Gas5Flow")
               if name in wafer_rows.columns]
    if before.empty or during.empty or not sensors:
        raise RuntimeError("Could not build alert event-window telemetry evidence")
    signals = {name: {"before_mean": float(before[name].mean()),
                      "event_mean": float(during[name].mean())} for name in sensors}
    evidence_ref = alert["event_id"] + "-telemetry"
    props = {"start_sec": start, "end_sec": end,
             "alert_started_sec": float(alert["alert_started_sec"]),
             "peak_anomaly_score": float(alert["peak_anomaly_score"]),
             "comparison": "preceding 12 seconds; recipe phase unverified",
             "signals": json.dumps(signals, allow_nan=False)}
    uri = os.getenv("NODE3_NEO4J_URI", "bolt://127.0.0.1:7687")
    database = os.getenv("NEO4J_DATABASE", "neo4j")
    with GraphDatabase.driver(uri, auth=(os.getenv("NEO4J_USER", "neo4j"), password),
                              connection_timeout=2, connection_acquisition_timeout=3) as driver:
        driver.verify_connectivity()
        driver.execute_query(
            "MERGE (w:Wafer {id:$wafer}) MERGE (e:AnomalyEvent {id:$event}) "
            "SET e += $props MERGE (w)-[:HAS_ANOMALY_EVENT]->(e) "
            "MERGE (t:TelemetryEvidence {id:$evidence}) SET t += $props "
            "MERGE (e)-[:HAS_TELEMETRY_EVIDENCE]->(t)",
            wafer=alert["wafer_id"], event=alert["event_id"], evidence=evidence_ref,
            props=props, database_=database)
        records, _, _ = driver.execute_query(
            "MATCH (w:Wafer {id:$wafer})-[:HAS_ANOMALY_EVENT]->(e:AnomalyEvent {id:$event}) "
            "-[:HAS_TELEMETRY_EVIDENCE]->(t:TelemetryEvidence {id:$evidence}) "
            "OPTIONAL MATCH (w)-[:HAS_PROCESS_RUN]->(p:ProcessRun) "
            "OPTIONAL MATCH (w)-[:HAS_OES_SUMMARY]->(o:OesSummary) "
            "OPTIONAL MATCH (w)-[:HAS_ETCH_MEASUREMENTS]->(m:EtchMeasurementSummary) "
            "RETURN [w.id,e.id,t.id] AS trace, collect(DISTINCT p {.*}) AS process_runs, "
            "collect(DISTINCT o {.*}) AS oes_summaries, "
            "collect(DISTINCT m {.*}) AS etch_summaries",
            wafer=alert["wafer_id"], event=alert["event_id"], evidence=evidence_ref,
            database_=database)
        if not records:
            raise RuntimeError("Neo4j wrote evidence but returned no graph context")
        record = records[0]
        context = {"graph_trace": record["trace"], "process_runs": record["process_runs"],
                   "oes_summaries": record["oes_summaries"], "etch_summaries": record["etch_summaries"]}
    return context, signals


async def replay(run_id: str, scenario_id: str) -> None:
    data = state.telemetry
    bundle = state.bundle
    if data is None or bundle is None:
        return
    # Only server-allowlisted scenario IDs select data. This initial scenario maps
    # to the Wafer 08 reference used by the existing offline replay.
    wafer_id = os.getenv("LIVE_WAFER_ID", "Day_2024_07_02_Wafer_08")
    rows = data[data.wafer_id.eq(wafer_id)].sort_values("time_sec").reset_index(drop=True)
    if rows.empty:
        await state.emit("stage.failed", {"stage": "replay", "error": f"No telemetry for {wafer_id}"})
        state.run["status"] = "failed"
        return
    state.run.update(status="running", wafer_id=wafer_id, scenario_id=scenario_id,
                     total_samples=len(rows), playback_sec=0.0, recent_scores=[])
    active_start: float | None = None
    alert: dict[str, Any] | None = None
    cursor = 0
    while cursor < len(rows) and state.run and state.run["run_id"] == run_id and not state.run["stop_requested"]:
        batch_start = float(rows.iloc[cursor].time_sec)
        end = cursor + 1
        while end < len(rows) and float(rows.iloc[end].time_sec) < batch_start + 1.0:
            end += 1
        batch = rows.iloc[cursor:end].copy()
        # Keep a five-second rolling lookback for candidate artifacts; score() can
        # then calculate rolling features without losing the previous batch.
        history_start = max(0, cursor - 25)
        scored = score(rows.iloc[history_start:end], bundle, THRESHOLD).iloc[cursor-history_start:].copy()
        points = [{"time_sec": float(row.time_sec), "anomaly_score": float(row.anomaly_score),
                   "above_threshold": bool(row.above_threshold)} for row in scored.itertuples()]
        await state.emit("telemetry.batch", {"rows": json.loads(batch.to_json(orient="records"))})
        await state.emit("scores.batch", {"points": points})
        state.run["recent_scores"].extend(points)
        state.run["recent_scores"] = state.run["recent_scores"][-300:]
        state.run["samples_played"] = end
        for point in points:
            t, value = point["time_sec"], point["anomaly_score"]
            if value >= THRESHOLD:
                gap = t - state.run.get("last_above", t)
                if active_start is not None and gap > 0.5 and alert is not None:
                    await state.emit("alert.closed", alert.copy())
                    state.alert_closed.get(alert["event_id"], asyncio.Event()).set()
                if active_start is None or gap > 0.5:
                    active_start = t
                    alert = None
                state.run["last_above"] = t
                if alert is None and t - active_start >= SUSTAIN_SEC - 1e-8:
                    event_id = f"{run_id}:{len(state.run['alerts'])+1}"
                    alert = {"event_id": event_id, "wafer_id": wafer_id, "start_sec": active_start,
                             "alert_started_sec": t, "peak_anomaly_score": value, "status": "detected"}
                    state.alert_closed[event_id] = asyncio.Event()
                    state.run["alerts"].append(alert)
                    await state.emit("alert.detected", alert.copy())
                    asyncio.create_task(investigate(alert.copy()))
                if alert is not None:
                    alert["peak_anomaly_score"] = max(alert["peak_anomaly_score"], value)
                    alert["end_sec"] = t
            else:
                if alert is not None:
                    await state.emit("alert.closed", alert.copy())
                    state.alert_closed.get(alert["event_id"], asyncio.Event()).set()
                active_start, alert = None, None
                state.run.pop("last_above", None)
        state.run["playback_sec"] = float(batch.iloc[-1].time_sec)
        cursor = end
        await asyncio.sleep(float(os.getenv("LIVE_TICK_SECONDS", "1")))
    if alert is not None:
        await state.emit("alert.closed", alert.copy())
        state.alert_closed.get(alert["event_id"], asyncio.Event()).set()
    if state.run and state.run["run_id"] == run_id:
        state.run["status"] = "stopped" if state.run["stop_requested"] else "finished"
        await state.emit("run.finished", {"status": state.run["status"], "samples": cursor})


@asynccontextmanager
async def lifespan(_: FastAPI):
    state.readiness()
    yield


app = FastAPI(title="NanoShield Live Replay", version="1.0.0", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"service": "nanoshield-live", "components": state.readiness(),
            "status": "ready" if state.bundle and state.telemetry is not None else "setup_required"}


@app.get("/api/v1/scenarios")
async def scenarios() -> list[dict[str, str]]:
    return [{"id": "wafer-08-baseline", "label": "Wafer 08 baseline — Recorded plant telemetry · Live replay"}]


@app.post("/api/v1/runs", status_code=201)
async def start_run(request: StartRequest) -> dict[str, str]:
    if request.scenario_id != "wafer-08-baseline":
        raise HTTPException(404, "Unknown scenario")
    ready = state.readiness()
    if not state.bundle or state.telemetry is None:
        raise HTTPException(503, {"message": "Model and telemetry must be configured", "components": ready})
    async with state.lock:
        if state.run and state.run["status"] in {"starting", "running"}:
            return {"run_id": state.run["run_id"], "status": state.run["status"]}
        run_id = str(uuid.uuid4())
        state.investigations = {}
        state.alert_closed = {}
        state.run = {"run_id": run_id, "scenario_id": request.scenario_id, "status": "starting",
                     "sequence": 0, "playback_sec": 0, "alerts": [], "events": deque(maxlen=MAX_EVENTS),
                     "stop_requested": False}
        state.worker = asyncio.create_task(replay(run_id, request.scenario_id))
        return {"run_id": run_id, "status": "starting"}


@app.post("/api/v1/runs/{run_id}/stop")
async def stop_run(run_id: str) -> dict[str, str]:
    if not state.run or state.run["run_id"] != run_id:
        raise HTTPException(404, "Run not found")
    state.run["stop_requested"] = True
    return {"run_id": run_id, "status": "stopping"}


@app.get("/api/v1/runs/current")
async def current_run() -> dict[str, Any] | None:
    return state.snapshot()


@app.get("/api/v1/runs/{run_id}")
async def get_run(run_id: str) -> dict[str, Any]:
    if not state.run or state.run["run_id"] != run_id:
        raise HTTPException(404, "Run not found")
    return state.snapshot() or {}


@app.get("/api/v1/runs/{run_id}/alerts/{event_id}/graph")
async def alert_graph(run_id: str, event_id: str) -> dict[str, Any]:
    if not state.run or state.run["run_id"] != run_id:
        raise HTTPException(404, "Run not found")
    investigation = state.investigations.get(event_id)
    if investigation is None:
        raise HTTPException(404, "Alert not found")
    return investigation


@app.websocket("/ws/v1/runs/{run_id}")
async def run_socket(socket: WebSocket, run_id: str) -> None:
    if not state.run or state.run["run_id"] != run_id:
        await socket.close(code=4404)
        return
    await socket.accept()
    state.clients.add(socket)
    try:
        await socket.send_json({"type": "snapshot", "payload": state.snapshot()})
        while True:
            await socket.receive_text()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        state.clients.discard(socket)


@app.get("/")
async def dashboard() -> FileResponse:
    return FileResponse(ROOT / "dashboard/live.html")

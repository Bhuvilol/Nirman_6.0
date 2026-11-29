"""One-second telemetry replay, online scoring, and shared live run state."""
from __future__ import annotations

import asyncio
import json
import secrets
from datetime import datetime, timezone
import os
import uuid
from collections import deque
from contextlib import asynccontextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any, Literal

import httpx
import joblib
import pandas as pd
import sklearn
from neo4j import GraphDatabase, Query
from neo4j.exceptions import DriverError, Neo4jError
from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from node2_kaggle.score import score
from node3_graph.peer_reference import compare

from .simulator import Chamber, SIMULATION, SIMULATIONS
from .showcase import EVIDENCE_STAGES, SHOWCASE, add_alert, link_evidence, starting_graph

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TELEMETRY = ROOT / "node2_kaggle/node2_enriched_dataset.csv.gz"
DEFAULT_MODEL = ROOT / "node2_kaggle/results/node2_baseline.joblib"
THRESHOLD = float(os.getenv("LIVE_DEMO_THRESHOLD", "0.6303748673648933"))
SUSTAIN_SEC = 3.0
MAX_EVENTS = 500
SCENARIOS = {
    **{key: title for key, (title, _) in SIMULATIONS.items()},
    "wafer-08-baseline": "Wafer 08 · Recorded telemetry",
}
FIXTURE = ROOT / "node4_council/contracts/examples/attributed_request.demo.json"


class StartRequest(BaseModel):
    scenario_id: str = SHOWCASE


class OperatorDecision(BaseModel):
    decision: Literal["APPROVED", "REJECTED"]


def local_operator(request: Request) -> bool:
    return bool(os.getenv("LIVE_LOCAL_OPERATOR") == "true" and request.client
                and request.client.host in {"127.0.0.1", "::1"})


def require_operator(request: Request, authorization: str | None = Header(default=None)) -> None:
    if local_operator(request):
        return
    token = os.getenv("LIVE_OPERATOR_TOKEN")
    if not token:
        raise HTTPException(503, "Operator access is not configured")
    supplied = (authorization or "").encode()
    if not secrets.compare_digest(supplied, f"Bearer {token}".encode()):
        raise HTTPException(401, "Operator credentials required",
                            headers={"WWW-Authenticate": "Bearer"})


class LiveState:
    def __init__(self) -> None:
        self.model_path = Path(os.getenv("LIVE_MODEL_PATH", str(DEFAULT_MODEL)))
        self.telemetry_path = Path(os.getenv("LIVE_TELEMETRY_PATH", str(DEFAULT_TELEMETRY)))
        self.bundle: dict[str, Any] | None = None
        self.telemetry: pd.DataFrame | None = None
        self.clients: dict[WebSocket, asyncio.Queue] = {}
        self.run: dict[str, Any] | None = None
        self.lock = asyncio.Lock()
        self.worker: asyncio.Task | None = None
        self.investigations: dict[str, dict[str, Any]] = {}
        self.alert_closed: dict[str, asyncio.Event] = {}
        self.pending: set[asyncio.Task] = set()
        self.chamber: Chamber | None = None
        self.decisions: dict[str, dict[str, Any]] = {}

    def investigate(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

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
        event["timestamp"] = datetime.now(timezone.utc).isoformat()
        for queue in tuple(self.clients.values()):
            if queue.full():
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait({"type": "snapshot", "payload": self.snapshot()})
            else:
                queue.put_nowait(event)

    def snapshot(self) -> dict[str, Any] | None:
        if self.run is None:
            return None
        return deepcopy({key: value for key, value in self.run.items() if key != "events"} | {
            "events": list(self.run["events"]), "investigations": self.investigations,
            "decisions": self.decisions, "threshold": THRESHOLD,
        })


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
        graph_context, signals, peer = await asyncio.to_thread(write_and_retrieve_graph, alert)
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
        payload = {"event_id": event_id, "wafer_id": alert["wafer_id"],
                   "status": "manual_review", "evidence_ref": event_id + "-telemetry",
                   "signals": signals, "graph_trace": graph_context["graph_trace"],
                   "peer_reference": peer}
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(council_url + "/api/v1/review-anomaly", json=payload)
            response.raise_for_status()
            advisory = response.json()
        detail.update(status="complete", council=advisory)
        await state.emit("council.recommendation_ready", {"event_id": event_id, "advisory": advisory})
    except Exception as exc:
        stage = detail["status"]
        detail.update(status="failed", error=str(exc))
        await state.emit("stage.failed", {"event_id": event_id, "stage": stage, "error": str(exc)})


def write_and_retrieve_graph(alert: dict[str, Any]) -> tuple[dict, dict, dict | None]:
    """Persist the live alert and bounded telemetry evidence, then read wafer context."""
    password = os.getenv("NEO4J_PASSWORD")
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
    peer = compare(alert, source)
    evidence_ref = alert["event_id"] + "-telemetry"
    props = {"start_sec": start, "end_sec": end,
             "alert_started_sec": float(alert["alert_started_sec"]),
             "peak_anomaly_score": float(alert["peak_anomaly_score"]),
             "comparison": "preceding 12 seconds; recipe phase unverified",
             "signals": json.dumps(signals, allow_nan=False)}
    if not password:
        # No graph database configured (e.g. hosted demo): same evidence, built in memory.
        peers = [{"id": wafer, "readings": values}
                 for wafer, values in (peer or {}).get("peer_samples", {}).items()]
        context = {"graph_trace": [alert["wafer_id"], alert["event_id"], evidence_ref],
                   "process_runs": [], "oes_summaries": [], "etch_summaries": [],
                   "evidence_source": "in_memory_no_neo4j",
                   "telemetry_evidence": {**props, "signals": signals},
                   "peers": sorted(peers, key=lambda row: row["id"]),
                   "peer_at_alert": (peer or {}).get("at_alert", {})}
        return context, signals, peer
    uri =os.getenv("NODE3_NEO4J_URI", "bolt://127.0.0.1:7687")
    database = os.getenv("NEO4J_DATABASE", "neo4j")
    with GraphDatabase.driver(uri, auth=(os.getenv("NEO4J_USER", "neo4j"), password),
                              connection_timeout=2, connection_acquisition_timeout=3) as driver:
        driver.verify_connectivity()
        driver.execute_query(
            "MERGE (w:Wafer {id:$wafer}) MERGE (e:AnomalyEvent {id:$event}) "
            "SET e += $props MERGE (w)-[:HAS_ANOMALY_EVENT]->(e) "
            "MERGE (t:TelemetryEvidence {id:$evidence}) SET t += $props "
            "MERGE (e)-[:HAS_TELEMETRY_EVIDENCE]->(t) "
            "FOREACH (peer IN $peers | MERGE (w:Wafer {id:peer.wafer_id}) "
            "MERGE (t)-[r:COMPARED_WITH]->(w) SET r += peer.signals)",
            wafer=alert["wafer_id"], event=alert["event_id"], evidence=evidence_ref,
            props=props, database_=database,
            peers=[{"wafer_id": wafer, "signals": values}
                   for wafer, values in (peer or {}).get("peer_samples", {}).items()])
        with driver.session(database=database) as session:
            records = list(session.run(Query(
            "MATCH (w:Wafer {id:$wafer})-[:HAS_ANOMALY_EVENT]->(e:AnomalyEvent {id:$event}) "
            "-[:HAS_TELEMETRY_EVIDENCE]->(t:TelemetryEvidence {id:$evidence}) "
            "OPTIONAL MATCH (w)-[:HAS_PROCESS_RUN]->(p:ProcessRun) "
            "OPTIONAL MATCH (w)-[:HAS_OES_SUMMARY]->(o:OesSummary) "
            "OPTIONAL MATCH (w)-[:HAS_ETCH_MEASUREMENTS]->(m:EtchMeasurementSummary) "
            "RETURN [w.id,e.id,t.id] AS trace, properties(t) AS evidence, "
            "[(t)-[rel:COMPARED_WITH]->(peer:Wafer) | "
            "{id:peer.id, readings:properties(rel)}] AS peers, "
            "collect(DISTINCT p {.*}) AS process_runs, "
            "collect(DISTINCT o {.*}) AS oes_summaries, "
            "collect(DISTINCT m {.*}) AS etch_summaries", timeout=1.5),
            wafer=alert["wafer_id"], event=alert["event_id"], evidence=evidence_ref))
        if not records:
            raise RuntimeError("Neo4j wrote evidence but returned no graph context")
        record = records[0]
        context = {"graph_trace": record["trace"], "process_runs": record["process_runs"],
                   "oes_summaries": record["oes_summaries"], "etch_summaries": record["etch_summaries"]}
    context["telemetry_evidence"] = {**record["evidence"], "signals": signals}
    context["peers"] = sorted(record["peers"], key=lambda row: row["id"])
    context["peer_at_alert"] = (peer or {}).get("at_alert", {})
    return context, signals, peer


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
    times = rows["time_sec"].to_numpy()
    while cursor < len(rows) and state.run and state.run["run_id"] == run_id and not state.run["stop_requested"]:
        batch_start = float(rows.iloc[cursor].time_sec)
        end = cursor + 1
        while end < len(rows) and float(rows.iloc[end].time_sec) < batch_start + 1.0:
            end += 1
        batch = rows.iloc[cursor:end].copy()
        # Keep a five-second rolling lookback for candidate artifacts; score() can
        # then calculate rolling features without losing the previous batch.
        history_start = int(times.searchsorted(batch_start - 5.0, side="right"))
        scored = score(rows.iloc[history_start:end], bundle, THRESHOLD).iloc[cursor-history_start:].copy()
        points = [{"time_sec": float(row.time_sec), "anomaly_score": float(row.anomaly_score),
                   "above_threshold": bool(row.above_threshold)} for row in scored.itertuples()]
        visible = ["wafer_id", "time_sec", "Pressure", "ForeLinePressure",
                   "SourceRFLoadPower", "SourceRFReflectedPower"]
        telemetry_batch = json.loads(batch.reindex(columns=visible).to_json(orient="records"))
        recent = state.run.setdefault("recent_telemetry", [])
        recent.extend(telemetry_batch)
        del recent[:-300]
        await state.emit("telemetry.batch", {"rows": telemetry_batch})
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
                    state.investigate(investigate(alert.copy()))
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


async def simulated_council(alert: dict[str, Any], scenario: str) -> None:
    event_id = alert["event_id"]
    payload = json.loads(FIXTURE.read_text())
    fixture = SIMULATIONS[scenario][1]
    if fixture:
        data = json.loads((ROOT / f"node4_council/scenarios/{fixture}.json").read_text())
        payload["drift_alert"] = data["alert"]
        payload["graph_rag_context"] = data["rag_context"]
    payload["event_id"] = event_id
    payload["evidence_ref"] = event_id + "-fixture"
    payload["drift_alert"]["alert_id"] = event_id
    payload["drift_alert"]["window_summary"]["latest_backing_pressure_mtorr"] = alert["pressure"]
    if scenario != "bad-sensor":
        payload["drift_alert"]["window_summary"]["sustained_drift_seconds"] = alert["alert_started_sec"] - alert["start_sec"]
    trace = payload["graph_rag_context"]["graph_trace"]
    detail = {"status": "council_running", "event_id": event_id, "simulated": True,
              "graph_context": {"graph_trace": trace, "evidence_source": "demo_fixture",
                                "fixture": payload["graph_rag_context"]}, "agent_activity": []}
    state.investigations[event_id] = detail
    await state.emit("graph.context_ready", {"event_id": event_id, "context": detail["graph_context"]})
    await state.emit("council.queued", {"event_id": event_id})
    try:
        base = os.getenv("NODE4_BASE_URL", "http://127.0.0.1:8004").rstrip("/")
        async with httpx.AsyncClient(timeout=45) as client:
            async def forward_progress():
                try:
                    response = await client.get(base + f"/api/v1/attributed-alert/{event_id}/progress",
                                                timeout=1)
                    response.raise_for_status()
                    steps = response.json()["events"]
                except (httpx.HTTPError, ValueError, KeyError):
                    return
                for step in steps[len(detail["agent_activity"]):]:
                    detail["agent_activity"].append(step)
                    await state.emit("council.agent_progress", {"event_id": event_id, "step": step})

            sending = asyncio.create_task(client.post(base + "/api/v1/attributed-alert", json=payload))
            try:
                while not sending.done():
                    await forward_progress()
                    await asyncio.wait([sending], timeout=0.2)
                response = await sending
                response.raise_for_status()
                result = response.json()
                await forward_progress()
            finally:
                if not sending.done():
                    sending.cancel()
                    await asyncio.gather(sending, return_exceptions=True)
        if result["event_id"] != event_id or result["evidence_ref"] != payload["evidence_ref"]:
            raise ValueError("Node 4 returned different event or evidence IDs")
        detail.update(status="complete", council=result)
        await state.emit("council.recommendation_ready", {"event_id": event_id, "advisory": result})
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        detail.update(status="failed", error=str(exc))
        await state.emit("stage.failed", {"event_id": event_id, "stage": "council", "error": str(exc)})


async def evaluate_showcase(run: dict[str, Any], alert: dict[str, Any]) -> None:
    graph = run["showcase_graph"]
    for description, relationships in EVIDENCE_STAGES:
        await asyncio.sleep(1)
        link_evidence(graph, run["run_id"], alert["event_id"], description, relationships)
        await state.emit("showcase.graph_changed", {"graph": deepcopy(graph)})
    await simulated_council(alert, SHOWCASE)


async def simulate(run_id: str) -> None:
    run = state.run
    chamber = state.chamber
    run.update(status="running", wafer_id="SIMULATED_CHAMBER", samples_played=0, recent_scores=[])
    above_since = None
    latched = False
    recurring = chamber.scenario == SHOWCASE
    while not run["stop_requested"]:
        batch = []
        for _ in range(10):
            run["samples_played"] += 1
            time_sec = run["samples_played"] / 10
            pressure = chamber.step(time_sec)
            batch.append({"time_sec": time_sec, "backing_pressure_mtorr": pressure})
            if pressure < 41.5:
                above_since = None
                latched = False
            elif above_since is None:
                above_since = time_sec
        run["playback_sec"] = time_sec
        recent = run.setdefault("recent_telemetry", [])
        recent.extend(batch)
        del recent[:-300]
        await state.emit("telemetry.batch", {"rows": batch, "simulated": True})
        sustained = above_since is not None and time_sec - above_since >= 3
        if (recurring and not latched and sustained) or (
            not recurring and not run["alerts"] and (sustained or chamber.scenario == "bad-sensor" and time_sec >= 7)
        ):
            latched = True
            alert = {"event_id": f"{run_id}:{len(run['alerts']) + 1}", "alert_started_sec": time_sec,
                     "start_sec": above_since if above_since is not None else time_sec - 3,
                     "pressure": chamber.pressure, "simulated": True}
            run["alerts"].append(alert)
            if recurring:
                run["focused_event_id"] = alert["event_id"]
            await state.emit("alert.detected", alert)
            if recurring:
                add_alert(run["showcase_graph"], run_id, alert)
                await state.emit("showcase.graph_changed", {"graph": deepcopy(run["showcase_graph"])})
                state.investigate(evaluate_showcase(run, alert))
            else:
                state.investigate(simulated_council(alert, chamber.scenario))
        await asyncio.sleep(float(os.getenv("LIVE_TICK_SECONDS", "1")))
    run["status"] = "stopped"
    await state.emit("run.finished", {"status": "stopped", "samples": run["samples_played"]})


@asynccontextmanager
async def lifespan(_: FastAPI):
    state.readiness()
    try:
        yield
    finally:
        tasks = {*state.pending}
        if state.worker:
            tasks.add(state.worker)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="NanoShield Live Replay", version="1.0.0", lifespan=lifespan)
frontend_origins = [
    origin.strip() for origin in os.getenv("LIVE_FRONTEND_ORIGINS", "").split(",")
    if origin.strip()
]
if frontend_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=frontend_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type"],
    )


def graph_ready() -> bool:
    password = os.getenv("NEO4J_PASSWORD")
    if not password:
        return False
    uri = os.getenv("NODE3_NEO4J_URI", "bolt://127.0.0.1:7687")
    try:
        with GraphDatabase.driver(uri, auth=(os.getenv("NEO4J_USER", "neo4j"), password),
                                  connection_timeout=1, connection_acquisition_timeout=1,
                                  max_transaction_retry_time=0) as driver:
            driver.verify_connectivity()
    except (ValueError, OSError, RuntimeError, Neo4jError, DriverError):
        return False
    return True


async def council_ready() -> bool:
    url = os.getenv("NODE4_BASE_URL", "http://127.0.0.1:8004").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
            response = await client.get(url + "/health")
            return response.is_success and response.json().get("service") == "node4-council"
    except (httpx.HTTPError, ValueError):
        return False


@app.get("/health")
async def health(request: Request) -> dict[str, Any]:
    components = await asyncio.to_thread(state.readiness)
    graph, council = await asyncio.gather(asyncio.to_thread(graph_ready), council_ready())
    components["neo4j"] = {"ready": graph}
    components["node4"] = {"ready": council}
    components["operator"] = {"ready": bool(os.getenv("LIVE_OPERATOR_TOKEN")) or local_operator(request)}
    public_status = {name: {"ready": item["ready"]} for name, item in components.items()}
    return {"service": "nanoshield-live", "components": public_status, "local_operator": local_operator(request),
            "status": "ready" if all(x["ready"] for x in public_status.values()) else "setup_required"}


@app.get("/api/v1/scenarios")
async def scenarios() -> list[dict[str, str]]:
    return [{"id": key, "label": label} for key, label in SCENARIOS.items()]


@app.post("/api/v1/runs", status_code=201, dependencies=[Depends(require_operator)])
async def start_run(request: StartRequest) -> dict[str, str]:
    if request.scenario_id not in SCENARIOS:
        raise HTTPException(404, "Unknown scenario")
    ready = state.readiness()
    if request.scenario_id not in SIMULATIONS and (not state.bundle or state.telemetry is None):
        raise HTTPException(503, {"message": "Model and telemetry must be configured", "components": ready})
    async with state.lock:
        if state.run and state.run["status"] in {"starting", "running"}:
            return {"run_id": state.run["run_id"], "status": state.run["status"]}
        if state.pending:
            raise HTTPException(409, "Previous investigations are still finishing")
        for socket in tuple(state.clients):
            await socket.close(code=1000)
        state.clients.clear()
        run_id = str(uuid.uuid4())
        state.decisions = {}
        state.chamber = Chamber(request.scenario_id) if request.scenario_id in SIMULATIONS else None
        state.investigations = {}
        state.alert_closed = {}
        state.run = {"run_id": run_id, "scenario_id": request.scenario_id, "status": "starting",
                     "sequence": 0, "playback_sec": 0, "simulated": state.chamber is not None, "alerts": [], "events": deque(maxlen=MAX_EVENTS),
                     "stop_requested": False}
        if request.scenario_id == SHOWCASE:
            state.run["showcase_graph"] = starting_graph(run_id)
        playback = simulate(run_id) if state.chamber else replay(run_id, request.scenario_id)
        state.worker = asyncio.create_task(playback)
        return {"run_id": run_id, "status": "starting"}


@app.post("/api/v1/runs/{run_id}/stop", dependencies=[Depends(require_operator)])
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
    if "showcase_graph" in state.run and any(a["event_id"] == event_id for a in state.run["alerts"]):
        return {**state.run["showcase_graph"], **state.investigations.get(event_id, {})}
    investigation = state.investigations.get(event_id)
    if investigation is None:
        raise HTTPException(404, "Alert not found")
    context = investigation.get("graph_context", {})
    trace = context.get("graph_trace", [])
    simulated = investigation.get("simulated")
    kinds = ("Chamber", "Subsystem", "Incident", "OEM rule", "Resolution") if simulated else (
        "Wafer", "Anomaly", "Telemetry evidence")
    nodes = [{"id": node_id, "label": kind, "kind": kind} for node_id, kind in zip(trace, kinds)]
    pairs = [(0, 1, "HAS_ANOMALY_EVENT"), (1, 2, "HAS_TELEMETRY_EVIDENCE")]
    if simulated:
        pairs = [(0, 1, "HAS_SUBSYSTEM"), (1, 2, "HAS_INCIDENT"),
                 (1, 3, "GOVERNED_BY"), (2, 4, "RESOLVED_BY")]
        fixture = context["fixture"]
        evidence = (
            {"chamber_id": fixture["chamber_id"]},
            {"subsystem_id": fixture["suspected_subsystem"]},
            {"historical_root_cause": fixture["historical_root_cause"]},
            fixture["oem_safety_bounds"],
            {"prior_resolution": fixture["prior_resolution_summary"]},
        )
        for node, properties in zip(nodes, evidence):
            node["properties"] = properties
    edges = [{"source": trace[i], "target": trace[j], "relationship": label}
             for i, j, label in pairs if max(i, j) < len(trace)]
    if trace and not simulated:
        nodes[1]["properties"] = next(
            (alert for alert in state.run["alerts"] if alert["event_id"] == event_id), {}
        )
        nodes[2]["properties"] = context.get("telemetry_evidence", {})
        for field, kind, relationship in (
            ("process_runs", "Process run", "HAS_PROCESS_RUN"),
            ("oes_summaries", "OES summary", "HAS_OES_SUMMARY"),
            ("etch_summaries", "Etch summary", "HAS_ETCH_MEASUREMENTS"),
        ):
            for item in context.get(field, []):
                node_id = kind + ":" + item["id"]
                label = f"{int(item['campaign_sites'])}-point etch" if "campaign_sites" in item else kind
                nodes.append({"id": node_id, "label": label, "kind": kind, "properties": item})
                edges.append({"source": trace[0], "target": node_id, "relationship": relationship})
        for peer in context.get("peers", []):
            peer_id = peer["id"]
            nodes.append({"id": peer_id, "label": peer_id.split("_Wafer_")[-1] + " · Peer wafer",
                          "kind": "Peer wafer", "properties": peer["readings"]})
            edges.append({"source": trace[2], "target": peer_id, "relationship": "COMPARED_WITH"})
        signals = context.get("telemetry_evidence", {}).get("signals", {})
        for signal, values in signals.items():
            sample_id, channel_id = f"{event_id}:{signal}", f"channel:{signal}"
            nodes.extend([
                {"id": sample_id, "label": signal, "kind": "Signal change",
                 "properties": {**values, "difference": values["event_mean"] - values["before_mean"]}},
                {"id": channel_id, "label": signal, "kind": "Sensor channel",
                 "properties": {"channel": signal}},
            ])
            edges.extend([
                {"source": trace[2], "target": sample_id, "relationship": "SUMMARIZES_SIGNAL"},
                {"source": sample_id, "target": channel_id, "relationship": "MEASURES_CHANNEL"},
            ])
        peer_signals = sorted({signal for peer in context.get("peers", []) for signal in peer["readings"]})
        for signal in peer_signals:
            if signal not in signals:
                continue
            sample_id = f"{event_id}:{signal}"
            range_id = f"{sample_id}:peer-range"
            values = [peer["readings"][signal] for peer in context["peers"] if signal in peer["readings"]]
            nodes.append({"id": range_id, "label": signal + " peer range", "kind": "Peer range",
                          "properties": {"min": min(values), "max": max(values), "peer_count": len(values),
                                         "at_alert": context.get("peer_at_alert", {}).get(signal)}})
            edges.append({"source": sample_id, "target": range_id, "relationship": "COMPARED_TO_RANGE"})
            edges.extend({"source": peer["id"], "target": range_id, "relationship": "CONTRIBUTES_READING"}
                         for peer in context["peers"] if signal in peer["readings"])
    return {**investigation, "nodes": nodes, "edges": edges}


@app.post("/api/v1/runs/{run_id}/alerts/{event_id}/decision",
          dependencies=[Depends(require_operator)])
async def decide(run_id: str, event_id: str, request: OperatorDecision) -> dict[str, Any]:
    async with state.lock:
        if not state.run or state.run["run_id"] != run_id:
            raise HTTPException(404, "Run not found")
        prior = state.decisions.get(event_id)
        if prior:
            if prior["decision"] != request.decision:
                raise HTTPException(409, "A decision was already recorded")
            return prior
        detail = state.investigations.get(event_id, {})
        recommendation = detail.get("council", {}).get("recommendation", {})
        assessment = recommendation.get("operational_assessment") or {}
        eligible = (assessment.get("recommended_action") == "MITIGATE"
                    and detail.get("simulated") is True
                    and detail["council"].get("evidence_source") == "demo_fixture"
                    and recommendation.get("execution_parameters", {}).get("requires_human_approval") is True)
        if (not state.chamber or state.chamber.scenario == SHOWCASE or not eligible
                or state.run["status"] != "running" or state.run["stop_requested"]):
            raise HTTPException(409, "No eligible simulated mitigation")
        applied = request.decision == "APPROVED"
        if applied:
            state.chamber.apply()
        result = {"event_id": event_id, "decision": request.decision, "applied": applied,
                  "simulated": True}
        state.decisions[event_id] = result
        await state.emit("operator.decision", result)
        return result


@app.websocket("/ws/v1/runs/{run_id}")
async def run_socket(socket: WebSocket, run_id: str) -> None:
    await socket.accept()
    if not state.run or state.run["run_id"] != run_id:
        await socket.close(code=4404)
        return
    queue = asyncio.Queue(maxsize=64)
    queue.put_nowait({"type": "snapshot", "payload": state.snapshot()})
    state.clients[socket] = queue

    async def send():
        while True:
            await socket.send_json(await queue.get())

    async def receive():
        while True:
            await socket.receive_text()

    tasks = [asyncio.create_task(send()), asyncio.create_task(receive())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        state.clients.pop(socket, None)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@app.post("/api/v1/runs/{run_id}/alerts/{event_id}/focus",
          dependencies=[Depends(require_operator)])
async def focus_alert(run_id: str, event_id: str) -> dict[str, str]:
    run = state.run
    if not run or run["run_id"] != run_id or not any(
        alert["event_id"] == event_id for alert in run["alerts"]
    ):
        raise HTTPException(404, "Alert not found in this run")
    run["focused_event_id"] = event_id
    await state.emit("alert.focused", {"event_id": event_id})
    return {"event_id": event_id}


SCREEN_DIR = ROOT / "react/dist"
app.mount("/assets", StaticFiles(directory=SCREEN_DIR / "assets", check_dir=False), name="react-assets")


@app.get("/wafer-pixels.png", include_in_schema=False)
async def backdrop():
    image = SCREEN_DIR / "wafer-pixels.png"
    if not image.is_file():
        raise HTTPException(404, "Backdrop is not built")
    return FileResponse(image)


@app.get("/", include_in_schema=False)
async def landing():
    return RedirectResponse("/story")


@app.get("/story", include_in_schema=False)
@app.get("/operator", include_in_schema=False)
@app.get("/display/{view}", include_in_schema=False)
async def screen(view: str | None = None):
    if view not in {None, "telemetry", "graph", "council"}:
        raise HTTPException(404, "Display not found")
    entry = SCREEN_DIR / "index.html"
    if not entry.is_file():
        raise HTTPException(503, "Build the React frontend in react/ first")
    return FileResponse(entry)

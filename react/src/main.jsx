import React, { lazy, Suspense, useEffect, useState, useRef } from 'react';
import { createRoot } from 'react-dom/client';
import './style.css';
import Story from './Story';
import CouncilActivity from './CouncilActivity';
import { ProcessBay, IncidentLog, DecisionEvidence, DetectorReadout } from './ProcessBay';

const GraphSpace = lazy(() => import('./GraphSpace.jsx'));

const screens = {
  story: ['/story', 'Story', 'The NanoShield story'],
  operator: ['/operator', 'Operator', 'Replay control'],
  telemetry: ['/display/telemetry', 'Telemetry', 'Live telemetry'],
  graph: ['/display/graph', 'Evidence', 'Evidence graph'],
  council: ['/display/council', 'Council', 'Agent council'],
};
const view = location.pathname.split('/').filter(Boolean).at(-1) || 'story';
const screen = screens[view];
const pretty = value => value.replaceAll('_', ' ').replaceAll('-', ' ');
const last = (items, limit = 300) => items.slice(-limit);
const backend = new URL(import.meta.env.VITE_BACKEND_ORIGIN || location.origin);
const pathFor = id => '/api/v1/runs/' + encodeURIComponent(id);
const alertFor = (run, id) => pathFor(run) + '/alerts/' + encodeURIComponent(id);

async function api(path, body, token) {
  const options = body === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
    body: JSON.stringify(body),
  };
  const response = await fetch(new URL(path, backend), options);
  const data = await response.json();
  if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : 'Request failed');
  return data;
}

function applyEvent(run, { run_id, sequence, type, payload: p }) {
  if (!run || run_id !== run.run_id || sequence <= run.sequence) return run;
  const next = { ...run, sequence };
  if (type === 'telemetry.batch') {
    next.recent_telemetry = last([...(run.recent_telemetry || []), ...p.rows]);
    next.samples_played = (run.samples_played || 0) + p.rows.length;
    next.playback_sec = p.rows.at(-1)?.time_sec ?? run.playback_sec;
    next.status = 'running';
  }
  if (type === 'scores.batch') next.recent_scores = last([...(run.recent_scores || []), ...p.points]);
  if (type === 'alert.detected') {
    next.alerts = [...run.alerts, p];
    if (run.showcase_graph) next.focused_event_id = p.event_id;
  }
  if (type === 'alert.closed') next.alerts = run.alerts.map(a => a.event_id === p.event_id ? p : a);
  if (type === 'alert.focused') next.focused_event_id = p.event_id;
  if (type === 'showcase.graph_changed') next.showcase_graph = p.graph;
  if (type.startsWith('graph.') || type.startsWith('council.') || (type === 'stage.failed' && p.event_id)) {
    const detail = { ...run.investigations[p.event_id], status: type.split('.')[1] };
    if (p.context) detail.graph_context = p.context;
    if (p.advisory) detail.council = p.advisory;
    if (p.step) detail.agent_activity = [...(detail.agent_activity || []), p.step];
    if (p.error) detail.error = p.error;
    next.investigations = { ...run.investigations, [p.event_id]: detail };
  }
  if (type === 'operator.decision') next.decisions = { ...run.decisions, [p.event_id]: p };
  if (type === 'run.finished') next.status = p.status;
  if (type === 'stage.failed' && !p.event_id) next.status = 'failed';
  return next;
}

function useLiveRun() {
  const [run, setRun] = useState(null);
  const [connection, setConnection] = useState('Waiting for a run');
  const socket = useRef(null);
  const active = useRef(null);
  const closed = useRef(false);

  function connect(snapshot) {
    if (closed.current) return;
    if (socket.current) {
      socket.current.onclose = null;
      socket.current.close();
    }
    active.current = snapshot.run_id;
    setRun(snapshot);
    const socketUrl = new URL('/ws/v1/runs/' + encodeURIComponent(snapshot.run_id), backend);
    socketUrl.protocol = backend.protocol === 'https:' ? 'wss:' : 'ws:';
    const next = new WebSocket(socketUrl);
    socket.current = next;
    next.onopen = () => setConnection('Live connection');
    next.onclose = () => setConnection('Reconnecting');
    next.onmessage = ({ data }) => {
      if (socket.current !== next) return;
      const event = JSON.parse(data);
      if (event.type === 'snapshot') {
        setRun(previous => event.payload && (previous?.sequence ?? 0) <= event.payload.sequence
          ? event.payload : previous);
      } else setRun(previous => applyEvent(previous, event));
    };
  }

  useEffect(() => {
    closed.current = false;
    async function sync() {
      try {
        const snapshot = await api('/api/v1/runs/current');
        if (snapshot && (active.current !== snapshot.run_id || socket.current?.readyState === WebSocket.CLOSED)) {
          connect(snapshot);
        }
      } catch {
        if (!closed.current) setConnection('Service unavailable');
      }
    }
    sync();
    const timer = setInterval(sync, 2000);
    return () => {
      closed.current = true;
      clearInterval(timer);
      if (socket.current) {
        socket.current.onclose = null;
        socket.current.close();
      }
    };
  }, []);

  return { run, connection, connect };
}

function Panel({ title, children, className = '' }) {
  return <section className={'panel ' + className}><h2>{title}</h2>{children}</section>;
}

function Chart({ title, points, limit, marker, markers = [] }) {
  const canvas = useRef(null);
  useEffect(() => {
    function draw() {
      const el = canvas.current, w = el.clientWidth, h = el.clientHeight, dpr = devicePixelRatio || 1;
      el.width = w * dpr; el.height = h * dpr;
      const ctx = el.getContext('2d');
      ctx.scale(dpr, dpr);
      ctx.font = '11px monospace';
      ctx.fillStyle = '#bcc7b2';
      if (!points.length) { ctx.fillText('Waiting for readings', 20, 28); return; }
      const xs = [points[0][0], points.at(-1)[0]];
      const values = points.map(p => p[1]);
      if (limit !== undefined) values.push(limit);
      const low = Math.min(...values), high = Math.max(...values);
      const x = t => 53 + (t - xs[0]) / Math.max(1, xs[1] - xs[0]) * (w - 68);
      const y = v => h - 25 - (v - low) / Math.max(.001, high - low) * (h - 45);
      function line(coords, color, dash = []) {
        ctx.strokeStyle = color; ctx.setLineDash(dash); ctx.beginPath();
        coords.forEach(([a, b], i) => i ? ctx.lineTo(a, b) : ctx.moveTo(a, b));
        ctx.stroke();
      }
      for (let i = 0; i <= 4; i++) {
        const value = low + (high - low) * i / 4;
        line([[53, y(value)], [w - 15, y(value)]], '#3c4a39');
        ctx.fillText(value.toFixed(3), 5, y(value) + 4);
      }
      ctx.fillText(xs[1].toFixed(1) + ' s', w - 70, h - 6);
      if (limit !== undefined) line([[53, y(limit)], [w-15, y(limit)]], '#ffca88', [6, 5]);
      for (const time of new Set([...markers, marker])) {
        if (time >= xs[0] && time <= xs[1]) line([[x(time),18],[x(time),h-25]], '#ffca88');
      }
      line(points.map(([t, v]) => [x(t), y(v)]), '#b4e279');
    }
    draw();
    const observer = new ResizeObserver(draw);
    observer.observe(canvas.current);
    return () => observer.disconnect();
  }, [points, limit, marker, markers]);
  return <Panel title={title}><canvas ref={canvas} role="img" aria-label={title} />
    {limit !== undefined && <p className="legend"><i /> Demo threshold {limit.toFixed(6)}</p>}</Panel>;
}

function Telemetry({ run, alert, decision }) {
  const simulated = run?.simulated;
  const markers = (run?.alerts || []).map(item => item.alert_started_sec);
  const pressure = (run?.recent_telemetry || [])
    .map(x => [x.time_sec, x.backing_pressure_mtorr ?? x.Pressure]).filter(x => Number.isFinite(x[1]));
  const points = (run?.recent_scores || []).map(x => [x.time_sec, x.anomaly_score]);
  const reflected = (run?.recent_telemetry || [])
    .map(x => [x.time_sec, x.SourceRFReflectedPower]).filter(x => Number.isFinite(x[1]));
  return <>
    <ProcessBay {...{ run, alert, decision }} />
    {!simulated && <DetectorReadout run={run} />}
    <div className="columns">
    <Chart title={simulated ? 'Simulated backing pressure (mTorr)' : 'Recorded chamber pressure'}
      points={pressure} limit={simulated ? 41.5 : undefined} markers={markers} />
    {simulated
      ? <Panel title="Scoring"><p>This fixture demonstrates the simulated council and operator response.</p></Panel>
      : <>
        <Chart title="Joblib anomaly score" points={points} limit={run?.threshold} marker={alert?.alert_started_sec} />
        <Chart title="Recorded reflected RF power" points={reflected} marker={alert?.alert_started_sec} />
      </>}
    </div>
    <IncidentLog run={run} selected={alert} />
  </>;
}

function PeerRange({ properties }) {
  const { min, max, at_alert: observed } = properties;
  if (!Number.isFinite(observed)) return null;
  const lo = Math.min(min, observed), hi = Math.max(max, observed);
  const gap = Math.max(.0001, (hi - lo) * .12);
  const pos = value => (value - lo + gap) / (hi - lo + gap * 2) * 100;
  return <div className="range-comparison">
    <p>{observed < min || observed > max ? 'Alert reading is outside the matched peer range.'
      : 'Alert reading is within the matched peer range.'}</p>
    <div className="range-track" role="img" aria-label={
      'Peer range ' + min.toPrecision(5) + ' to ' + max.toPrecision(5) + ', alert reading ' + observed.toPrecision(5)}>
      <span className="range-band" style={{left: pos(min) + '%', width: Math.max(1,pos(max)-pos(min)) + '%'}} />
      <i style={{left: pos(observed) + '%'}} />
    </div>
    <small>Green band · matched peers &nbsp; Amber marker · alert reading</small>
  </div>;
}

function Evidence({ run, alert, detail }) {
  const [response, setResponse] = useState(null);
  const [selected, setSelected] = useState(null);
  const showcase = run?.showcase_graph;
  const graphPath = !showcase && alert ? alertFor(run.run_id, alert.event_id) + '/graph' : null;
  const graphKey = showcase ? run.run_id : graphPath;
  const phase = detail?.status;
  useEffect(() => {
    if (!graphPath || !phase) return;
    let current = true;
    api(graphPath).then(data => { if (current) setResponse({ key: graphPath, data }); })
      .catch(error => { if (current) setResponse({ key: graphPath, error: error.message }); });
    return () => { current = false; };
  }, [graphPath, phase]);
  const current = response?.key === graphPath ? response : null;
  const edges = showcase?.edges || current?.data?.edges || [];
  const nodes = showcase?.nodes || current?.data?.nodes || [];
  const active = selected?.key === graphKey ? selected.id : null;
  const inspected = nodes.find(n => n.id === active);
  const retrieval = showcase && nodes.find(n => n.id === alert?.event_id)?.properties?.evaluation;
  const selectNode = id => setSelected({ key: graphKey, id });
  const matched = edges.filter(e => !active || [e.source, e.target].includes(active));
  return <Panel title="Selected alert evidence">
    {!alert && !showcase ? <p>Waiting for a sustained alert.</p> : <>
      {showcase && <div className="graph-counts">
        <strong>{nodes.length} nodes</strong><strong>{edges.length} relationships</strong>
        <span>Simulated reference graph</span>
      </div>}
      {alert && <p className="mono">{alert.event_id} · {pretty(phase || 'evaluating')}</p>}
      {retrieval && <p role="status">Evidence retrieval · {retrieval}</p>}
      {current?.error && <p role="status">{current.error}</p>}
      {nodes.length > 0 && <>
        <Suspense fallback={<p role="status">Loading the 3D graph…</p>}>
          <GraphSpace key={graphKey} nodes={nodes} edges={edges} active={active} onSelect={selectNode} showcase={Boolean(showcase)} />
        </Suspense>
        <div className="evidence-workbench">
          <aside aria-label="Evidence nodes">
            <h3>Inspect a node</h3>
            <div className="nodes">{nodes.map(n => <button key={n.id} aria-pressed={active === n.id}
              onClick={() => selectNode(active === n.id ? null : n.id)}>{n.label}</button>)}</div>
          </aside>
          <article className="inspector">
            <header className="inspection-header">
              <div className={'inspection-icon ' + (inspected ? 'active' : '')} aria-hidden="true">◆</div>
              <div><small>{inspected?.kind || 'Node inspector'}</small>
              <h3>{inspected?.label || 'Evidence details'}</h3></div>
            </header>
            {inspected ? <>
              <p className="mono">{inspected.id}</p>
              {inspected.kind === 'Peer range' && <PeerRange properties={inspected.properties} />}
              <div className="inspection-links">{matched.map(edge => <button key={JSON.stringify(edge)}
                onClick={() => selectNode(edge.source === active ? edge.target : edge.source)}>
                {pretty(edge.relationship.toLowerCase())} · {nodes.find(node => node.id ===
                  (edge.source === active ? edge.target : edge.source))?.label}
              </button>)}</div>
              <dl>{Object.entries(inspected.properties || {}).filter(([key]) => !['id', 'signals'].includes(key))
                .map(([key, value]) => <div key={key}><dt>{pretty(key)}</dt>
                  <dd>{typeof value === 'number' ? Number(value.toFixed(5)).toString() :
                    Array.isArray(value) ? value.join(' – ') : String(value)}</dd></div>)}</dl>
              {inspected.properties?.signals && <div className="signal-table"><table>
                <thead><tr><th>Signal</th><th>Before</th><th>During</th></tr></thead>
                <tbody>{Object.entries(inspected.properties.signals).map(([name, value]) =>
                  <tr key={name}><td>{name}</td><td>{value.before_mean.toPrecision(5)}</td>
                    <td>{value.event_mean.toPrecision(5)}</td></tr>)}</tbody>
              </table></div>}
            </> : <p>Select a node in the scene or from the list to inspect its source data.</p>}
          </article>
        </div>
        <details className="edge-details"><summary>{matched.length} {active ? 'connected' : 'graph'} relationships</summary>
          <div className="edges" aria-label="Neo4j relationships">
            {matched.map(e => <div className="edge" key={JSON.stringify(e)}>
              <span>{e.source}</span><span className="relationship">{pretty(e.relationship.toLowerCase())} →</span>
              <span>{e.target}</span></div>)}
          </div>
        </details>
      </>}
      {current?.data?.graph_context?.evidence_source === 'demo_fixture' && <p>Simulated equipment history</p>}
    </>}
  </Panel>;
}

const stageNames = {
  fetch_rag_node: 'Evidence retrieval', orchestrator_node: 'Triage',
  yield_agent_node: 'Yield', throughput_agent_node: 'Throughput',
  safety_agent_node: 'Safety gate', synthesizer_node: 'Recommendation',
};

function Council({ alert, detail, decision, run }) {
  const result = detail?.council;
  const recommendation = result?.recommendation;
  const trace = recommendation?.trace_metadata;
  const assessment = recommendation?.operational_assessment;
  return <Panel title="Selected alert review">
    {!alert && <p>Waiting for a sustained alert.</p>}
    {alert && <p className="mono">{alert.event_id} · {pretty(detail?.status || 'queued')}</p>}
    {detail?.error && <p role="status">{detail.error}</p>}
    {alert && <CouncilActivity key={alert.event_id} detail={detail} run={run} eventId={alert.event_id}
      autoReplay={Boolean(run.showcase_graph)}>

    {result && !recommendation && <>
      <h3 className="amber">Manual review</h3>
      {result.peer_summary && <p>{result.peer_summary}</p>}
      {result.findings?.length > 0 && <ul>{result.findings.map((finding, i) => <li key={i}>{finding}</li>)}</ul>}
      <p>{result.diagnostic_next_step}</p>
    </>}
    {recommendation && <><p className="amber">Simulated attributed event</p>
      <div className="process-values">
        <div><small>Recommended action</small><strong>{pretty(assessment?.recommended_action || 'review')}</strong></div>
        <div><small>Urgency</small><strong>{pretty(assessment?.urgency || 'unavailable')}</strong></div>
        <div><small>Evidence confidence</small><strong>{assessment?.data_confidence || '—'}</strong></div>
      </div>
      {assessment?.reasons?.length > 0 && <ul>{assessment.reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>}
      <DecisionEvidence {...{ detail, run, decision }} />
      {trace && <section className="trace-report">
        <h3>Execution trace</h3>
        <p>{trace.total_ms.toFixed(1)} ms total · Evidence source {pretty(trace.rag_source)}</p>
        <div className="trace-stages">{Object.entries(trace.nodes).map(([name, stage]) =>
          <article key={name}><strong>{stageNames[name] || pretty(name)}</strong>
            <span>{stage.duration_ms.toFixed(1)} ms · {stage.mode}</span>
            {stage.detail && <small>{stage.detail}</small>}</article>)}</div>
      </section>}
    </>}
    {decision && <p>Operator decision · {decision.decision}</p>}
    </CouncilActivity>}
  </Panel>;
}

const scenarioGuide = {
  'recurring-faults': 'One simulated sustained fault every 30 seconds. Watch one or two evidence links appear each second, then follow the council.',
  'wafer-08-baseline': 'Recorded sensor values with two known replay alerts. Follow their evidence and manual-review outcomes.',
  nominal: 'Normal pressure variation. Expected result: no sustained alert.',
  'short-spike': 'A brief pressure excursion from roughly 4 to 5.3 seconds. The detector should filter it.',
  'attributed-simulation': 'Sustained pressure drift. Inspect the full council and approve or reject the simulated mitigation.',
  'fast-drift': 'Steeper pressure rise with an urgent council review.',
  abort: 'A simulated fault with insufficient time for the proposed purge. Expect preparation to abort.',
  'bad-sensor': 'Inconsistent pressure readings and a degraded-data fixture. Expect diagnostic investigation.',
};

function Operator({ run, alert, detail, decision, connect }) {
  const [scenarios, setScenarios] = useState([]);
  const [token, setToken] = useState('');
  const [localOperator, setLocalOperator] = useState(false);
  const [scenario, setScenario] = useState('recurring-faults');
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    Promise.all([api('/api/v1/scenarios'),api('/health')])
      .then(([options, health]) => { setScenarios(options); setLocalOperator(health.local_operator); })
      .catch(e => setStatus(e.message));
  }, []);
  async function act(callback) {
    setBusy(true); setStatus('');
    try { await callback(); } catch (e) { setStatus(e.message); }
    finally { setBusy(false); }
  }
  const running = ['running', 'starting'].includes(run?.status);
  const eligible = detail?.council?.recommendation?.operational_assessment?.recommended_action === 'MITIGATE';
  return <>
    <Panel title="Replay">
      <form onSubmit={event => {
        event.preventDefault();
        const scenario_id = new FormData(event.currentTarget).get('scenario');
        act(async () => {
          const response = await api('/api/v1/runs', { scenario_id }, token);
          connect(await api(pathFor(response.run_id)));
        });
      }}>
        <label>Scenario<select name="scenario" required value={scenario} onChange={event => setScenario(event.target.value)}>{scenarios.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}</select></label>
        {!localOperator && <label>Operator token<input type="password" required autoComplete="off" value={token}
          onChange={event => setToken(event.target.value)} /></label>}
        <button className="primary" disabled={busy || running || !scenarios.length}>Start replay</button>
        <button type="button" disabled={busy || !running}
          onClick={() => act(() => api(pathFor(run.run_id) + '/stop', {}, token))}>Stop</button>
      </form>
      <p>{scenarioGuide[scenario]}</p>
      {localOperator && <p>Local demo controls enabled.</p>}
      {status && <p role="status" className="amber">{status}</p>}
    </Panel>
    <div className="columns">
      <Panel title="Shared alert selection">
        {run?.alerts.length ? <div className="nodes">{run.alerts.map(a =>
          <button key={a.event_id} aria-pressed={a.event_id === alert?.event_id} disabled={busy}
            onClick={() => act(() => api(alertFor(run.run_id, a.event_id) + '/focus', {}, token))}>
            {a.alert_started_sec.toFixed(2)} s
          </button>)}</div> : <p>Alerts appear here during replay.</p>}
      </Panel>
      <Panel title="Operator decision">
        <DecisionEvidence {...{ detail, run, decision }} />
        {decision ? <p>{decision.decision}{decision.applied && ' · Simulated mitigation applied'}</p>
          : eligible && running && !run.showcase_graph ? <div className="nodes">
            {['APPROVED','REJECTED'].map(choice => <button type="button" key={choice} disabled={busy}
              onClick={() => act(() => api(alertFor(run.run_id, alert.event_id) + '/decision', { decision: choice }, token))}>
              {choice === 'APPROVED' ? 'Approve simulation' : 'Reject'}</button>)}
          </div> : <p>{run?.showcase_graph ? 'Use Sustained drift to demonstrate operator approval and recovery.' : 'No eligible simulated recommendation.'}</p>}
      </Panel>
    </div>
  </>;
}

function AlertPath({ run, alert, detail, decision }) {
  const simulated = run?.simulated;
  const result = detail?.council;
  const graphStatus = detail?.graph_context ? 'Evidence retrieved' : detail?.status === 'event_written'
    ? 'Alert written' : detail?.status === 'evidence_linked' ? 'Evidence linked' : 'Waiting for alert evidence';
  const review = decision ? decision.decision === 'APPROVED' ? 'Approved · simulation' : 'Rejected'
    : result?.recommendation ? 'Recommendation ready' : result ? 'Manual review'
    : ['queued','council_running','advisory_ready'].includes(detail?.status) ? 'Review in progress' : 'Waiting for evidence';
  const stages = [
    ['01', 'Telemetry', run?.status === 'running' ? 'Receiving readings' : run ? pretty(run.status) : 'Waiting for a run'],
    ['02', simulated ? 'Simulated drift' : 'Detection', alert ? 'Alert at ' + alert.alert_started_sec.toFixed(2) + ' s'
      : simulated ? 'Waiting for fixture' : 'Watching the threshold'],
    ['03', simulated ? 'Demo evidence' : 'Neo4j evidence', graphStatus],
    ['04', 'Council', detail?.error ? 'Investigation failed' : review],
  ];
  return <ol className="alert-path" aria-label="Live alert workflow">{stages.map(([id,label,status]) =>
    <li key={id}><span className="path-index">{id}</span><div><strong>{label}</strong><small>{status}</small></div></li>)}</ol>;
}

function App() {
  const { run, connection, connect } = useLiveRun();
  const alert = run?.alerts.find(a => a.event_id === run.focused_event_id) || run?.alerts.at(-1);
  const detail = run?.investigations[alert?.event_id];
  const decision = run?.decisions[alert?.event_id];
  const simulated = run?.simulated;
  return <>
    <header><a className="brand" href="/display/telemetry"><span aria-hidden="true" />NanoShield</a>
      <nav aria-label="Screens">{Object.values(screens).map(([href, label]) =>
        <a key={href} href={href} aria-current={location.pathname === href ? 'page' : undefined}>{label}</a>)}</nav>
    </header>
    <main>
      <div className="hero">
        <div><h1>{screen[2]}</h1>
          <p>{simulated ? 'Simulated chamber · 10 Hz' : 'Recorded plant telemetry · Live replay'}</p></div>
        <span className="connection" role="status"><i className={connection === 'Live connection' ? 'online' : ''} />{connection}</span>
      </div>
      <div className="readouts">
        <div><small>Run</small><strong>{run?.run_id.slice(0, 8) || '—'}</strong></div>
        <div><small>State</small><strong>{run?.status || 'idle'}</strong></div>
        <div><small>Process time</small><strong>{run ? (run.playback_sec || 0).toFixed(1) + ' s' : '—'}</strong></div>
        <div><small>Samples</small><strong>{(run?.samples_played || 0).toLocaleString()}</strong></div>
        <div><small>Alerts</small><strong>{run?.alerts.length || 0}</strong></div>
      </div>
      {view !== 'story' && <AlertPath {...{ run, alert, detail, decision }} />}
      {view === 'story' && <Story run={run} />}
      {view === 'operator' && <Operator {...{ run, alert, detail, decision, connect }} />}
      {view === 'telemetry' && <Telemetry {...{ run, alert, decision }} />}
      {view === 'graph' && <Evidence {...{ run, alert, detail }} />}
      {view === 'council' && <Council {...{ alert, detail, decision, run }} />}
    </main>
  </>;
}

if (screen) createRoot(document.getElementById('root')).render(<App />);

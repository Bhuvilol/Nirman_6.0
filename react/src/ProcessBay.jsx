import React, { useEffect, useRef } from 'react';

const number = (value, digits = 2) => Number.isFinite(value) ? value.toFixed(digits) : '—';

export function currentSignals(run) {
  const samples = run?.recent_telemetry || [];
  const latest = samples.at(-1) || {};
  const value = latest.backing_pressure_mtorr ?? latest.Pressure;
  const previous = samples[Math.max(0, samples.length - 11)] || {};
  const before = previous.backing_pressure_mtorr ?? previous.Pressure;
  return {
    value, delta: Number.isFinite(before) && Number.isFinite(value) ? value - before : null,
    rf: latest.SourceRFReflectedPower,
    rfLoad: latest.SourceRFLoadPower,
    foreline: latest.ForeLinePressure,
    simulated: run?.simulated,
  };
}

function ChamberDrawing({ active, rf, applied }) {
  const canvas = useRef(null);
  useEffect(() => {
    const ctx = canvas.current.getContext('2d');
    const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;
    let timer;
    function draw(ms = 0) {
      const tick = reduceMotion ? 0 : Math.floor(ms / 120);
      ctx.clearRect(0, 0, 400, 250);
      function polygon(points, color) {
        ctx.fillStyle = color; ctx.beginPath();
        points.forEach(([x,y],i) => i ? ctx.lineTo(x,y) : ctx.moveTo(x,y));
        ctx.closePath(); ctx.fill();
      }
      function block(x,y,w,h,depth,top,front,side) {
        polygon([[x,y],[x+depth,y-depth],[x+w+depth,y-depth],[x+w,y]],top);
        polygon([[x+w,y],[x+w+depth,y-depth],[x+w+depth,y+h-depth],[x+w,y+h]],side);
        ctx.fillStyle=front; ctx.fillRect(x,y,w,h);
      }
      block(66,184,242,22,39,'#748461','#343f33','#283329');
      block(91,93,181,95,38,'#abb291','#4a5b4b','#314638');
      block(131,75,90,20,29,'#c1c4a0','#536954','#384b3b');
      block(286,105,23,37,19,'#a5af80','#4d614b','#324639');
      block(48,137,38,34,13,'#888a70','#4e5949','#303c31');
      ctx.fillStyle='#172923'; ctx.fillRect(112,104,139,67);
      ctx.fillStyle='#263f37'; ctx.fillRect(117,109,129,57);
      ctx.fillStyle='#b2bf88'; ctx.fillRect(131,151,101,5);
      ctx.fillStyle='#6e8c68'; ctx.fillRect(143,156,77,4);
      for (const [x,y] of [[100,102],[260,102],[100,176],[260,176]]) {
        ctx.fillStyle='#c4cba0'; ctx.fillRect(x,y,5,5);
      }
      const on = active && (rf === undefined || rf > 0);
      for (let i=0;i<18;i++) {
        const ox=(i*29+tick*3)%113, oy=(i*13-tick*2+2000)%36;
        ctx.fillStyle = on ? (applied ? '#a6ee9b' : ['#8de6b0','#b6dc92','#ecd288'][i%3]) : '#486258';
        ctx.fillRect(124+ox,112+oy,3,3);
      }
      ctx.fillStyle = on ? '#bfe78b' : '#73826e';
      ctx.fillRect(296,115,7,7);
      if (on && !reduceMotion) timer=requestAnimationFrame(draw);
    }
    draw();
    return () => cancelAnimationFrame(timer);
  }, [active, rf, applied]);

  return <canvas className="chamber-drawing" ref={canvas} width={400} height={250}
    role="img" aria-label="Stylized chamber diagram. Plasma indicator represents recorded RF power or active simulation." />;
}

export function ProcessBay({ run, alert, decision }) {
  const { value, delta, rfLoad, rf, foreline, simulated } = currentSignals(run);
  const active = run?.status === 'running';
  return <section className="panel process-bay">
    <div className="process-illustration">
      <span className="block-tag">Node 01 · Chamber view</span>
      <ChamberDrawing active={active} rf={rfLoad} applied={decision?.applied} />
      <div className="bay-caption">
        <strong>{simulated ? 'Simulated chamber' : 'Recorded wafer chamber'}</strong>
        <span>{simulated ? 'Illustrated simulation' : 'Illustrated sensor activity'}</span>
      </div>
    </div>
    <div className="process-metrics">
      <h2>Process readings</h2>
      <div className="process-values">
        <div><small>{simulated ? 'Backing pressure (mTorr)' : 'Chamber pressure'}</small><strong>{number(value, simulated ? 2 : 5)}</strong></div>
        <div><small>{simulated ? 'Pressure change · last second' : 'Pressure change · last 2 seconds'}</small>
          <strong>{delta === null ? '—' : (delta > 0 ? '+' : '') + number(delta, simulated ? 2 : 5)}</strong></div>
        {!simulated && <><div><small>Foreline pressure</small><strong>{number(foreline)}</strong></div>
          <div><small>Reflected RF power</small><strong>{number(rf)}</strong></div></>}
      </div>
      <p className={alert ? 'amber' : ''}>{decision?.applied ? 'Simulated mitigation applied. Watch the pressure trend.' :
        alert ? 'Selected alert at ' + alert.alert_started_sec.toFixed(2) + ' s' :
        active ? 'Monitoring for a sustained event.' : 'Start a replay to see the chamber update.'}</p>
    </div>
  </section>;
}

export function IncidentLog({ run, selected }) {
  return <section className="panel">
    <h2>Sustained alert log</h2>
    {!run?.alerts.length ? <p>No sustained alerts in this run.</p> :
      <div className="alert-log">{run.alerts.map(alert => {
        const outcome = run.investigations[alert.event_id]?.council;
        const status = outcome?.recommendation ? 'Council recommendation' : outcome ? 'Manual review' : 'Investigation pending';
        return <article key={alert.event_id} className={selected?.event_id === alert.event_id ? 'selected-alert' : ''}>
          <strong>{alert.alert_started_sec.toFixed(2)} s</strong>
          <span>{status}</span>
          <span>{alert.peak_anomaly_score === undefined ? 'Simulated drift' : 'Peak score ' + number(alert.peak_anomaly_score, 4)}</span>
        </article>;
      })}</div>}
  </section>;
}

export function DecisionEvidence({ detail, run, decision }) {
  const recommendation = detail?.council?.recommendation;
  if (!recommendation) return null;
  const parameters = recommendation.execution_parameters || {};
  const { value, delta, simulated } = currentSignals(run);
  return <>
    <div className="process-values">
      <div><small>Valve adjustment</small><strong>{number(parameters.target_valve_adjustment_pct)}%</strong></div>
      <div><small>Purge flow</small><strong>{number(parameters.purge_flow_sccm, 0)} sccm</strong></div>
      <div><small>Purge duration</small><strong>{number(parameters.purge_duration_sec, 0)} s</strong></div>
    </div>
    <p>{recommendation.recommended_mitigation}</p>
    {simulated && decision && <p>Latest simulated pressure <strong>{number(value)} mTorr</strong>
      {delta !== null && ' · ' + (delta < 0 ? 'falling' : delta > 0 ? 'rising' : 'stable')}</p>}
  </>;
}

export function DetectorReadout({ run }) {
  const points = run?.recent_scores || [];
  const latest = points.at(-1);
  const threshold = run?.threshold;
  let duration = 0;
  if (latest?.above_threshold) {
    let prior = latest;
    for (let i = points.length - 2; i >= 0; i--) {
      const point = points[i];
      if (!point.above_threshold || prior.time_sec - point.time_sec > 0.5) break;
      duration = latest.time_sec - point.time_sec;
      prior = point;
    }
  }
  return <section className="panel detector">
    <div><span className="block-tag">Node 02 · Anomaly detector</span><h2>Is the change sustained?</h2>
      <p>{latest?.above_threshold
        ? duration >= 3 - 1e-8 ? 'Sustained crossing detected.' : 'Score is above threshold. Checking how long it lasts.'
        : latest ? 'Latest score is below threshold.' : 'Waiting for the first score.'}</p></div>
    <div>
      <div className="process-values">
        <div><small>Latest score</small><strong>{number(latest?.anomaly_score, 5)}</strong></div>
        <div><small>Demo threshold</small><strong>{number(threshold, 5)}</strong></div>
        <div><small>Continuous crossing</small><strong>{duration.toFixed(1)} / 3 s</strong></div>
      </div>
      <progress aria-label="Seconds above threshold toward a sustained alert" max={3} value={Math.min(3,duration)} />
    </div>
  </section>;
}

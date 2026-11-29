import React, { useEffect, useState } from 'react';

import { agents, Audit, Findings } from './CouncilJournal';

// Keep the presentation under the recurring alert cadence. The measured
// execution times in each journal entry remain unchanged.
const STEP_MS = 1100;

export default function CouncilActivity({ detail, run, eventId, autoReplay = false, children }) {
  const steps = detail?.agent_activity || [];
  const [cursor, setCursor] = useState(autoReplay ? 0 : null);
  const [playing, setPlaying] = useState(autoReplay);
  useEffect(() => {
    if (!playing || cursor === null || cursor >= steps.length) return;
    const timer = setTimeout(() => setCursor(value => value + 1), STEP_MS);
    return () => clearTimeout(timer);
  }, [playing, cursor, steps.length]);
  const visibleSteps = cursor === null ? steps : steps.slice(0, cursor);
  const traces = detail?.council?.recommendation?.trace_metadata?.nodes || {};
  const presenting = playing && (visibleSteps.length < steps.length || (!detail?.council && !detail?.error));
  const showLatest = cursor === null || (!steps.length && Boolean(detail?.council));
  const revealOutcome = showLatest || (!presenting && visibleSteps.length === steps.length);
  if (!autoReplay && !steps.length && !Object.keys(traces).length) {
    return <><Audit run={run} eventId={eventId} steps={steps} result={detail?.council} />{children}</>;
  }
  return <>
  <div className="council-workbench">
  <section className="activity-board" aria-label="Agent execution">
    <header><h3>Agent execution</h3><span className="block-tag">Replay pace · 1.1 s per event</span></header>
    <p>Yield and Throughput evaluate in parallel. Safety waits for both.</p>
    <div className="activity-flow directed-flow">
      {agents.map(([id,name]) => {
        const progress = visibleSteps.filter(step => step.node === id).at(-1);
        const step = progress || (showLatest && traces[id] && { ...traces[id], phase: 'completed' });
        return <article key={id} data-agent={id} className={'agent-step ' + (step?.phase || 'waiting')}>
          <span aria-hidden="true" className="agent-light" />
          <span aria-hidden="true" className="activity-connector" />
          <div><strong>{name}</strong><small>{step?.phase === 'started' ? 'Running' : step?.phase || 'Waiting'}</small>
            {step?.duration_ms !== undefined && <small>{step.mode} · {step.duration_ms.toFixed(1)} ms</small>}
          </div>
        </article>;
      })}
    </div>
    <div className="trace-controls">
      <label>Inspect recorded execution
        <input type="range" disabled={!steps.length} min={0} max={steps.length} value={cursor ?? steps.length}
          onChange={event => { setPlaying(false); setCursor(Number(event.target.value)); }} />
      </label>
      <span>{cursor ?? steps.length} / {steps.length} events</span>
      <button disabled={!steps.length} onClick={() => {setCursor(0); setPlaying(true);}}>Replay execution</button>
      <button disabled={!steps.length} onClick={() => {setPlaying(false); setCursor(null);}}>Follow latest</button>
    </div>
  </section>
  <Findings steps={visibleSteps} result={revealOutcome ? detail?.council : null} />
  <Audit run={run} eventId={eventId} steps={visibleSteps} result={revealOutcome ? detail?.council : null} />
  </div>
  {revealOutcome && children}
  </>;
}

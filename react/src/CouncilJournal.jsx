import React from 'react';

export const agents = [
  ['fetch_rag_node', 'Load evidence'],
  ['orchestrator_node', 'Assess urgency'],
  ['yield_agent_node', 'Yield assessment'],
  ['throughput_agent_node', 'Throughput assessment'],
  ['safety_agent_node', 'Safety gate'],
  ['synthesizer_node', 'Synthesize recommendation'],
];
const labels = Object.fromEntries(agents);
const councilStages = [
  ['yield_agent_node', 'yield_agent', 'Yield'],
  ['throughput_agent_node', 'throughput_agent', 'Throughput'],
  ['safety_agent_node', 'safety_agent', 'Safety'],
];
const utcClock = value => new Date(value).toLocaleTimeString('en-GB', {timeZone:'UTC'});

export function Findings({ steps, result }) {
  const recommendation = result?.recommendation;
  return <aside className="decision-board">
    <div className="decision-board-heading">
      <h3>Agent decisions</h3>
      <small>Revealed as stages complete</small>
    </div>
    <div className="decision-board-scroll" tabIndex={0} aria-label="Agent findings">
      {councilStages.map(([stage, key, title]) => {
        const completed = steps.filter(step => step.node === stage && step.phase === 'completed').at(-1);
        const text = completed?.conclusion || ((completed || !steps.length) && recommendation?.agent_consensus?.[key]);
        return <article key={stage}>
          <h4>{title} {completed?.mode && <small>{completed.mode === 'llm' ? 'LLM' : completed.mode}</small>}</h4>
          <p>{text || 'Waiting for assessment.'}</p>
        </article>;
      })}
      {recommendation && <article className="final-finding">
        <h4>Council conclusion</h4><p>{recommendation.recommended_mitigation}</p>
      </article>}
    </div>
  </aside>;
}

function AuditEntries({ steps }) {
  return <ol className="audit-entries">
    {steps.map((step, index) => <li key={index}>
      <div className="audit-entry-title">
        {step.timestamp && <time dateTime={step.timestamp}>{utcClock(step.timestamp)} UTC</time>}
        <strong>{labels[step.node] || step.node}</strong>
        <span>{step.phase}</span>
        {step.duration_ms !== undefined && <span>{step.mode} · {step.duration_ms.toFixed(1)} ms</span>}
      </div>
      {step.conclusion && <p>{step.conclusion}</p>}
    </li>)}
  </ol>;
}

export function Audit({ run, eventId, steps, result }) {
  const conclusion = result?.recommendation?.recommended_mitigation || result?.diagnostic_next_step;
  const history = [...(run?.alerts || [])].reverse().filter(alert => alert.event_id !== eventId);
  return <section className="council-audit" aria-label="Council audit log">
    <h3>Audit log</h3>
    <div className="audit-scroll" tabIndex={0} aria-label="Recorded events">
    <p>Selected alert</p>
    {steps.length ? <AuditEntries steps={steps} /> : <p>Waiting for recorded agent events.</p>}
    {conclusion && <p className="audit-conclusion"><strong>Conclusion</strong> · {conclusion}</p>}
    {history.length > 0 && <div className="audit-history"><h4>Other alerts in this run</h4>
      {history.map(alert => {
        const detail = run.investigations?.[alert.event_id];
        const journal = detail?.agent_activity || [];
        const outcome = detail?.council;
        const action = outcome?.recommendation?.operational_assessment?.recommended_action;
        return <details key={alert.event_id}>
          <summary>Alert at {alert.alert_started_sec.toFixed(2)} s · {action?.replaceAll('_', ' ') ||
            (outcome?.disposition === 'manual_review' ? 'Manual review' : detail?.error ? 'Failed' : 'Pending')}</summary>
          <AuditEntries steps={journal} />
          {outcome && <p><strong>Conclusion</strong> · {outcome.recommendation?.recommended_mitigation || outcome.diagnostic_next_step}</p>}
        </details>;
      })}
    </div>}
    </div>
  </section>;
}

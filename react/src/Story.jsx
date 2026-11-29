import React from 'react';

const nodes = [
  { number: '01', title: 'Telemetry', owner: 'Prakhar', href: '/display/telemetry',
    input: 'Recorded 5 Hz wafer readings or a separately labeled chamber simulation.',
    output: 'One-second dashboard updates with original process timestamps.',
    reason: 'Watching the samples arrive shows when pressure and RF conditions change. Recorded and simulated data have distinct roles.' },
  { number: '02', title: 'Anomaly scoring', owner: 'Pratikshya', href: '/display/telemetry',
    input: 'Decoded sensor values and a saved scikit-learn Joblib model.',
    output: 'Anomaly scores and one alert after three continuous seconds above the demo threshold.',
    reason: 'A sustained rule filters short spikes. The score measures how unusual the readings are and cannot establish a physical fault by itself.' },
  { number: '03', title: 'Evidence graph', owner: 'Bhabesh', href: '/display/graph',
    input: 'Alert ID, wafer, event window, and telemetry.',
    output: 'Neo4j links to telemetry evidence, RF-matched peers, and available wafer summaries.',
    reason: 'The operator can inspect what supports the review. Historical incidents and OEM limits are retrieved when an attributed scenario has applicable records.' },
  { number: '04', title: 'Agent council', owner: 'Mandeep', href: '/display/council',
    input: 'Graph trace, signal summaries, and verified or explicitly simulated attribution.',
    output: 'Diagnostic advice for unattributed events, or Yield, Throughput, and Safety findings for attributed events.',
    reason: 'A verified recommendation still needs a human decision. In the demo, approval can change simulated pressure and rejection leaves the simulator unchanged.' },
];

const requirements = [
  ['Monitor continuously', 'Replay the source data in one-second updates while alert investigations run separately.'],
  ['Detect sustained anomalies', 'Show the score, provisional threshold, and alert time. Create one alert per sustained interval.'],
  ['Make evidence traceable', 'Keep the event ID across the score, Neo4j graph, and Node 4 response.'],
  ['Keep an operator in control', 'Allow only authenticated operators to start, stop, focus an alert, or decide on simulated mitigation.'],
];

export default function Story({ run }) {
  const count = run?.alerts.length || 0;
  return <div className="story">
    <section className="panel story-intro">
      <h2>Follow a reading to an operator decision</h2>
      <p>Chamber conditions can drift before a fixed alarm trips. NanoShield follows the readings,
        flags sustained changes, and puts the evidence in front of an operator. Nibedita’s console
        presents the four processing stages across separate devices.</p>
      <div className="story-actions"><a className="push-link" href="/operator">Open operator controls</a>
        <a href="/display/telemetry">Watch the telemetry</a></div>
    </section>

    <section className="panel"><h2>What we implemented</h2>
      <dl className="requirements">{requirements.map(([name, text]) =>
        <div key={name}><dt>{name}</dt><dd>{text}</dd></div>)}</dl>
    </section>

    <section aria-labelledby="nodes-title">
      <h2 id="nodes-title">Four processing nodes</h2>
      <div className="node-cards">{nodes.map(node => <article className="panel node-card" key={node.number}>
        <header className="node-header"><span className="node-number">Node {node.number}</span><span>{node.owner}</span></header>
        <h3>{node.title}</h3>
        <dl><dt>Receives</dt><dd>{node.input}</dd><dt>Delivers</dt><dd>{node.output}</dd></dl>
        <p>{node.reason}</p><a href={node.href}>Open {node.title.toLowerCase()} view</a>
      </article>)}</div>
    </section>

    <section className="panel"><h2>Alert frequency and findings</h2>
      <p>The recorded Wafer 08 benchmark produced <strong>2 sustained alerts across 3,298 scores</strong>.
        That count describes one replay under the demo threshold of <strong>0.630375</strong>.
        A plant-wide incident frequency has not been established.</p>
      {run && <p>Current {run.scenario_id === 'attributed-simulation' ? 'simulation' : 'replay'}:
        {' '}{count} {count === 1 ? 'alert' : 'alerts'} across {(run.samples_played || 0).toLocaleString()} readings so far.</p>}
      <div className="incident-grid">
        <article><h3>110.77 s · Early RF turn-on</h3><p>Foreline pressure was outside the range of
          nine RF-aligned peers. Chamber pressure and reflected RF power were within range.
          Node 4 routes it for manual review and a recipe-step check.</p></article>
        <article><h3>736.77 s · Late RF restart</h3><p>All three compared signals were within the
          same-day peer ranges. A routine transition is plausible. The exact recipe phase
          and peer health remain unverified, so this alert also stays in manual review.</p></article>
      </div>
    </section>

    <section className="panel"><h2>Present the demo</h2>
      <ol className="walkthrough">
        <li>Open Operator, Telemetry, Evidence, and Council on separate devices. Start <strong>Wafer 08</strong>.</li>
        <li>At the first alert, select its timestamp on Operator. Follow the same event on Evidence and Council. Explain the pressure comparison and why the outcome is manual review.</li>
        <li>Stop that run and start <strong>Chamber drift</strong>. Show the three agent findings. Approve one simulated run to see pressure trend down, and reject in a separate run to see pressure continue rising.</li>
      </ol>
      <p>Deployment readiness still needs independently reviewed anomaly windows,
        verified recipe and OEM records, and a separate Node 1 integration. The demo uses recorded telemetry and a simulated recovery.</p>
    </section>
  </div>;
}

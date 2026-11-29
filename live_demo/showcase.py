"""The bounded reference topology for the recurring, simulated fault showcase."""

SHOWCASE = "recurring-faults"

ANCHORS = {
    "chamber": ("Etch chamber", "Chamber"),
    "recipe": ("Etch recipe", "Process run"),
    "pressure": ("Pressure sensor", "Sensor channel"),
    "rf": ("RF sensor", "Sensor channel"),
    "valve": ("Throttle valve", "Subsystem"),
    "pump": ("Vacuum pump", "Subsystem"),
    "wafer": ("Wafer run", "Wafer"),
    "baseline": ("Nominal envelope", "Peer range"),
    "history": ("Incident history", "Incident"),
    "limits": ("OEM limits", "OEM rule"),
    "resolution": ("Prior response", "Resolution"),
}

RELATIONS = (
    ("chamber", "recipe", "RUNS_RECIPE"),
    ("chamber", "pressure", "MONITORED_BY"),
    ("chamber", "rf", "MONITORED_BY"),
    ("chamber", "valve", "HAS_SUBSYSTEM"),
    ("chamber", "pump", "HAS_SUBSYSTEM"),
    ("recipe", "wafer", "PROCESSES"),
    ("recipe", "baseline", "HAS_NOMINAL_ENVELOPE"),
    ("recipe", "pressure", "TRACKS"),
    ("recipe", "rf", "TRACKS"),
    ("wafer", "pressure", "HAS_SENSOR_MEASUREMENTS"),
    ("wafer", "rf", "HAS_SENSOR_MEASUREMENTS"),
    ("pressure", "baseline", "COMPARED_TO_RANGE"),
    ("rf", "baseline", "COMPARED_TO_RANGE"),
    ("valve", "pressure", "ASSESSED_USING"),
    ("pump", "pressure", "ASSESSED_USING"),
    ("valve", "pump", "SHARES_VACUUM_PATH"),
    ("valve", "history", "HAS_INCIDENT"),
    ("valve", "limits", "GOVERNED_BY"),
    ("history", "resolution", "RESOLVED_BY"),
    ("resolution", "limits", "CONSTRAINED_BY"),
    ("resolution", "pressure", "VERIFIED_USING"),
)

EVIDENCE_STAGES = (
    ("Chamber and sensor linked", (
        ("chamber", "OBSERVED_IN"),
        ("pressure", "OBSERVED_BY"),
    )),
    ("Nominal pressure range retrieved", (
        ("baseline", "COMPARED_TO_RANGE"),
    )),
    ("Subsystem and incident history linked", (
        ("valve", "INVESTIGATES"),
        ("history", "REFERENCES_FIXTURE"),
    )),
)


def link(source, target, relationship):
    return {"source": source, "target": target, "relationship": relationship}


def anchor_id(run_id, key):
    return f"{run_id}:{key}"


def starting_graph(run_id):
    return {
        "nodes": [{"id": anchor_id(run_id, key), "label": name, "kind": kind,
                   "properties": {"source": "simulated reference topology"}}
                  for key, (name, kind) in ANCHORS.items()],
        "edges": [link(anchor_id(run_id, a), anchor_id(run_id, b), relation)
                  for a, b, relation in RELATIONS],
    }


def add_alert(graph, run_id, alert):
    event_id = alert["event_id"]
    graph["nodes"].append({
        "id": event_id, "label": f"Anomaly · {alert['alert_started_sec']:.0f} s",
        "kind": "Anomaly", "properties": {**alert, "evaluation": "Collecting evidence"},
    })
    graph["edges"].append(link(event_id, anchor_id(run_id, "wafer"), "ALERT_ON_WAFER"))


def link_evidence(graph, run_id, event_id, description, relationships):
    node = next(node for node in graph["nodes"] if node["id"] == event_id)
    node["properties"]["evaluation"] = description
    graph["edges"].extend(link(event_id, anchor_id(run_id, target), relation)
                          for target, relation in relationships)

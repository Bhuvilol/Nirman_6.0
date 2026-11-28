"""Match the Wafer 08 replay against same-day RF transitions."""
SIGNALS = ("Pressure", "ForeLinePressure", "SourceRFReflectedPower")
DEMO_WAFER = "Day_2024_07_02_Wafer_08"


def compare(event, telemetry):
    wafer, time = event["wafer_id"], event["alert_started_sec"]
    if wafer != DEMO_WAFER or time not in (110.77, 736.77):
        return None
    day = telemetry[telemetry["wafer_id"].str.startswith("Day_2024_07_02_Wafer_")]
    day = day.sort_values(["wafer_id", "time_sec"])
    rf = day["SourceRFLoadPower"]
    prior_rf = day.groupby("wafer_id")["SourceRFLoadPower"].shift()
    if time == 110.77:
        regime = "Early low-power RF turn-on"
        transitions = day[day["time_sec"].between(104, 116) & prior_rf.lt(100)
                          & rf.between(100, 200)]
    else:
        regime = "Late RF restart with Gas1Flow near 200"
        transitions = day[day["time_sec"].between(725, 750) & prior_rf.lt(100)
                          & rf.between(900, 1100) & day["Gas1Flow"].between(190, 210)
                          & day["Gas5Flow"].lt(10)]
    if transitions["wafer_id"].duplicated().any():
        raise ValueError(f"Ambiguous RF transition for {regime}")
    starts = transitions.set_index("wafer_id")["time_sec"]
    offset = time - starts.loc[wafer]
    samples = {}
    for peer, start in starts.items():
        rows = day[day["wafer_id"].eq(peer)]
        distance = (rows["time_sec"] - (start + offset)).abs()
        if distance.min() <= 0.11:
            row = rows.loc[distance.idxmin()]
            samples[peer] = {key: float(row[key]) for key in SIGNALS}
    observed = samples.pop(wafer)
    if not samples:
        raise ValueError(f"No matching peer samples for {regime}")
    return {
        "observed_regime": regime,
        "reference": "Same-day RF transition; recipe phase and peer health unverified",
        "offset_sec": round(float(offset), 3),
        "peer_count": len(samples),
        "at_alert": observed,
        "peer_samples": samples,
        "peer_ranges": {
            signal: [min(row[signal] for row in samples.values()),
                     max(row[signal] for row in samples.values())]
            for signal in SIGNALS
        },
    }

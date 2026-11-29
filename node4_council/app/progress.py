"""Bounded per-alert execution journal for the private council service."""
from collections import OrderedDict
from datetime import datetime, timezone

MAX_ALERTS = 64
journal = OrderedDict()


def record(alert_id, node, phase, **details):
    events = journal.setdefault(alert_id, [])
    journal.move_to_end(alert_id)
    events.append({"node": node, "phase": phase,
                   "timestamp": datetime.now(timezone.utc).isoformat(), **details})
    del events[:-36]
    while len(journal) > MAX_ALERTS:
        journal.popitem(last=False)


def for_alert(alert_id):
    return list(journal.get(alert_id, []))

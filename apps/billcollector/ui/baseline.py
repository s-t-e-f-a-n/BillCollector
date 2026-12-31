import json


def _get(run, key, default=None):
    try:
        return run[key]
    except (IndexError, KeyError):
        return default


def warnings(run):
    if run is None:
        return []
    try:
        value = json.loads(_get(run, "warnings_json", "[]") or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    return value if isinstance(value, list) else []


def evidence(run):
    if run is None or not _get(run, "baseline_evidence_json"):
        return None
    try:
        value = json.loads(_get(run, "baseline_evidence_json"))
    except (TypeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _has_date_order_observation(document):
    if not isinstance(document, dict):
        return False
    observation = document.get("date_order")
    return isinstance(observation, dict) and bool(observation)


def note(run):
    active = warnings(run)
    if active:
        return ", ".join(active)
    document = evidence(run)
    if document is not None and document.get("evaluated") is False:
        if _has_date_order_observation(document):
            return "Phase 1 baseline not evaluated"
        return "baseline not evaluated"
    return ""


def status(run):
    active = warnings(run)
    if "stale" in active:
        return "stale", "deep-orange"
    if active:
        return ", ".join(active), "orange"
    document = evidence(run)
    if (document is not None and document.get("evaluated") is False
            and not _has_date_order_observation(document)):
        return "baseline not evaluated", "grey"
    if run is not None and _get(run, "collection_outcome") == "duplicates_only":
        return "duplicates_only", "green"
    return None, None

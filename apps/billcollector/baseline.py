import hashlib
import json
import unicodedata
from datetime import date, datetime, timedelta

DATE_ORDER_WARNING = "date_order_warning"
WARNING_ORDER = ("drift_warning", "redesign_warning", "stale", DATE_ORDER_WARNING)
_DATE_ORDER_OUTCOMES = frozenset({"new_documents", "duplicates_only", "proved_empty"})
_READ_STRUCTURES = """elements => elements.map((element, index) => {
    const parent = element.parentElement;
    const siblings = parent
        ? Array.from(parent.children).filter(node => node.tagName === element.tagName)
        : [];
    const style = getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return {
        index,
        visible: style.display !== 'none' && style.visibility !== 'hidden'
            && rect.width > 0 && rect.height > 0,
        structure: {
            tag: element.tagName,
            parent: parent ? parent.tagName : null,
            sibling: siblings.indexOf(element),
            classes: Array.from(element.classList).sort(),
            children: Array.from(element.children).map(child => child.tagName),
        },
    };
})"""
ACCEPT_FIELDS = {
    "drift_warning": ("last_candidate_count", "row_list_digest"),
    "redesign_warning": ("last_dom_fingerprint",),
    "stale": ("last_new_doc_at",),
    DATE_ORDER_WARNING: ("date_order_pattern_json",),
}
ACCEPT_EVIDENCE_FIELDS = {
    "drift_warning": {
        "last_candidate_count": "candidate_count",
        "row_list_digest": "row_list_digest",
    },
    "redesign_warning": {"last_dom_fingerprint": "dom_fingerprint"},
    DATE_ORDER_WARNING: {"date_order_pattern_json": "date_order"},
}


def normalize_label(value):
    return " ".join(unicodedata.normalize("NFC", str(value or "")).split())


def row_list_digest(labels, limit=20):
    normalized = sorted(normalize_label(label) for label in list(labels)[:limit])
    payload = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def dom_fingerprint(rows):
    signatures = []
    for row in rows:
        signatures.append({
            "tag": row["tag"],
            "parent": row["parent"],
            "sibling": row["sibling"],
            "classes": sorted(row.get("classes") or ()),
            "children": list(row.get("children") or ()),
        })
    payload = json.dumps(signatures, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def capture(locator, labels):
    labels = list(labels)
    rows = locator.evaluate_all(_READ_STRUCTURES, None)
    if len(rows) != len(labels):
        raise ValueError("baseline labels do not align with offered elements")
    if any(not isinstance(row, dict) or "structure" not in row for row in rows):
        return {
            "candidate_count": len(rows),
            "dom_fingerprint": None,
            "row_list_digest": row_list_digest(labels),
            "_structures": [],
            "_labels": labels,
            "supported": False,
        }
    visible = [row for row in rows if row["visible"]]
    structures = [row["structure"] for row in visible]
    ordered_labels = [labels[row["index"]] for row in visible]
    return {
        "candidate_count": len(visible),
        "dom_fingerprint": dom_fingerprint(structures),
        "row_list_digest": row_list_digest(ordered_labels),
        "_structures": structures,
        "_labels": ordered_labels,
    }


def combine(snapshots):
    labels = [
        label
        for snapshot in snapshots
        for label in snapshot["_labels"]
    ]
    if any(not snapshot.get("supported", True) for snapshot in snapshots):
        return {
            "candidate_count": sum(snapshot["candidate_count"] for snapshot in snapshots),
            "dom_fingerprint": None,
            "row_list_digest": row_list_digest(labels),
            "supported": False,
        }
    structures = [
        structure
        for snapshot in snapshots
        for structure in snapshot["_structures"]
    ]
    return {
        "candidate_count": sum(snapshot["candidate_count"] for snapshot in snapshots),
        "dom_fingerprint": dom_fingerprint(structures),
        "row_list_digest": row_list_digest(labels),
    }


def public_evidence(snapshot):
    evidence = {
        "candidate_count": snapshot["candidate_count"],
        "dom_fingerprint": snapshot["dom_fingerprint"],
        "row_list_digest": snapshot["row_list_digest"],
    }
    if not snapshot.get("supported", True):
        evidence["supported"] = False
    return evidence


def evidence_document(snapshots):
    snapshots = list(snapshots)
    if len(snapshots) == 1 and snapshots[0].get("supported", True):
        return {"evaluated": True, "snapshots": snapshots}
    if len(snapshots) == 1:
        reason = "unsupported_evidence"
    else:
        reason = "no_bounded_collection" if not snapshots else "multiple_bounded_actions"
    return {"evaluated": False, "reason": reason, "snapshots": snapshots}


def _timestamp(value):
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def evaluate_baseline(task, evidence, now):
    if not evidence:
        return []
    if not hasattr(task, "get"):
        task = {key: task[key] for key in task.keys()}
    warnings = []
    candidate_reference = task.get("last_candidate_count")
    digest_reference = task.get("row_list_digest")
    if ((candidate_reference is not None and evidence["candidate_count"] > candidate_reference)
            or (digest_reference is not None
                and evidence["row_list_digest"] != digest_reference)):
        warnings.append("drift_warning")
    fingerprint_reference = task.get("last_dom_fingerprint")
    if (fingerprint_reference is not None
            and evidence["dom_fingerprint"] != fingerprint_reference):
        warnings.append("redesign_warning")
    threshold = task.get("stale_after_days")
    last_new_doc_at = task.get("last_new_doc_at")
    if threshold not in (None, 0) and last_new_doc_at:
        age = _timestamp(now) - _timestamp(last_new_doc_at)
        if age > timedelta(days=threshold):
            warnings.append("stale")
    return [warning for warning in WARNING_ORDER if warning in warnings]


def valid_order_pattern(pattern):
    if not isinstance(pattern, dict):
        return False
    if pattern.get("direction") not in {"asc", "desc", "mixed"}:
        return False
    anomalies = pattern.get("anomalies")
    if not isinstance(anomalies, list) or any(
            not isinstance(item, str) for item in anomalies):
        return False
    window = pattern.get("window")
    if window is None:
        return True
    if not isinstance(window, (list, tuple)) or len(window) != 2 or any(
            not isinstance(value, str) for value in window):
        return False
    try:
        start = date.fromisoformat(window[0])
        end = date.fromisoformat(window[1])
    except (TypeError, ValueError):
        return False
    return start <= end


def evaluate_date_order(
        stored_pattern: dict | None, observation: dict | None, outcome: str
) -> tuple[list[str], dict | None]:
    if outcome not in _DATE_ORDER_OUTCOMES or not observation:
        return [], None
    if not valid_order_pattern(observation):
        return [], None
    if stored_pattern is not None and not valid_order_pattern(stored_pattern):
        stored_pattern = None
    if stored_pattern is None:
        return [], observation
    from .documents import compare_order_pattern
    if compare_order_pattern(stored_pattern, observation):
        return [DATE_ORDER_WARNING], None
    return [], observation


def advancement(outcome, evidence, warnings, ended_at):
    if outcome != "new_documents":
        return {}
    fields = {"last_new_doc_at": ended_at}
    if not warnings and evidence:
        fields.update({
            "last_candidate_count": evidence["candidate_count"],
            "last_dom_fingerprint": evidence["dom_fingerprint"],
            "row_list_digest": evidence["row_list_digest"],
        })
    return fields


def accepted_fields(warning, evidence, accepted_at):
    if warning not in ACCEPT_FIELDS:
        raise ValueError(f"unknown baseline warning: {warning}")
    if warning == "stale":
        return {"last_new_doc_at": accepted_at}
    return {
        field: evidence[evidence_field]
        for field, evidence_field in ACCEPT_EVIDENCE_FIELDS[warning].items()
    }

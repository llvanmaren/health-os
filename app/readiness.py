"""Pure normalization and read model for manual readiness revisions."""
from datetime import date

READINESS_FIELDS = (
    "sleep_quality", "energy", "soreness", "hunger", "stress", "pain_status",
    "available_time_minutes", "intent",
)
SCALE_FIELDS = ("sleep_quality", "energy", "soreness", "hunger", "stress")
PAIN_STATUSES = ("none", "present")
INTENTS = ("train", "rest", "unsure")
SOURCES = ("user_manual",)
PROVENANCE = "User-entered readiness check-in revisions; missing is unknown, not zero."
REQUEST_ID_PATTERN = r"^[A-Za-z0-9._-]{8,200}$"


def _int(value, low, high):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if low <= value <= high else None


def row_to_readiness(row):
    if row is None:
        return None
    data = dict(row)
    try:
        signal_date = date.fromisoformat(str(data.get("date") or "")).isoformat()
    except ValueError:
        return None
    pain = data.get("pain_status") if data.get("pain_status") in PAIN_STATUSES else None
    source = data.get("source") if data.get("source") in SOURCES else None
    return {
        "revision_id": data.get("id"), "request_id": data.get("request_id"), "date": signal_date,
        **{field: _int(data.get(field), 1, 5) for field in SCALE_FIELDS},
        "pain_status": pain,
        "pain_note": str(data.get("pain_note") or "").strip()[:500] if pain == "present" else "",
        "available_time_minutes": _int(data.get("available_time_minutes"), 0, 600),
        "intent": data.get("intent") if data.get("intent") in INTENTS else None,
        "source": source, "created_at": data.get("created_at"),
    }


def build_readiness_view(value, *, as_of):
    known = [field for field in READINESS_FIELDS if value is not None and value.get(field) is not None]
    signal_date = value["date"] if value else None
    freshness = "unknown" if signal_date is None else ("current" if signal_date == str(as_of) else "stale")
    return {
        "readiness": value,
        "known": known,
        "unknown": [field for field in READINESS_FIELDS if field not in known],
        "freshness": {"status": freshness, "signal_date": signal_date, "as_of": str(as_of)},
        "provenance": {
            "revision_id": value["revision_id"] if value else None,
            "date": signal_date, "created_at": value["created_at"] if value else None,
            "source": value["source"] if value else None, "summary": PROVENANCE,
        },
    }


def context_readiness_summary(view):
    value = view["readiness"]
    return {
        "revision_id": view["provenance"]["revision_id"],
        "date": view["provenance"]["date"],
        "source": view["provenance"]["source"],
        "known": list(view["known"]), "unknown": list(view["unknown"]),
        "freshness": dict(view["freshness"]),
        "values": None if value is None else {field: value.get(field) for field in READINESS_FIELDS},
        "provenance": PROVENANCE,
    }

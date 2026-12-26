"""Decode model output without trusting its evidence identifiers or timestamps."""
import json
import re
from datetime import timezone

from pydantic import ValidationError

from backend.chat_models import ResearchItem, ResearchReport

LABELS = {
    "cs": {"event": "Událost", "outcome": "Výsledek", "conflict": "Rozpor",
           "inference": "Úsudek", "partial": "Rekonstrukce je neúplná. Další závěry nelze doložit."},
    "en": {"event": "Event", "outcome": "Outcome", "conflict": "Conflict",
           "inference": "Inference", "partial": "Incomplete reconstruction. Further claims lack evidence."},
}
ORDER = ("event", "outcome", "conflict", "inference")
MAX_ANSWER = 9_800


def _item(raw, evidence):
    if not isinstance(raw, dict) or not isinstance(raw.get("text"), str):
        return None
    ids = raw.get("evidence_ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 8:
        return None
    if not all(isinstance(key, str) and key in evidence for key in ids):
        return None
    text = " ".join(raw["text"].split())
    if not text or re.search(r"\[\s*(?:[Ee]\s*)?\d", text) or "\x00" in text:
        return None
    anchor = evidence[ids[0]]
    try:
        return ResearchItem(kind=raw.get("kind"), text=text,
                            evidence_ids=list(dict.fromkeys(ids)),
                            author=anchor.author, timestamp=anchor.timestamp)
    except ValidationError:
        return None


def _order(item, evidence):
    timestamp = item.timestamp
    if timestamp and timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    if timestamp:
        timestamp = timestamp.astimezone(timezone.utc)
    chronological = (ORDER.index(item.kind), timestamp is None, timestamp)
    if not timestamp or item.kind != "event":
        return chronological
    source = evidence[item.evidence_ids[0]]
    order = source.message_order
    return (
        *chronological, source.source_type, source.conversation_id or source.channel_id or "",
        order is None, order, source.source_message_ids[0] if order is not None else "",
    )


def _line(item, language):
    refs = " ".join(f"[{key}]" for key in item.evidence_ids)
    date = item.timestamp.isoformat() if item.timestamp else ""
    return f"{LABELS[language][item.kind]} {date} — {item.text} {refs}"


def parse_report(text, registry):
    evidence = {r.evidence_id: r.source for r in registry.records}
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError, TypeError):
        raw = None
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
        return ResearchReport(incomplete=True), True
    language = "en" if raw.get("language") == "en" else "cs"
    valid = []
    invalid = len(raw["items"]) > 32
    length = 0
    for value in raw["items"][:32]:
        item = _item(value, evidence)
        if item is None:
            invalid = True
            continue
        length += len(_line(item, language)) + 1
        if length > MAX_ANSWER:
            invalid = True
            break
        valid.append(item)
    return ResearchReport(
        language=language, items=sorted(valid, key=lambda item: _order(item, evidence)),
        incomplete=invalid or not valid or raw.get("incomplete") is not False,
    ), invalid


def report_text(report):
    lines = [_line(item, report.language) for item in report.items]
    if report.incomplete:
        lines.append(LABELS[report.language]["partial"])
    return "\n".join(lines)

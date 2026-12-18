"""Evaluate a verifier's verdict against a job step. Pure: no I/O.

The vision model only *reads*; every pass/fail decision is made here in plain Python, so it is
deterministic and unit-tested. A lite model's mistakes become clear failure reasons instead of
silent passes.
"""

import re

from core.job_types import FIELD_LABELS

MIN_CONFIDENCE = 0.6
_DASHES = str.maketrans({"–": "-", "—": "-", "‐": "-", "‑": "-", "_": "-"})
# Characters vision models commonly confuse with digits, applied only after the first digit.
_DIGIT_LOOKALIKES = str.maketrans(
    {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "|": "1", "Z": "2", "S": "5", "B": "8"}
)


def normalize(field: str, value) -> str | None:
    if value is None:
        return None
    v = str(value).strip().upper().translate(_DASHES)
    if field == "reading":
        m = re.search(r"\d+(?:[.,]\d+)?", v)
        return m.group(0).replace(",", ".") if m else None
    v = re.sub(r"\s+", "", v)
    first_digit = next((i for i, ch in enumerate(v) if ch.isdigit()), None)
    if first_digit is not None:
        v = v[:first_digit] + v[first_digit:].translate(_DIGIT_LOOKALIKES)
    return v or None


def label(field: str) -> str:
    return FIELD_LABELS.get(field, field.replace("_", " "))


def evaluate(step: dict, verdict: dict, job_code: str, previous: dict) -> tuple[bool, list[str], dict]:
    """Return (ok, reasons, normalized_fields).

    `previous` maps earlier step keys to their accepted fields, e.g. {"serial_plate": {"serial": ...}}.
    """
    reasons: list[str] = []
    if verdict.get("shows_subject") is False:
        reasons.append(f"This doesn't look like a photo of the {step['label'].lower()}.")
    if not verdict.get("legible", True):
        reasons.append("The photo is too blurry, dark or cropped to read.")

    raw = verdict.get("fields") or {}
    fields: dict[str, str] = {}
    for name, pattern in step.get("fields", {}).items():
        value = normalize(name, raw.get(name))
        if not value:
            reasons.append(f"Couldn't read the {label(name)}.")
        elif not re.fullmatch(pattern, value):
            reasons.append(f"The {label(name)} '{value}' doesn't look right.")
        else:
            fields[name] = value

    if step.get("require_signature") and not verdict.get("signature_present"):
        reasons.append("No handwritten signature found.")
    if step.get("require_stamp") and not verdict.get("stamp_present"):
        reasons.append("No stamp found.")

    for name, source in step.get("cross_checks", []):
        if name not in fields:
            continue  # already reported as unreadable
        expected = _resolve(source, job_code, previous)
        if expected is not None and fields[name] != expected:
            where = "the job" if source == "job.code" else f"step '{source.split('.')[0].replace('_', ' ')}'"
            reasons.append(f"The {label(name)} here ({fields[name]}) doesn't match {where} ({expected}).")

    confidence = verdict.get("confidence")
    if not reasons and isinstance(confidence, int | float) and confidence < MIN_CONFIDENCE:
        reasons.append("The check wasn't confident enough. Please retake the photo more clearly.")

    return not reasons, reasons, fields


def _resolve(source: str, job_code: str, previous: dict) -> str | None:
    if source == "job.code":
        return normalize("job_no", job_code)
    step_key, _, field = source.partition(".")
    return (previous.get(step_key) or {}).get(field)

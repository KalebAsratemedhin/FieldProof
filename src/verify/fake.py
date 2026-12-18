"""Fake verifier for Phase 2 and tests: no network, deterministic, steerable by the photo caption.

With no caption every photo passes, and the values it "reads" are derived from the job code, so
cross-checks between steps line up. Caption words steer failures for demos and tests:
    blurry          -> legible = false
    wrong           -> the photo doesn't show what the step asked for
    nosign          -> signature missing
    nostamp         -> stamp missing
    lowconf         -> confidence 0.3
    serial=SN-1234  -> override any field the step reads
"""

import hashlib


def _num(code: str, salt: str, digits: int) -> str:
    h = int(hashlib.sha256(f"{salt}:{code}".encode()).hexdigest(), 16)
    return str(h % (9 * 10 ** (digits - 1)) + 10 ** (digits - 1))


def expected_fields(job_code: str) -> dict:
    return {
        "serial": f"SN-{_num(job_code, 'serial', 5)}",
        "meter_id": f"MTR-{_num(job_code, 'meter', 5)}",
        "reading": f"{_num(job_code, 'reading', 4)}.{_num(job_code, 'dec', 1)}",
        "job_no": job_code,
        "asset_id": f"AST-{_num(job_code, 'asset', 5)}",
    }


def verify(step: dict, job_code: str, caption: str | None) -> dict:
    words = (caption or "").lower().split()
    base = expected_fields(job_code)
    fields = {name: base.get(name, "UNKNOWN") for name in step.get("fields", {})}
    for word in (caption or "").split():
        if "=" in word:
            k, _, v = word.partition("=")
            if k.lower() in fields:
                fields[k.lower()] = v
    return {
        "fields": fields,
        "shows_subject": "wrong" not in words,
        "legible": "blurry" not in words,
        "signature_present": "nosign" not in words,
        "stamp_present": "nostamp" not in words,
        "confidence": 0.3 if "lowconf" in words else 0.95,
        "issues": [],
        "_model": "fake",
    }

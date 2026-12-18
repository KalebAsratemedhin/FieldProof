"""Replay real Gemini responses (tests/fixtures/gemini/*.json, made by scripts/record_gemini.py)
through the parser and the rules, so prompt/schema/rule changes are checked against what the model
actually returns, without network calls."""

import json
from pathlib import Path

import pytest

from core import job_types, rules
from verify import gemini

RECORDED = Path(__file__).resolve().parents[1] / "fixtures" / "gemini"
STEPS = job_types.get("meter_install")["steps"]
GOOD_PREVIOUS = {"serial_plate": {"serial": "SN-88421"}, "meter": {"meter_id": "MTR-55310", "reading": "04521.7"}}


def judge(name: str, previous=None):
    record = json.loads((RECORDED / f"{name}.json").read_text())
    verdict = gemini.parse_response(record["response"])
    return rules.evaluate(STEPS[record["step"]], verdict, "JOB-1042", previous or {})


def test_full_job_passes_on_real_responses():
    previous = {}
    for name in ("plate", "meter", "form_signed"):
        ok, reasons, fields = judge(name, previous)
        assert ok, (name, reasons)
        previous[STEPS[len(previous)]["key"]] = fields
    assert previous == {
        "serial_plate": {"serial": "SN-88421"},
        "meter": {"meter_id": "MTR-55310", "reading": "04521.7"},
        "completion_form": {"job_no": "JOB-1042", "serial": "SN-88421", "meter_id": "MTR-55310"},
    }


def test_blurry_plate_is_rejected_not_hallucinated():
    ok, reasons, fields = judge("plate_blurry")
    assert not ok
    assert "serial" not in fields
    assert any("blurry" in r for r in reasons)


def test_unsigned_form_is_rejected():
    ok, reasons, _ = judge("form_unsigned", GOOD_PREVIOUS)
    assert not ok
    assert "No handwritten signature found." in reasons and "No stamp found." in reasons


def test_transposed_serial_is_caught_by_cross_check():
    ok, reasons, _ = judge("form_wrong_serial", GOOD_PREVIOUS)
    assert not ok
    assert reasons == ["The serial number here (SN-88412) doesn't match step 'serial plate' (SN-88421)."]


@pytest.mark.parametrize("path", sorted(RECORDED.glob("*.json")), ids=lambda p: p.stem)
def test_every_recording_parses(path):
    record = json.loads(path.read_text())
    verdict = gemini.parse_response(record["response"])
    assert {"image_quality", "legible", "fields", "signature_present", "stamp_present"} <= set(verdict)

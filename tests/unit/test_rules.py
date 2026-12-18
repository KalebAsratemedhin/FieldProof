import pytest

from core import job_types, rules

STEPS = {s["key"]: s for s in job_types.get("meter_install")["steps"]}
PLATE, METER, FORM = STEPS["serial_plate"], STEPS["meter"], STEPS["completion_form"]


@pytest.mark.parametrize(
    ("field", "raw", "expected"),
    [
        ("serial", " sn-88421 ", "SN-88421"),
        ("serial", "SN 884 21", "SN-88421".replace("-", "")),  # spaces removed, dash absent stays absent
        ("serial", "SN–88O21", "SN-88021"),  # en dash + letter O after the first digit
        ("meter_id", "MTR-5531O", "MTR-55310"),
        ("job_no", "job-1042", "JOB-1042"),
        ("reading", "004521.7 kWh", "004521.7"),
        ("reading", "4521,7", "4521.7"),
        ("reading", "n/a", None),
        ("serial", None, None),
    ],
)
def test_normalize(field, raw, expected):
    assert rules.normalize(field, raw) == expected


def verdict(**fields):
    return {
        "fields": fields,
        "legible": True,
        "signature_present": True,
        "stamp_present": True,
        "confidence": 0.9,
    }


def test_plate_passes():
    ok, reasons, fields = rules.evaluate(PLATE, verdict(serial="SN-88421"), "JOB-1042", {})
    assert ok and reasons == [] and fields == {"serial": "SN-88421"}


def test_missing_and_malformed_fields():
    ok, reasons, _ = rules.evaluate(METER, verdict(meter_id="", reading="12"), "JOB-1", {})
    assert not ok and reasons == ["Couldn't read the meter ID."]
    ok, reasons, _ = rules.evaluate(PLATE, verdict(serial="XYZ"), "JOB-1", {})
    assert not ok and "doesn't look right" in reasons[0]


def test_illegible_photo():
    v = verdict(serial="SN-88421") | {"legible": False}
    ok, reasons, _ = rules.evaluate(PLATE, v, "JOB-1", {})
    assert not ok and "blurry" in reasons[0]


def test_form_cross_checks_and_signature():
    previous = {"serial_plate": {"serial": "SN-88421"}, "meter": {"meter_id": "MTR-55310"}}
    good = verdict(job_no="JOB-1042", serial="SN-88421", meter_id="MTR-55310")
    assert rules.evaluate(FORM, good, "JOB-1042", previous)[0]

    bad = verdict(job_no="JOB-1043", serial="SN-88412", meter_id="MTR-55310") | {"stamp_present": False}
    ok, reasons, _ = rules.evaluate(FORM, bad, "JOB-1042", previous)
    assert not ok
    assert any("job number here (JOB-1043) doesn't match the job (JOB-1042)" in r for r in reasons)
    assert any("serial number here (SN-88412) doesn't match step 'serial plate' (SN-88421)" in r for r in reasons)
    assert "No stamp found." in reasons


def test_ocr_lookalikes_still_match():
    previous = {"serial_plate": {"serial": "SN-88021"}, "meter": {"meter_id": "MTR-55310"}}
    v = verdict(job_no="JOB-1O42", serial="SN-88O21", meter_id="MTR-5531O")
    assert rules.evaluate(FORM, v, "JOB-1042", previous)[0]


def test_low_confidence_fails_only_when_otherwise_ok():
    v = verdict(serial="SN-88421") | {"confidence": 0.3}
    ok, reasons, _ = rules.evaluate(PLATE, v, "JOB-1", {})
    assert not ok and "confident" in reasons[0]

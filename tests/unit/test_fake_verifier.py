from core import job_types
from verify import fake

FORM = job_types.get("meter_install")["steps"][2]


def test_deterministic_per_job():
    assert fake.expected_fields("JOB-1") == fake.expected_fields("JOB-1")
    assert fake.expected_fields("JOB-1")["serial"] != fake.expected_fields("JOB-2")["serial"]


def test_returns_only_step_fields():
    v = fake.verify(FORM, "JOB-1", None)
    assert set(v["fields"]) == {"job_no", "serial", "meter_id"}
    assert v["signature_present"] and v["stamp_present"] and v["legible"]


def test_caption_directives():
    v = fake.verify(FORM, "JOB-1", "nosign nostamp blurry lowconf serial=SN-1")
    assert not v["signature_present"] and not v["stamp_present"] and not v["legible"]
    assert v["confidence"] < 0.5 and v["fields"]["serial"] == "SN-1"

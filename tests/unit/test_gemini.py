import base64
import json

import pytest

from core import job_types
from verify import gemini

PLATE, METER, FORM = job_types.get("meter_install")["steps"]


def test_request_has_image_step_prompt_and_schema():
    req = gemini.build_request(b"\xff\xd8img", "image/jpeg", FORM)
    parts = req["contents"][0]["parts"]
    assert parts[0]["inline_data"] == {"mime_type": "image/jpeg", "data": base64.b64encode(b"\xff\xd8img").decode()}
    prompt = parts[1]["text"]
    assert "signed & stamped completion form" in prompt
    assert "- job_no: the job number written on the form" in prompt
    cfg = req["generationConfig"]
    assert cfg["temperature"] == 0 and cfg["responseMimeType"] == "application/json"
    assert cfg["responseSchema"]["properties"]["fields"]["required"] == ["job_no", "serial", "meter_id"]


def test_schema_fields_follow_the_step():
    assert gemini.schema_for(PLATE)["properties"]["fields"]["required"] == ["serial"]
    assert gemini.schema_for(METER)["properties"]["fields"]["required"] == ["meter_id", "reading"]


def test_parse_response_ok():
    verdict = {"fields": {"meter_id": "MTR-1"}, "legible": True}
    data = {
        "candidates": [{"content": {"parts": [{"text": json.dumps(verdict)}]}}],
        "usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 80},
    }
    out = gemini.parse_response(data)
    assert out["fields"] == {"meter_id": "MTR-1"}
    assert out["_usage"] == {"prompt_tokens": 300, "output_tokens": 80}


def test_parse_response_blocked_is_not_retryable():
    with pytest.raises(gemini.GeminiError, match="SAFETY") as e:
        gemini.parse_response({"promptFeedback": {"blockReason": "SAFETY"}})
    assert not e.value.retryable


def test_parse_response_invalid_json():
    with pytest.raises(gemini.GeminiError, match="invalid JSON"):
        gemini.parse_response({"candidates": [{"content": {"parts": [{"text": "not json"}]}}]})


@pytest.mark.parametrize(("status", "retryable"), [(0, True), (429, True), (503, True), (400, False), (422, False)])
def test_retryability(status, retryable):
    assert gemini.GeminiError("x", status).retryable is retryable


def test_daily_quota_is_not_retried_but_per_minute_is():
    from verify.gemini import GeminiError

    daily = GeminiError("gemini 429: Quota exceeded ... Generate content requests per day limit exceeded", 429)
    minute = GeminiError("gemini 429: Quota exceeded ... requests per minute", 429)
    assert daily.daily_quota and not daily.retryable
    assert minute.retryable and not minute.daily_quota

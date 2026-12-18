"""Gemini vision over plain REST, with a prompt and JSON schema built from each job step.

The model only *reads* the photo and reports what it sees; pass/fail is decided in core/rules.py.
Request building and response parsing are pure (unit-tested against recorded responses).
"""

import base64
import json

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

BASE_PROMPT = """You are checking a photo submitted by a field technician as proof of work.
Report only what is actually visible. Never guess or invent characters you cannot read:
if a field is not visible or not readable, return an empty string for it.

This photo should show: {label}.

First judge the image, before reading anything:
- image_quality: one sentence on sharpness, focus, lighting and framing.
- shows_subject: true only if the photo really shows {label}. False if it shows something else,
  a photo of a screen, or too little of it to tell.
- legible: true only if the subject is clearly visible and, when fields are listed below, every
  character of them is in sharp focus and unambiguous. If the photo is blurry, out of focus, dark
  or cropped, set legible to false and return empty strings for any field you cannot read with
  certainty. Do not reconstruct blurred text from context or from the examples below.

Then read these fields, copying values character by character:
{fields}

Also report:
- signature_present: true only if there is a handwritten ink signature. A typed name, an empty
  line or a printed "Signature:" label is NOT a signature.
- stamp_present: true only if there is an inked or embossed stamp/seal impression. A printed logo
  or letterhead is NOT a stamp.
- a one-sentence reason for each of signature and stamp.
- confidence: 0.0-1.0, your overall confidence in what you report.
- issues: anything that makes this photo unsuitable as proof (wrong subject, glare, partial view...)."""


class GeminiError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status

    @property
    def retryable(self) -> bool:
        if self.daily_quota:
            return False  # won't clear for hours: escalate to manual review now
        return self.status in (0, 408, 429) or self.status >= 500  # 0 = network failure

    @property
    def daily_quota(self) -> bool:
        return self.status == 429 and "per day" in str(self).lower()


def schema_for(step: dict) -> dict:
    names = list(step.get("fields", {}))
    schema = {
        "type": "OBJECT",
        "properties": {
            "image_quality": {"type": "STRING"},
            "shows_subject": {"type": "BOOLEAN"},
            "legible": {"type": "BOOLEAN"},
            "fields": {
                "type": "OBJECT",
                "properties": {n: {"type": "STRING"} for n in names},
                "required": names,
                "propertyOrdering": names,
            },
            "signature_present": {"type": "BOOLEAN"},
            "signature_reason": {"type": "STRING"},
            "stamp_present": {"type": "BOOLEAN"},
            "stamp_reason": {"type": "STRING"},
            "confidence": {"type": "NUMBER"},
            "issues": {"type": "ARRAY", "items": {"type": "STRING"}},
        },
        "required": [
            "image_quality",
            "shows_subject",
            "legible",
            "fields",
            "signature_present",
            "signature_reason",
            "stamp_present",
            "stamp_reason",
            "confidence",
            "issues",
        ],
        "propertyOrdering": [
            "image_quality",
            "shows_subject",
            "legible",
            "fields",
            "signature_present",
            "signature_reason",
            "stamp_present",
            "stamp_reason",
            "confidence",
            "issues",
        ],
    }
    if not names:  # Gemini rejects an OBJECT with no properties: drop "fields" for photo-only steps
        del schema["properties"]["fields"]
        schema["required"].remove("fields")
        schema["propertyOrdering"].remove("fields")
    return schema


def prompt_for(step: dict) -> str:
    hints = step.get("hints", {})
    lines = [f"- {name}: {hints.get(name, name.replace('_', ' '))}" for name in step.get("fields", {})]
    fields = "\n".join(lines) or "- (none: this step only needs a clear photo of the subject)"
    return BASE_PROMPT.format(label=step.get("subject") or step["label"].lower(), fields=fields)


def build_request(image: bytes, mime_type: str, step: dict) -> dict:
    return {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"inline_data": {"mime_type": mime_type, "data": base64.b64encode(image).decode()}},
                    {"text": prompt_for(step)},
                ],
            }
        ],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseSchema": schema_for(step),
        },
    }


def parse_response(data: dict) -> dict:
    candidates = data.get("candidates") or []
    if not candidates:
        reason = (data.get("promptFeedback") or {}).get("blockReason", "no candidates")
        raise GeminiError(f"gemini returned no result: {reason}", status=422)
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts)
    if not text:
        raise GeminiError(f"gemini empty response: {candidates[0].get('finishReason')}", status=422)
    try:
        verdict = json.loads(text)
    except ValueError as e:
        raise GeminiError(f"gemini returned invalid JSON: {text[:200]}", status=422) from e
    usage = data.get("usageMetadata") or {}
    verdict["_usage"] = {
        "prompt_tokens": usage.get("promptTokenCount"),
        "output_tokens": usage.get("candidatesTokenCount"),
    }
    return verdict


async def verify(api_key: str, model: str, image: bytes, mime_type: str, step: dict) -> dict:
    import time

    from infra.http import post_json

    started = time.time()
    try:
        status, data = await post_json(
            ENDPOINT.format(model=model),
            build_request(image, mime_type, step),
            headers={"x-goog-api-key": api_key},
        )
    except Exception as e:  # network failure: retryable
        raise GeminiError(f"gemini request failed: {e}", status=0) from e
    if status != 200:
        message = (data.get("error") or {}).get("message", str(data)[:200])
        raise GeminiError(f"gemini {status}: {message}", status)
    verdict = parse_response(data)
    verdict["_latency_ms"] = int((time.time() - started) * 1000)
    verdict["_model"] = model
    return verdict

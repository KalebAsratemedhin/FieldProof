"""Call the real Gemini API on each fixture photo and save the raw responses for offline tests.

Usage: uv run python scripts/record_gemini.py [fixture.jpg ...]   (default: all)
Reads GEMINI_API_KEY (and optional GEMINI_MODEL) from the environment or .dev.vars.
Re-run after changing prompts/schemas in src/verify/gemini.py or src/core/job_types.py.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from core import job_types  # noqa: E402
from verify import gemini  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
CASES = {  # fixture photo -> step index of meter_install
    "plate.jpg": 0,
    "plate_blurry.jpg": 0,
    "meter.jpg": 1,
    "form_signed.jpg": 2,
    "form_unsigned.jpg": 2,
    "form_wrong_serial.jpg": 2,
}


def load_vars() -> dict:
    values = {}
    path = ROOT / ".dev.vars"
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip('"')
    values.update({k: v for k, v in os.environ.items() if k.startswith("GEMINI_")})
    return values


def main() -> None:
    v = load_vars()
    model = v.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
    steps = job_types.get("meter_install")["steps"]
    out_dir = FIXTURES / "gemini"
    out_dir.mkdir(exist_ok=True)
    only = set(sys.argv[1:])
    for name, step_idx in CASES.items():
        if only and name not in only:
            continue
        body = gemini.build_request((FIXTURES / name).read_bytes(), "image/jpeg", steps[step_idx])
        req = urllib.request.Request(
            gemini.ENDPOINT.format(model=model),
            data=json.dumps(body).encode(),
            headers={"content-type": "application/json", "x-goog-api-key": v["GEMINI_API_KEY"]},
        )
        started = time.time()
        try:
            data = json.load(urllib.request.urlopen(req, timeout=60))
        except urllib.error.HTTPError as e:
            sys.exit(f"{name}: HTTP {e.code} {e.read()[:300]!r}")
        record = {"model": model, "step": step_idx, "latency_ms": int((time.time() - started) * 1000), "response": data}
        (out_dir / f"{Path(name).stem}.json").write_text(json.dumps(record, indent=2))
        verdict = gemini.parse_response(data)
        keys = ("image_quality", "legible", "fields", "signature_present", "stamp_present", "confidence")
        print(f"{name:24} {record['latency_ms']:5} ms  {json.dumps({k: verdict.get(k) for k in keys})}")
        time.sleep(5)  # free tier allows only a few requests per minute


if __name__ == "__main__":
    main()

"""Job type definitions: which photos a job needs, what to read from each, and how to cross-check.

Adding a workflow means adding an entry here; no code changes elsewhere.

`aliases` are what a manager types after /newjob to pick the type. `subject` (optional) is what
the vision model is told the photo should show, when the label alone is too terse.

`hints` tell the vision model what each field looks like. Field patterns are checked after
normalization (see core/rules.py). A cross-check compares a field of the current step with
`job.code` or with `<earlier_step_key>.<field>`.
"""

METER_INSTALL = {
    "key": "meter_install",
    "name": "Meter installation",
    "short": "Install",
    "aliases": ["install", "meter", "installation"],
    "steps": [
        {
            "key": "serial_plate",
            "label": "Equipment serial plate",
            "prompt": "Send a clear photo of the equipment serial plate.",
            "fields": {"serial": r"SN-\d{4,8}"},
            "hints": {"serial": "the equipment serial number, usually after 'S/N' or 'Serial', like SN-12345"},
        },
        {
            "key": "meter",
            "label": "Installed meter with reading",
            "prompt": "Send a photo of the installed meter showing its ID and the reading.",
            "fields": {"meter_id": r"MTR-\d{4,8}", "reading": r"\d+(\.\d+)?"},
            "hints": {
                "meter_id": "the meter's ID printed on the meter, like MTR-12345",
                "reading": "the number shown on the meter's display, digits and decimal point only",
            },
        },
        {
            "key": "completion_form",
            "label": "Signed & stamped completion form",
            "prompt": "Send a photo of the completion form, signed and stamped.",
            "fields": {
                "job_no": r"[A-Z0-9][A-Z0-9-]{1,31}",
                "serial": r"SN-\d{4,8}",
                "meter_id": r"MTR-\d{4,8}",
            },
            "hints": {
                "job_no": "the job number written on the form, like JOB-1042",
                "serial": "the equipment serial number written on the form, like SN-12345",
                "meter_id": "the meter ID written on the form, like MTR-12345",
            },
            "require_signature": True,
            "require_stamp": True,
            "cross_checks": [
                ("job_no", "job.code"),
                ("serial", "serial_plate.serial"),
                ("meter_id", "meter.meter_id"),
            ],
        },
    ],
}

SITE_INSPECTION = {
    "key": "site_inspection",
    "name": "Site inspection",
    "short": "Inspection",
    "aliases": ["inspection", "inspect", "survey"],
    "steps": [
        {
            "key": "site_overview",
            "label": "Site overview",
            "subject": "a wide view of a work site, building, plant room or equipment area",
            "prompt": "Send a wide photo showing the whole site or equipment area.",
            "fields": {},
        },
        {
            "key": "asset_tag",
            "label": "Equipment asset tag",
            "prompt": "Send a close-up of the equipment's asset tag.",
            "fields": {"asset_id": r"AST-\d{3,8}"},
            "hints": {"asset_id": "the asset number on the tag or label, like AST-12345"},
        },
        {
            "key": "checklist",
            "label": "Signed inspection checklist",
            "prompt": "Send a photo of the completed inspection checklist, signed.",
            "fields": {"job_no": r"[A-Z0-9][A-Z0-9-]{1,31}", "asset_id": r"AST-\d{3,8}"},
            "hints": {
                "job_no": "the job number written on the checklist, like JOB-1042",
                "asset_id": "the asset number written on the checklist, like AST-12345",
            },
            "require_signature": True,
            "cross_checks": [("job_no", "job.code"), ("asset_id", "asset_tag.asset_id")],
        },
    ],
}

REPAIR = {
    "key": "repair",
    "name": "Repair visit",
    "short": "Repair",
    "aliases": ["repair", "fix", "maintenance"],
    "steps": [
        {
            "key": "before",
            "label": "Fault, before repair",
            "subject": "damaged, broken, leaking or faulty equipment or fittings, before repair",
            "prompt": "Send a photo of the fault before you start.",
            "fields": {},
        },
        {
            "key": "after",
            "label": "Repaired, after",
            "subject": "equipment or fittings after a repair, in working order",
            "prompt": "Send a photo of the same spot after the repair.",
            "fields": {},
        },
        {
            "key": "job_sheet",
            "label": "Signed job sheet",
            "prompt": "Send a photo of the job sheet, signed by the customer.",
            "fields": {"job_no": r"[A-Z0-9][A-Z0-9-]{1,31}"},
            "hints": {"job_no": "the job number written on the sheet, like JOB-1042"},
            "require_signature": True,
            "cross_checks": [("job_no", "job.code")],
        },
    ],
}

JOB_TYPES = {jt["key"]: jt for jt in [METER_INSTALL, SITE_INSPECTION, REPAIR]}
DEFAULT_JOB_TYPE = "meter_install"

FIELD_LABELS = {
    "serial": "serial number",
    "meter_id": "meter ID",
    "reading": "meter reading",
    "job_no": "job number",
    "asset_id": "asset number",
}


def get(key: str) -> dict:
    return JOB_TYPES[key]


def find(word: str) -> str | None:
    """Resolve what a manager typed ('repair', 'Inspection', 'site_inspection') to a type key."""
    w = (word or "").strip().lower()
    for key, jt in JOB_TYPES.items():
        if w == key or w in jt.get("aliases", []):
            return key
    return None

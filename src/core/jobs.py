"""Job state machine. Pure: takes a Job and an event, returns the new Job and a list of effects.

    open ──claim──▶ in_progress(step n) ──photo──▶ verifying(n)
                         ▲                            │
                         ├──── fail, attempts < 3 ────┤
                         │                            ├── fail, attempts = 3 ──▶ needs_review
                         └──── pass, more steps ──────┤
                                                      └── pass, last step ────▶ verified
    in_progress/verifying ──release──▶ open          any non-final ──cancel──▶ cancelled
    needs_review ──ops approve──▶ next step / verified    needs_review ──ops reject──▶ in_progress (retake)
    verified ──album delivered to ops──▶ forwarded
    in_progress idle ──▶ reminder, then auto-release     verifying too long ──▶ needs_review

Every transition checks the current state first and raises Rejected if it doesn't apply. That is
what makes replays and double-taps harmless. Effects are plain dicts the GroupDO carries out:
    {"type": "message", "text": ..., "reply_to": ...}
    {"type": "card"}                       re-render the job card
    {"type": "verify", "step": n, "file_id": ..., "caption": ...}
    {"type": "event", "name": ..., "detail": {...}}
    {"type": "ops", "kind": "verified" | "review"}   post to the central ops chat
"""

from dataclasses import asdict, dataclass, field, replace

from core import job_types

OPEN = "open"
IN_PROGRESS = "in_progress"
VERIFYING = "verifying"
NEEDS_REVIEW = "needs_review"
VERIFIED = "verified"
FORWARDED = "forwarded"  # verified and delivered to the ops chat
CANCELLED = "cancelled"

ACTIVE = (IN_PROGRESS, VERIFYING)  # claimed and being worked on
FINAL = (VERIFIED, FORWARDED, CANCELLED)
MAX_ATTEMPTS = 3


class Rejected(Exception):
    """The event doesn't apply to the job in its current state. Message is user-facing."""


@dataclass
class Job:
    code: str
    job_type: str
    title: str
    created_by: int | None = None
    created_by_name: str = ""
    status: str = OPEN
    step: int = 0
    attempts: int = 0
    claimed_by: int | None = None
    claimed_by_name: str | None = None
    results: dict = field(default_factory=dict)
    last_reasons: list = field(default_factory=list)
    review_reason: str | None = None
    card_message_id: int | None = None
    last_file_id: str | None = None  # photo under check (shown to ops on review)
    photos: dict = field(default_factory=dict)  # step key -> accepted photo file_id
    reminded: bool = False
    review_by: str | None = None
    version: int = 0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Job":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    @property
    def steps(self) -> list[dict]:
        return job_types.get(self.job_type)["steps"]

    @property
    def current_step(self) -> dict | None:
        return self.steps[self.step] if self.step < len(self.steps) else None


def _bump(job: Job, **changes) -> Job:
    """Every transition bumps the version (outbox keys depend on it) and counts as activity."""
    changes.setdefault("reminded", False)
    return replace(job, version=job.version + 1, **changes)


def _event(name: str, **detail) -> dict:
    return {"type": "event", "name": name, "detail": detail}


def _msg(text: str, reply_to: int | None = None, ref: str | None = None, edit_ref: str | None = None) -> dict:
    """A chat message. `ref` names it so a later message can replace it (`edit_ref`) in place."""
    return {"type": "message", "text": text, "reply_to": reply_to, "ref": ref, "edit_ref": edit_ref}


def check_ref(job: "Job") -> str:
    """Names the "🔎 Checking…" message for this step attempt, so the verdict can edit it."""
    return f"check:{job.code}:s{job.step}a{job.attempts}"


def step_prompt(job: Job, who: str | None = None) -> str:
    s = job.current_step
    head = f"{who}, " if who else ""
    return f"📸 {head}{job.code} step {job.step + 1}/{len(job.steps)}: {s['label']}\n{s['prompt']}"


# ---------------------------------------------------------------------------- transitions


def create(code: str, job_type: str, title: str, user_id: int | None, user_name: str) -> tuple[Job, list]:
    job = Job(code=code, job_type=job_type, title=title, created_by=user_id, created_by_name=user_name, version=1)
    return job, [{"type": "card", "new": True}, _event("job_created", title=title, job_type=job_type)]


def claim(job: Job, user_id: int, user_name: str, has_other_active_job: bool) -> tuple[Job, list]:
    if job.status != OPEN:
        if job.claimed_by == user_id and job.status in ACTIVE:
            raise Rejected(f"You already claimed {job.code}.")
        raise Rejected(f"{job.code} is no longer open.")
    if has_other_active_job:
        raise Rejected("Finish or release your current job first.")
    job = _bump(job, status=IN_PROGRESS, claimed_by=user_id, claimed_by_name=user_name, step=0, attempts=0)
    return job, [
        {"type": "card"},
        _msg(step_prompt(job, user_name)),
        _event("job_claimed", by=user_id),
    ]


def release(job: Job, user_id: int, is_manager: bool) -> tuple[Job, list]:
    if job.status not in ACTIVE:
        raise Rejected(f"{job.code} isn't claimed.")
    if job.claimed_by != user_id and not is_manager:
        raise Rejected("Only the person who claimed this job (or an admin) can release it.")
    who = job.claimed_by_name
    job = _bump(
        job,
        status=OPEN,
        claimed_by=None,
        claimed_by_name=None,
        step=0,
        attempts=0,
        results={},
        photos={},
        last_reasons=[],
    )
    return job, [
        {"type": "card"},
        _msg(f"↩️ {job.code} was released by {who} and is open again."),
        _event("job_released", by=user_id),
    ]


def submit_photo(job: Job, user_id: int, file_id: str, message_id: int | None, caption: str | None) -> tuple[Job, list]:
    if job.claimed_by != user_id:
        raise Rejected(f"{job.code} is claimed by someone else.")
    if job.status == VERIFYING:
        raise Rejected("⏳ Still checking your previous photo, one moment.")
    if job.status != IN_PROGRESS:
        raise Rejected(f"{job.code} isn't waiting for photos.")
    job = _bump(job, status=VERIFYING, last_file_id=file_id)
    n, total = job.step + 1, len(job.steps)
    return job, [
        _msg(f"🔎 Checking step {n}/{total}…", message_id, ref=check_ref(job)),
        {
            "type": "verify",
            "step": job.step,
            "attempt": job.attempts,
            "file_id": file_id,
            "reply_to": message_id,
            "caption": caption,
        },
        _event("photo_submitted", step=job.step, attempt=job.attempts + 1),
    ]


def apply_verdict(
    job: Job,
    step: int,
    ok: bool,
    reasons: list[str],
    fields: dict,
    reply_to: int | None = None,
    attempt: int | None = None,
    meta: dict | None = None,
) -> tuple[Job, list]:
    if job.status != VERIFYING or job.step != step or (attempt is not None and attempt != job.attempts):
        raise Rejected("stale verdict")  # a duplicate or late result: ignore
    s = job.current_step
    edit = check_ref(job)
    meta = meta or {}
    n, total = step + 1, len(job.steps)

    if ok:
        results = {**job.results, s["key"]: fields}
        photos = {**job.photos, s["key"]: job.last_file_id}
        if n == total:
            job = _bump(job, status=VERIFIED, results=results, photos=photos, step=n, attempts=0, last_reasons=[])
            return job, [
                _msg(
                    f"✅ Step {n}/{total} passed.\n🎉 {job.code} is fully verified. Thank you!", reply_to, edit_ref=edit
                ),
                {"type": "card"},
                {"type": "ops", "kind": "verified"},
                _event("job_verified", by=job.claimed_by, **meta),
            ]
        job = _bump(job, status=IN_PROGRESS, results=results, photos=photos, step=n, attempts=0, last_reasons=[])
        return job, [
            _msg(f"✅ Step {n}/{total} passed.\n\n" + step_prompt(job), reply_to, edit_ref=edit),
            {"type": "card"},
            _event("step_passed", step=step, fields=fields, **meta),
        ]

    attempts = job.attempts + 1
    why = "\n".join(f"• {r}" for r in reasons)
    if attempts >= MAX_ATTEMPTS:
        job = _bump(
            job,
            status=NEEDS_REVIEW,
            attempts=attempts,
            last_reasons=reasons,
            review_reason=f"step {n}: {reasons[0]}",
        )
        return job, [
            _msg(
                f"❌ Step {n}/{total} failed again:\n{why}\n\n"
                f"🕵️ After {MAX_ATTEMPTS} attempts {job.code} has been sent for manual review. "
                "You don't need to do anything else for now.",
                reply_to,
                edit_ref=edit,
            ),
            {"type": "card"},
            {"type": "ops", "kind": "review"},
            _event("job_needs_review", step=step, reasons=reasons, **meta),
        ]
    job = _bump(job, status=IN_PROGRESS, attempts=attempts, last_reasons=reasons)
    return job, [
        _msg(
            f"❌ Step {n}/{total} failed:\n{why}\n\nPlease retake the photo (attempt {attempts + 1}/{MAX_ATTEMPTS}).",
            reply_to,
            edit_ref=edit,
        ),
        {"type": "card"},
        _event("step_failed", step=step, attempt=attempts, reasons=reasons, **meta),
    ]


def verifier_failed(job: Job, step: int, attempt: int | None, error: str) -> tuple[Job, list]:
    """The automatic check couldn't run (quota, outage, bad image). Never fail silently: escalate."""
    if job.status != VERIFYING or job.step != step or (attempt is not None and attempt != job.attempts):
        raise Rejected("stale verdict")
    edit = check_ref(job)
    job = _bump(
        job, status=NEEDS_REVIEW, review_reason=f"step {step + 1}: automatic check unavailable", last_reasons=[]
    )
    return job, [
        _msg(
            f"⚠️ The automatic photo check is unavailable right now, so {job.code} has been sent for "
            "manual review. You don't need to do anything else.",
            edit_ref=edit,
        ),
        {"type": "card"},
        {"type": "ops", "kind": "review"},
        _event("verifier_unavailable", step=step, error=error[:300]),
    ]


def review(job: Job, approve: bool, reviewer: str) -> tuple[Job, list]:
    """An ops reviewer decides on a job in needs_review. Approve = accept the current step as is."""
    if job.status != NEEDS_REVIEW:
        raise Rejected(f"{job.code} is no longer waiting for review ({job.status.replace('_', ' ')}).")
    s = job.current_step
    n, total = job.step + 1, len(job.steps)
    if not approve:
        job = _bump(job, status=IN_PROGRESS, attempts=0, review_by=reviewer, review_reason=None, last_reasons=[])
        return job, [
            _msg(
                f"❌ Ops ({reviewer}) rejected step {n}/{total} of {job.code}. Please retake the photo.\n\n"
                + step_prompt(job, job.claimed_by_name)
            ),
            {"type": "card"},
            _event("review_rejected", step=job.step, reviewer=reviewer),
        ]
    results = {**job.results, s["key"]: {"_manual": True}}
    photos = {**job.photos, s["key"]: job.last_file_id}
    common = dict(results=results, photos=photos, step=n, attempts=0, review_by=reviewer, review_reason=None)
    if n == total:
        job = _bump(job, status=VERIFIED, last_reasons=[], **common)
        return job, [
            _msg(f"✅ Ops ({reviewer}) approved step {n}/{total}.\n🎉 {job.code} is verified. Thank you!"),
            {"type": "card"},
            {"type": "ops", "kind": "verified"},
            _event("review_approved", step=n - 1, reviewer=reviewer),
            _event("job_verified", by=job.claimed_by, manual=True),
        ]
    job = _bump(job, status=IN_PROGRESS, last_reasons=[], **common)
    return job, [
        _msg(f"✅ Ops ({reviewer}) approved step {n}/{total}.\n\n" + step_prompt(job, job.claimed_by_name)),
        {"type": "card"},
        _event("review_approved", step=n - 1, reviewer=reviewer),
    ]


def mark_forwarded(job: Job) -> tuple[Job, list]:
    if job.status != VERIFIED:
        raise Rejected("not verified")
    return _bump(job, status=FORWARDED), [{"type": "card"}, _event("job_forwarded")]


def remind(job: Job) -> tuple[Job, list]:
    if job.status != IN_PROGRESS or job.reminded:
        raise Rejected("nothing to remind")
    s = job.current_step
    job = _bump(job, reminded=True)
    return job, [
        _msg(
            f"⏰ {job.claimed_by_name}, {job.code} is still waiting for step {job.step + 1}/{len(job.steps)}: "
            f"{s['label']}.\nSend the photo, or /release the job if you can't finish it."
        ),
        _event("job_reminded", step=job.step),
    ]


def auto_release(job: Job, idle_hours: float) -> tuple[Job, list]:
    if job.status != IN_PROGRESS:
        raise Rejected("not in progress")
    who = job.claimed_by_name
    job = _bump(
        job,
        status=OPEN,
        claimed_by=None,
        claimed_by_name=None,
        step=0,
        attempts=0,
        results={},
        photos={},
        last_reasons=[],
    )
    return job, [
        {"type": "card"},
        _msg(
            f"↩️ {job.code} was released automatically after {idle_hours:g}h without progress from {who}. "
            "It's open for anyone to claim."
        ),
        _event("job_auto_released", idle_hours=idle_hours),
    ]


def verify_timeout(job: Job) -> tuple[Job, list]:
    """A photo check never came back (e.g. the queue lost it). Escalate rather than hang."""
    return verifier_failed(job, job.step, job.attempts, "verification timed out")


def reset(job: Job) -> tuple[Job, list]:
    """Admin escape hatch: put any job back to open, whatever state it is in."""
    if job.status == OPEN:
        raise Rejected(f"{job.code} is already open.")
    job = _bump(
        job,
        status=OPEN,
        claimed_by=None,
        claimed_by_name=None,
        step=0,
        attempts=0,
        results={},
        photos={},
        last_reasons=[],
        review_reason=None,
    )
    return job, [
        {"type": "card"},
        _msg(f"🔄 {job.code} was reset by an admin and is open again."),
        _event("job_reset"),
    ]


def cancel(job: Job, user_id: int, is_manager: bool) -> tuple[Job, list]:
    if job.status in FINAL:
        raise Rejected(f"{job.code} is already {job.status}.")
    if not is_manager and user_id != job.created_by:
        raise Rejected("Only an admin or the job's creator can cancel it.")
    job = _bump(job, status=CANCELLED)
    return job, [{"type": "card"}, _msg(f"✖️ {job.code} was cancelled."), _event("job_cancelled", by=user_id)]


# ---------------------------------------------------------------------------- rendering

_STATUS = {
    OPEN: "🟢 Open, tap Claim to take it",
    IN_PROGRESS: "🔧 In progress",
    VERIFYING: "🔎 Checking a photo",
    NEEDS_REVIEW: "🕵️ Needs manual review",
    VERIFIED: "✅ Verified",
    FORWARDED: "✅ Verified · sent to ops",
    CANCELLED: "✖️ Cancelled",
}


def render_card(job: Job) -> tuple[str, list]:
    """Text + inline keyboard rows for the job card message."""
    lines = [f"🧰 {job.code} · {job_types.get(job.job_type)['name']}"]
    if job.title:
        lines.append(f"📍 {job.title}")
    status = _STATUS[job.status]
    if job.claimed_by_name and job.status != OPEN:
        status += f" · {job.claimed_by_name}"
    lines += [f"Status: {status}", ""]
    for i, s in enumerate(job.steps):
        if job.status == CANCELLED:
            mark = "▫️"
        elif job.status in (VERIFIED, FORWARDED) or i < job.step:
            mark = "✅"
        elif i == job.step and job.status in ACTIVE:
            mark = "🔎" if job.status == VERIFYING else "▶️"
        elif i == job.step and job.status == NEEDS_REVIEW:
            mark = "⚠️"
        else:
            mark = "▫️"
        lines.append(f"{mark} {i + 1}. {s['label']}")
    if job.status == NEEDS_REVIEW and job.review_reason:
        lines += ["", f"Reason: {job.review_reason}"]

    buttons = []
    if job.status == OPEN:
        buttons = [[{"text": "✋ Claim", "callback_data": f"claim:{job.code}"}]]
    elif job.status in ACTIVE:
        buttons = [[{"text": "↩️ Release", "callback_data": f"release:{job.code}"}]]
    return "\n".join(lines), buttons


# ---------------------------------------------------------------------------- ops chat


def _summary_lines(job: Job, group_title: str | None) -> list[str]:
    lines = [f"🧰 {job.code} · {job_types.get(job.job_type)['name']}"]
    if job.title:
        lines.append(f"📍 {job.title}")
    lines.append(f"👷 {job.claimed_by_name or '?'}" + (f" · 💬 {group_title}" if group_title else ""))
    return lines


def ops_verified_caption(job: Job, group_title: str | None) -> str:
    lines = ["✅ VERIFIED", *_summary_lines(job, group_title), ""]
    for s in job.steps:
        fields = job.results.get(s["key"]) or {}
        if fields.get("_manual"):
            lines.append(f"• {s['label']}: approved manually")
        else:
            values = ", ".join(f"{k} {v}" for k, v in fields.items())
            lines.append(f"• {s['label']}: {values or 'ok'}")
    if job.review_by:
        lines.append(f"Reviewed by {job.review_by}")
    return "\n".join(lines)[:1024]


def ops_review_caption(job: Job, group_title: str | None) -> str:
    s = job.current_step
    lines = [
        "🕵️ NEEDS REVIEW",
        *_summary_lines(job, group_title),
        "",
        f"Step {job.step + 1}/{len(job.steps)}: {s['label'] if s else '?'}",
        f"Why: {job.review_reason or 'unknown'}",
    ]
    lines += [f"• {r}" for r in job.last_reasons[:5]]
    lines += ["", "Approve to accept this photo and continue, or Reject to ask for a retake."]
    return "\n".join(lines)[:1024]


def ops_review_buttons(job: Job, source_chat_id: int) -> list:
    return [
        [
            {"text": "✅ Approve", "callback_data": f"rv:a:{source_chat_id}:{job.code}"},
            {"text": "❌ Reject", "callback_data": f"rv:r:{source_chat_id}:{job.code}"},
        ]
    ]


# ---------------------------------------------------------------------------- job list

_LIST_GROUPS = [
    (NEEDS_REVIEW, "🕵️ Waiting for review"),
    (VERIFYING, "🔎 Checking a photo"),
    (IN_PROGRESS, "🔧 In progress"),
    (OPEN, "🟢 Open, ready to claim"),
    (VERIFIED, "✅ Done"),
    (FORWARDED, "✅ Done"),
    (CANCELLED, "✖️ Cancelled"),
]


def render_job_list(all_jobs: list[Job], include_done: bool = False, limit_done: int = 10) -> str:
    """The /jobs reply: jobs grouped by status, most urgent first. Finished ones only with /jobs all."""
    active = [j for j in all_jobs if j.status not in FINAL]
    done = [j for j in all_jobs if j.status in FINAL][:limit_done] if include_done else []
    if not active and not done:
        return ""
    counts = {}
    for j in active:
        counts[j.status] = counts.get(j.status, 0) + 1
    summary = ", ".join(f"{n} {s.replace('_', ' ')}" for s, n in counts.items()) or "nothing active"
    lines = [f"📋 Jobs in this group: {summary}"]
    shown_headers = set()
    for status, header in _LIST_GROUPS:
        group = [j for j in active + done if j.status == status]
        if not group:
            continue
        if header not in shown_headers:
            lines += ["", header]
            shown_headers.add(header)
        for j in group:
            jt = job_types.get(j.job_type)
            line = f"• {j.code} · {jt.get('short', jt['name'])}"
            if j.title:
                line += f" · {j.title[:40]}"
            if j.status in ACTIVE or j.status == NEEDS_REVIEW:
                line += f" · step {min(j.step + 1, len(j.steps))}/{len(j.steps)}"
            if j.claimed_by_name and j.status != OPEN and j.status != CANCELLED:
                line += f" · {j.claimed_by_name}"
            lines.append(line)
    if not include_done:
        lines += ["", "/jobs all also shows finished jobs."]
    return "\n".join(lines)

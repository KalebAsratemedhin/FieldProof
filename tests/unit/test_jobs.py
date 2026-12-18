import pytest

from core import jobs, rules
from core.jobs import Job, Rejected
from verify import fake

ALICE, BOB, ADMIN = 1, 2, 9


def new_job(code="JOB-1042") -> Job:
    job, effects = jobs.create(code, "meter_install", "12 Elm St", ADMIN, "@admin")
    assert effects[0] == {"type": "card", "new": True}
    return job


def types(effects):
    return [e["type"] for e in effects]


def events(effects):
    return [e["name"] for e in effects if e["type"] == "event"]


def claimed(job=None):
    job, _ = jobs.claim(job or new_job(), ALICE, "@alice", has_other_active_job=False)
    return job


def submit_and_verify(job, caption=None):
    """Run one photo through submit -> fake verifier -> rules -> apply_verdict."""
    job, effects = jobs.submit_photo(job, ALICE, "file", 50, caption)
    assert job.status == jobs.VERIFYING
    verify = next(e for e in effects if e["type"] == "verify")
    step = job.steps[verify["step"]]
    ok, reasons, fields = rules.evaluate(step, fake.verify(step, job.code, caption), job.code, job.results)
    return jobs.apply_verdict(job, verify["step"], ok, reasons, fields, 50)


# ------------------------------------------------------------------ claim / release


def test_claim_moves_to_step_one_and_prompts():
    job, effects = jobs.claim(new_job(), ALICE, "@alice", False)
    assert (job.status, job.step, job.claimed_by) == (jobs.IN_PROGRESS, 0, ALICE)
    prompt = next(e for e in effects if e["type"] == "message")["text"]
    assert "@alice" in prompt and "step 1/3" in prompt and "serial plate" in prompt.lower()
    assert events(effects) == ["job_claimed"]


def test_double_claim_is_rejected():
    job = claimed()
    with pytest.raises(Rejected, match="no longer open"):
        jobs.claim(job, BOB, "@bob", False)
    with pytest.raises(Rejected, match="already claimed"):
        jobs.claim(job, ALICE, "@alice", False)


def test_one_active_job_per_user():
    with pytest.raises(Rejected, match="current job"):
        jobs.claim(new_job(), ALICE, "@alice", has_other_active_job=True)


def test_release_by_claimer_or_admin_only():
    job = claimed()
    with pytest.raises(Rejected, match="Only the person"):
        jobs.release(job, BOB, is_manager=False)
    released, effects = jobs.release(job, BOB, is_manager=True)
    assert (released.status, released.claimed_by, released.step) == (jobs.OPEN, None, 0)
    assert events(effects) == ["job_released"]


def test_release_resets_progress():
    job, _ = submit_and_verify(claimed())
    assert job.step == 1
    job, _ = jobs.release(job, ALICE, False)
    assert (job.step, job.results) == (0, {})


# ------------------------------------------------------------------ photos & verdicts


def test_happy_path_three_steps_to_verified():
    job = claimed()
    for expected_step in (1, 2):
        job, effects = submit_and_verify(job)
        assert (job.status, job.step) == (jobs.IN_PROGRESS, expected_step)
        assert events(effects) == ["step_passed"]
        assert f"step {expected_step + 1}/3" in effects[0]["text"]
    job, effects = submit_and_verify(job)
    assert job.status == jobs.VERIFIED
    assert events(effects) == ["job_verified"]
    assert set(job.results) == {"serial_plate", "meter", "completion_form"}


def test_photo_from_someone_else_is_rejected():
    with pytest.raises(Rejected, match="someone else"):
        jobs.submit_photo(claimed(), BOB, "f", 1, None)


def test_second_photo_while_verifying_is_rejected():
    job, _ = jobs.submit_photo(claimed(), ALICE, "f", 1, None)
    with pytest.raises(Rejected, match="Still checking"):
        jobs.submit_photo(job, ALICE, "f2", 2, None)


def test_failed_step_keeps_step_and_counts_attempt():
    job, effects = submit_and_verify(claimed(), caption="blurry")
    assert (job.status, job.step, job.attempts) == (jobs.IN_PROGRESS, 0, 1)
    assert "attempt 2/3" in effects[0]["text"]
    assert events(effects) == ["step_failed"]


def test_three_failures_go_to_manual_review():
    job = claimed()
    for _ in range(3):
        job, effects = submit_and_verify(job, caption="blurry")
    assert job.status == jobs.NEEDS_REVIEW
    assert "manual review" in effects[0]["text"]
    assert events(effects) == ["job_needs_review"]
    with pytest.raises(Rejected):
        jobs.submit_photo(job, ALICE, "f", 1, None)


def test_pass_resets_attempts():
    job, _ = submit_and_verify(claimed(), caption="blurry")
    job, _ = submit_and_verify(job)
    assert (job.step, job.attempts) == (1, 0)


def test_stale_or_duplicate_verdict_is_ignored():
    job, effects = jobs.submit_photo(claimed(), ALICE, "f", 1, None)
    done, _ = jobs.apply_verdict(job, 0, True, [], {"serial": "SN-1"})
    with pytest.raises(Rejected, match="stale"):
        jobs.apply_verdict(done, 0, True, [], {"serial": "SN-1"})


def test_unsigned_form_fails_on_final_step():
    job = claimed()
    job, _ = submit_and_verify(job)
    job, _ = submit_and_verify(job)
    job, effects = submit_and_verify(job, caption="nosign nostamp")
    assert job.status == jobs.IN_PROGRESS and job.step == 2
    assert "No handwritten signature" in effects[0]["text"] and "No stamp" in effects[0]["text"]


def test_mismatched_serial_on_form_fails_cross_check():
    job = claimed()
    job, _ = submit_and_verify(job)
    job, _ = submit_and_verify(job)
    job, effects = submit_and_verify(job, caption="serial=SN-11111")
    assert job.step == 2
    assert "doesn't match" in effects[0]["text"]


# ------------------------------------------------------------------ cancel & versioning


def test_cancel_rules():
    job = claimed()
    with pytest.raises(Rejected, match="Only an admin"):
        jobs.cancel(job, BOB, is_manager=False)
    cancelled, _ = jobs.cancel(job, ADMIN, is_manager=False)  # the creator may cancel
    assert cancelled.status == jobs.CANCELLED
    with pytest.raises(Rejected, match="already cancelled"):
        jobs.cancel(cancelled, ADMIN, True)


def test_every_transition_bumps_version():
    job = new_job()
    v = job.version
    job = claimed(job)
    assert job.version == v + 1
    job, _ = jobs.submit_photo(job, ALICE, "f", 1, None)
    assert job.version == v + 2


def test_roundtrip_dict():
    job = claimed()
    assert Job.from_dict(job.to_dict()) == job


# ------------------------------------------------------------------ card


def test_card_buttons_follow_state():
    job = new_job()
    text, buttons = jobs.render_card(job)
    assert "JOB-1042" in text and "Open" in text
    assert buttons[0][0]["callback_data"] == "claim:JOB-1042"
    job = claimed(job)
    text, buttons = jobs.render_card(job)
    assert "@alice" in text and "▶️ 1." in text
    assert buttons[0][0]["callback_data"] == "release:JOB-1042"
    job, _ = jobs.cancel(job, ADMIN, True)
    assert jobs.render_card(job)[1] == []


# ------------------------------------------------------------------ Phase 3: async verdicts


def test_submit_posts_checking_message_and_verdict_edits_it():
    job, effects = jobs.submit_photo(claimed(), ALICE, "f", 77, None)
    checking = effects[0]
    assert checking["type"] == "message" and "Checking step 1/3" in checking["text"]
    assert checking["ref"] == "check:JOB-1042:s0a0" and checking["reply_to"] == 77
    verify = next(e for e in effects if e["type"] == "verify")
    assert verify["attempt"] == 0

    _, effects = jobs.apply_verdict(job, 0, True, [], {"serial": "SN-1"}, attempt=0)
    assert effects[0]["edit_ref"] == "check:JOB-1042:s0a0"


def test_verdict_for_an_older_attempt_is_ignored():
    job, _ = submit_and_verify(claimed(), caption="blurry")  # attempt 0 failed
    job, _ = jobs.submit_photo(job, ALICE, "f", 1, None)  # attempt 1 in flight
    with pytest.raises(Rejected, match="stale"):
        jobs.apply_verdict(job, 0, True, [], {"serial": "SN-1"}, attempt=0)
    job, _ = jobs.apply_verdict(job, 0, True, [], {"serial": "SN-1"}, attempt=1)
    assert job.step == 1


def test_verifier_unavailable_escalates_to_review():
    job, _ = jobs.submit_photo(claimed(), ALICE, "f", 1, None)
    job, effects = jobs.verifier_failed(job, 0, 0, "gemini 429: quota")
    assert job.status == jobs.NEEDS_REVIEW
    assert "manual review" in effects[0]["text"] and effects[0]["edit_ref"] == "check:JOB-1042:s0a0"
    assert events(effects) == ["verifier_unavailable"]
    with pytest.raises(Rejected):
        jobs.verifier_failed(job, 0, 0, "again")


def test_verdict_meta_lands_in_event():
    job, _ = jobs.submit_photo(claimed(), ALICE, "f", 1, None)
    _, effects = jobs.apply_verdict(job, 0, True, [], {"serial": "SN-1"}, meta={"model": "m", "latency_ms": 900})
    detail = next(e for e in effects if e["type"] == "event")["detail"]
    assert detail["model"] == "m" and detail["latency_ms"] == 900


# ------------------------------------------------------------------ Phase 4: ops review, forwarding, timers


def in_review(job=None):
    job = job or claimed()
    for _ in range(3):
        job, effects = submit_and_verify(job, caption="blurry")
    assert job.status == jobs.NEEDS_REVIEW
    return job, effects


def test_review_posts_to_ops_and_keeps_the_photo():
    job, effects = in_review()
    assert {"type": "ops", "kind": "review"} in effects
    assert job.last_file_id == "file"
    caption = jobs.ops_review_caption(job, "Crew A")
    assert "NEEDS REVIEW" in caption and "JOB-1042" in caption and "Crew A" in caption and "blurry" in caption
    buttons = jobs.ops_review_buttons(job, -100)
    assert [b["callback_data"] for b in buttons[0]] == ["rv:a:-100:JOB-1042", "rv:r:-100:JOB-1042"]


def test_ops_approve_moves_to_next_step():
    job, _ = in_review()
    job, effects = jobs.review(job, approve=True, reviewer="@ops")
    assert (job.status, job.step, job.attempts) == (jobs.IN_PROGRESS, 1, 0)
    assert job.results["serial_plate"] == {"_manual": True} and job.photos["serial_plate"] == "file"
    assert "approved step 1/3" in effects[0]["text"] and "step 2/3" in effects[0]["text"]
    with pytest.raises(Rejected, match="no longer waiting"):
        jobs.review(job, approve=True, reviewer="@ops")  # double tap


def test_ops_reject_asks_for_retake_with_fresh_attempts():
    job, _ = in_review()
    job, effects = jobs.review(job, approve=False, reviewer="@ops")
    assert (job.status, job.step, job.attempts) == (jobs.IN_PROGRESS, 0, 0)
    assert "rejected step 1/3" in effects[0]["text"]
    assert events(effects) == ["review_rejected"]


def test_manual_pass_skips_cross_check_against_that_step():
    job, _ = in_review()  # plate unreadable -> approved manually, so no serial to compare
    job, _ = jobs.review(job, True, "@ops")
    job, _ = submit_and_verify(job)  # meter
    job, effects = submit_and_verify(job, caption="serial=SN-99999")  # form: serial can't be cross-checked
    assert job.status == jobs.VERIFIED
    assert {"type": "ops", "kind": "verified"} in effects


def test_approving_last_step_verifies_and_forwards():
    job = claimed()
    job, _ = submit_and_verify(job)
    job, _ = submit_and_verify(job)
    job, _ = in_review(job)
    job, effects = jobs.review(job, True, "@ops")
    assert job.status == jobs.VERIFIED
    assert {"type": "ops", "kind": "verified"} in effects
    assert events(effects) == ["review_approved", "job_verified"]


def test_verified_job_summary_and_forwarding():
    job = claimed()
    for _ in range(3):
        job, effects = submit_and_verify(job)
    assert set(job.photos) == {"serial_plate", "meter", "completion_form"}
    caption = jobs.ops_verified_caption(job, "Crew A")
    assert caption.startswith("✅ VERIFIED") and "@alice" in caption and "serial SN-" in caption
    job, effects = jobs.mark_forwarded(job)
    assert job.status == jobs.FORWARDED and events(effects) == ["job_forwarded"]
    assert "sent to ops" in jobs.render_card(job)[0]
    with pytest.raises(Rejected):
        jobs.mark_forwarded(job)


def test_reminder_once_then_auto_release():
    job = claimed()
    job, effects = jobs.remind(job)
    assert job.reminded and "still waiting for step 1/3" in effects[0]["text"]
    with pytest.raises(Rejected):
        jobs.remind(job)
    job, effects = jobs.auto_release(job, 8)
    assert (job.status, job.claimed_by) == (jobs.OPEN, None)
    assert "released automatically after 8h" in effects[1]["text"]


def test_any_progress_clears_the_reminder_flag():
    job, _ = jobs.remind(claimed())
    job, _ = submit_and_verify(job)
    assert not job.reminded


def test_verify_timeout_escalates():
    job, _ = jobs.submit_photo(claimed(), ALICE, "f", 1, None)
    job, effects = jobs.verify_timeout(job)
    assert job.status == jobs.NEEDS_REVIEW and events(effects) == ["verifier_unavailable"]


def test_admin_reset_from_any_state():
    job, _ = in_review()
    job, effects = jobs.reset(job)
    assert (job.status, job.claimed_by, job.step, job.photos) == (jobs.OPEN, None, 0, {})
    with pytest.raises(Rejected, match="already open"):
        jobs.reset(job)


# ------------------------------------------------------------------ job types and the job list


@pytest.mark.parametrize("job_type", ["site_inspection", "repair"])
def test_new_job_types_run_end_to_end(job_type):
    job, _ = jobs.create("JOB-2001", job_type, "Plant room B", ADMIN, "@admin")
    job = claimed(job)
    for _ in job.steps:
        job, effects = submit_and_verify(job)
    assert job.status == jobs.VERIFIED, job.last_reasons
    assert set(job.photos) == {s["key"] for s in job.steps}


def test_repair_needs_a_signed_sheet_for_this_job():
    job, _ = jobs.create("JOB-2002", "repair", "", ADMIN, "@admin")
    job = claimed(job)
    job, _ = submit_and_verify(job)  # before
    job, _ = submit_and_verify(job)  # after
    job, effects = submit_and_verify(job, caption="nosign job_no=JOB-9")
    assert "No handwritten signature found." in job.last_reasons
    assert any("doesn't match the job (JOB-2002)" in r for r in job.last_reasons)


def test_photo_of_the_wrong_thing_is_rejected():
    job, _ = jobs.create("JOB-2003", "repair", "", ADMIN, "@admin")
    job, _ = submit_and_verify(claimed(job), caption="wrong")
    assert job.last_reasons == ["This doesn't look like a photo of the fault, before repair."]


def test_inspection_cross_checks_the_asset_tag():
    job, _ = jobs.create("JOB-2004", "site_inspection", "", ADMIN, "@admin")
    job = claimed(job)
    job, _ = submit_and_verify(job)
    job, _ = submit_and_verify(job, caption="asset_id=AST-111")
    job, _ = submit_and_verify(job, caption="asset_id=AST-222")
    assert job.last_reasons == ["The asset number here (AST-222) doesn't match step 'asset tag' (AST-111)."]


def test_job_list_groups_by_urgency_and_hides_finished_by_default():
    open_job = new_job("JOB-1")
    working = claimed(new_job("JOB-2"))
    review, _ = in_review(claimed(new_job("JOB-3")))
    repair, _ = jobs.create("JOB-4", "repair", "Leak", ADMIN, "@admin")
    done, _ = jobs.cancel(new_job("JOB-5"), ADMIN, True)
    everything = [open_job, working, review, repair, done]

    text = jobs.render_job_list(everything)
    assert text.index("Waiting for review") < text.index("In progress") < text.index("Open, ready")
    assert "• JOB-3 · Install · 12 Elm St · step 1/3 · @alice" in text
    assert "• JOB-4 · Repair · Leak" in text
    assert "JOB-5" not in text and "/jobs all" in text
    assert "2 open" in text.splitlines()[0]

    assert "JOB-5" in jobs.render_job_list(everything, include_done=True)
    assert jobs.render_job_list([done]) == ""

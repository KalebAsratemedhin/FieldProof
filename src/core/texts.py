"""User-facing bot messages, kept in one place."""

HELP_GROUP = """🤖 FieldProof verifies job photos and signed documents.

Jobs:
/newjob [type] [JOB-1042] [title]: post a job (admins)
   types: install, inspection, repair (or leave out to pick)
/jobs: jobs in progress and open; /jobs all includes finished ones
/claim JOB-1042: take a job (same as its ✋ Claim button)
/release: give back the job you claimed
/cancel JOB-1042: cancel a job (admins or its creator)
/reset JOB-1042: put a stuck job back to open (admins)

Tap ✋ Claim on a job card, then send the photos the bot asks for, one at a time.

Setup:
/register, /unregister: enable or disable the bot here (admins)
/status: this group's status
/setops: send this in the ops group to receive verified jobs and review requests (admins)
/ping: check the bot is alive"""

HELP_PRIVATE = """🤖 FieldProof works inside your team's group chats.

Add me to a group, then a group admin sends /register there."""

GROUP_ONLY = "This command only works inside a group chat."

BOT_ADDED = "👋 Thanks for adding me! A group admin can send /register to enable job verification here."

REGISTERED = "✅ This group is now registered with FieldProof."
ALREADY_REGISTERED = "This group is already registered."
UNREGISTERED = "This group has been unregistered. Send /register to enable it again."
NOT_REGISTERED = "This group isn't registered. A group admin can send /register."
ADMINS_ONLY = "⛔ Only group admins can do that."

NO_ACTIVE_JOB = "You haven't claimed a job. Tap ✋ Claim on a job card first, then send photos."
NO_JOBS = "No open or active jobs. An admin can post one with /newjob."
JOB_EXISTS = "A job with that code already exists in this group."
JOB_NOT_FOUND = "No job with that code in this group."
NEWJOB_USAGE = "Usage: /newjob [install|inspection|repair] [JOB-1042] [title]"
OPS_SET = (
    "✅ This chat is now the FieldProof ops chat. Verified jobs and review requests from every "
    "registered group will be posted here."
)
OPS_NOT_SET = "⚠️ No ops chat configured. An admin should send /setops in the ops group."
PICK_JOB_TYPE = "What kind of job is this?"
CLAIM_WHICH = "Which job? /claim JOB-1042\nOpen now: {codes}"
NO_OPEN_JOBS = "There are no open jobs to claim right now."

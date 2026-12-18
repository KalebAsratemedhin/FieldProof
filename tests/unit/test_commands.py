import pytest

from core import texts
from core.commands import Command, can_manage_group, parse_command, parse_id_list, route

BOT = "fieldproof_bot"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/register", Command("register", "")),
        ("/register@fieldproof_bot", Command("register", "")),
        ("/REGISTER@FieldProof_Bot  now", Command("register", "now")),
        ("/newjob JOB-1 Meter install", Command("newjob", "JOB-1 Meter install")),
        ("/help\nplease", Command("help", "please")),
        ("/help@otherbot", None),
        ("hello", None),
        ("/", None),
        (None, None),
    ],
)
def test_parse_command(text, expected):
    assert parse_command(text, BOT) == expected


def msg(text=None, kind="text", chat_type="supergroup", **extra):
    return {"update_id": 1, "kind": kind, "chat_type": chat_type, "text": text, **extra}


def test_help_in_group_and_private():
    assert route(msg("/help"), False, BOT) == ("reply", {"text": texts.HELP_GROUP})
    assert route(msg("/start", chat_type="private"), False, BOT) == ("reply", {"text": texts.HELP_PRIVATE})


def test_register_only_in_groups():
    assert route(msg("/register"), False, BOT) == ("register", {})
    assert route(msg("/register", chat_type="private"), False, BOT) == ("reply", {"text": texts.GROUP_ONLY})


def test_unknown_command_is_ignored():
    assert route(msg("/foo"), True, BOT, echo=True) == ("ignore", {})


def test_plain_messages_ignored_until_registered():
    assert route(msg("hi"), False, BOT, echo=True) == ("ignore", {})
    assert route(msg(kind="photo"), False, BOT) == ("ignore", {})
    assert route(msg("hi"), True, BOT, echo=True) == ("echo", {})
    assert route(msg(kind="photo"), True, BOT) == ("photo", {})


def test_job_commands():
    assert route(msg("/newjob JOB-1042 Meter install, 12 Elm St"), True, BOT) == (
        "newjob",
        {"job_type": None, "code": "JOB-1042", "title": "Meter install, 12 Elm St"},
    )
    assert route(msg("/newjob Leaking pipe"), True, BOT) == (
        "newjob",
        {"job_type": None, "code": None, "title": "Leaking pipe"},
    )
    assert route(msg("/cancel job-7"), True, BOT) == ("cancel", {"code": "JOB-7"})
    assert route(msg("/release"), True, BOT) == ("release", {"code": None})
    assert route(msg("/jobs"), True, BOT) == ("jobs", {"all": False})


def test_job_commands_need_registration():
    assert route(msg("/newjob JOB-1"), False, BOT) == ("reply", {"text": texts.NOT_REGISTERED})


def test_callbacks():
    cb = {"update_id": 1, "kind": "callback", "chat_type": "group", "data": "claim:JOB-1042"}
    assert route(cb, True, BOT) == ("cb_claim", {"code": "JOB-1042"})
    assert route({**cb, "data": "release:JOB-1042"}, True, BOT) == ("cb_release", {"code": "JOB-1042"})
    assert route({**cb, "data": "bogus"}, True, BOT) == ("callback_ignore", {})
    assert route(cb, False, BOT) == ("callback_ignore", {})


def test_echo_off_ignores_plain_messages():
    assert route(msg("hi"), True, BOT, echo=False) == ("ignore", {})


def test_private_plain_text_gets_help():
    assert route(msg("hi", chat_type="private"), False, BOT) == ("reply", {"text": texts.HELP_PRIVATE})


def test_membership_changes():
    added = msg(kind="membership", old_status="left", new_status="member")
    promoted = msg(kind="membership", old_status="member", new_status="administrator")
    removed = msg(kind="membership", old_status="member", new_status="kicked")
    assert route(added, False, BOT)[0] == "bot_added"
    assert route(promoted, False, BOT)[0] == "ignore"
    assert route(removed, True, BOT)[0] == "bot_removed"


def test_migrate():
    assert route(msg(kind="migrate", new_chat_id=-200), True, BOT) == ("migrate", {"new_chat_id": -200})


def test_can_manage_group():
    assert can_manage_group("creator", 1, set())
    assert can_manage_group("administrator", 1, set())
    assert not can_manage_group("member", 1, set())
    assert can_manage_group("member", 1, {1})


def test_parse_id_list():
    assert parse_id_list(" 12, -34,abc,,56 ") == {12, -34, 56}
    assert parse_id_list(None) == set()


def test_ops_review_buttons_route_without_registration():
    cb = {"update_id": 1, "kind": "callback", "chat_type": "supergroup", "data": "rv:a:-100123:JOB-1042"}
    assert route(cb, False, BOT) == ("cb_review", {"approve": True, "chat_id": -100123, "code": "JOB-1042"})
    assert route({**cb, "data": "rv:r:-5:JOB-1"}, False, BOT)[1]["approve"] is False
    assert route({**cb, "data": "rv:x:-5:JOB-1"}, False, BOT) == ("callback_ignore", {})
    assert route({**cb, "data": "rv:a:abc:JOB-1"}, False, BOT) == ("callback_ignore", {})


def test_setops_and_reset():
    assert route(msg("/setops"), False, BOT) == ("setops", {})
    assert route(msg("/reset job-1042"), True, BOT) == ("reset", {"code": "JOB-1042"})


def test_newjob_type_word_picks_the_type():
    def args(text):
        return route(msg(text), True, BOT)[1]

    assert args("/newjob repair JOB-2001 Leak at 5 Oak Ave") == {
        "job_type": "repair",
        "code": "JOB-2001",
        "title": "Leak at 5 Oak Ave",
    }
    assert args("/newjob Inspection Plant room B") == {
        "job_type": "site_inspection",
        "code": None,
        "title": "Plant room B",
    }
    assert args("/newjob install") == {"job_type": "meter_install", "code": None, "title": ""}
    assert args("/newjob Fix the pump")["job_type"] == "repair"  # aliases count too
    assert args("/newjob") == {"job_type": None, "code": None, "title": ""}


def test_job_type_picker_buttons():
    cb = {"update_id": 1, "kind": "callback", "chat_type": "supergroup", "data": "nj:repair:12345"}
    assert route(cb, True, BOT) == ("cb_newjob", {"job_type": "repair", "picker": "12345"})
    assert route({**cb, "data": "nj:x:12345"}, True, BOT) == ("cb_newjob", {"job_type": None, "picker": "12345"})
    assert route(cb, False, BOT) == ("callback_ignore", {})  # unregistered group
    assert route({**cb, "data": "nj:repair:abc"}, True, BOT) == ("callback_ignore", {})


def test_jobs_all():
    assert route(msg("/jobs all"), True, BOT) == ("jobs", {"all": True})


def test_claim_command():
    assert route(msg("/claim job-1042"), True, BOT) == ("claim", {"code": "JOB-1042"})
    assert route(msg("/claim"), True, BOT) == ("claim", {"code": None})
    assert route(msg("/claim JOB-1"), False, BOT) == ("reply", {"text": texts.NOT_REGISTERED})

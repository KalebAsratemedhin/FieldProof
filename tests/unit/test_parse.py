from telegram.parse import display_name, parse_update


def msg_update(**message):
    base = {
        "message_id": 7,
        "chat": {"id": -100, "type": "supergroup", "title": "Crew A"},
        "from": {"id": 1, "username": "al"},
    }
    return {"update_id": 11, "message": {**base, **message}}


def test_text_message():
    u = parse_update(msg_update(text="hi"))
    assert u == {
        "update_id": 11,
        "chat_id": -100,
        "chat_type": "supergroup",
        "chat_title": "Crew A",
        "user_id": 1,
        "username": "al",
        "message_id": 7,
        "kind": "text",
        "text": "hi",
    }


def test_photo_picks_largest_size():
    photos = [
        {"file_id": "small", "width": 90, "height": 90},
        {"file_id": "big", "width": 1280, "height": 960},
        {"file_id": "mid", "width": 320, "height": 240},
    ]
    u = parse_update(msg_update(photo=photos, caption="plate"))
    assert (u["kind"], u["file_id"], u["text"]) == ("photo", "big", "plate")


def test_image_sent_as_document_counts_as_photo():
    u = parse_update(msg_update(document={"file_id": "doc1", "mime_type": "image/jpeg"}))
    assert u["kind"] == "photo" and u["file_id"] == "doc1"


def test_pdf_document_is_other():
    u = parse_update(msg_update(document={"file_id": "d", "mime_type": "application/pdf"}))
    assert u["kind"] == "other"


def test_group_migration():
    u = parse_update(msg_update(migrate_to_chat_id=-1009999))
    assert u["kind"] == "migrate" and u["new_chat_id"] == -1009999


def test_bot_added_to_group():
    update = {
        "update_id": 13,
        "my_chat_member": {
            "chat": {"id": -100, "type": "group", "title": "Crew A"},
            "from": {"id": 1},
            "old_chat_member": {"status": "left"},
            "new_chat_member": {"status": "member"},
        },
    }
    u = parse_update(update)
    assert (u["kind"], u["old_status"], u["new_status"]) == ("membership", "left", "member")


def test_callback_query():
    update = {
        "update_id": 12,
        "callback_query": {
            "id": "cb1",
            "from": {"id": 2, "username": "bo"},
            "data": "claim:JOB-1",
            "message": {"message_id": 9, "chat": {"id": -100, "type": "group"}},
        },
    }
    u = parse_update(update)
    assert u["kind"] == "callback" and u["data"] == "claim:JOB-1" and u["chat_id"] == -100


def test_irrelevant_updates_return_none():
    assert parse_update({}) is None
    assert parse_update({"update_id": 1, "poll": {}}) is None


def test_display_name():
    assert display_name({"username": "al", "user_id": 1}) == "@al"
    assert display_name({"user_id": 5}) == "user 5"

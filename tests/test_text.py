from types import SimpleNamespace

import pytest

from regiolantern.text import MAX_BODY, body_of, to_comment

from .fakes import message


@pytest.mark.parametrize(
    ("content", "body"),
    [
        ("  plain  ", "plain"),
        ("nice <:pog:123456789012345678> <a:wave:123456789012345678>", "nice :pog: :wave:"),
        ("at <t:0:R>", "at 1970-01-01 00:00 UTC"),
        ("hey @\u200beveryone", "hey @everyone"),
    ],
)
def test_content_becomes_plain_text(content, body):
    assert body_of(message(1, content)) == body


def test_attachments_and_stickers_become_labels():
    files = [SimpleNamespace(content_type=t) for t in ("image/png", "application/pdf", None)]
    assert body_of(message(1, "look", attachments=files)) == "look\n[image] [file] [file]"
    assert body_of(message(1, "", stickers=["s"])) == "[sticker]"


def test_a_long_message_is_cut_to_what_the_site_takes():
    assert len(body_of(message(1, "x" * MAX_BODY))) == MAX_BODY
    cut = body_of(message(1, "x" * (MAX_BODY + 1)))
    assert len(cut) == MAX_BODY and cut.endswith("…")


def test_an_empty_message_is_not_a_comment():
    assert to_comment(message(1, " "), "Nick") is None


def test_ids_are_strings():
    comment = to_comment(message(1234567890123456789), "Nick")
    assert comment["id"] == "1234567890123456789"
    assert comment["author_id"] == "7"

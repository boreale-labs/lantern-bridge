# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What an administrator's message holds beyond its text: the marks, the image, the buttons, the answers, and that
nothing of it is offered or taken while it is off."""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import struct
import zipfile
import zlib
from io import BytesIO
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from lantern.messages import plain_rich
from lantern.models import RatingCap
from lantern.server.message_parts import MessageParts

from lantern_bridge import composer
from lantern_bridge.admin import console, presets
from lantern_bridge.composer import blocks
from lantern_bridge.config import ConfigError, Messages, parse_messages, parse_text
from lantern_bridge.messages import FILE, BridgeMessages
from lantern_bridge.news import NEWS
from test_account_pages import _bridge, _operator, _post, _signed
from test_messages import API, _console, _events

GAME = "0100ABCD00020000"


def _png(width: int = 80, height: int = 64) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    pixels = zlib.compress(b"\0" * (width + 1) * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")


def _stocked(tmp_path: Path, **settings: Any) -> Any:
    """A bridge whose one game is hashed, so that it offers it."""
    app = _bridge(tmp_path, **settings)
    (tmp_path / "games" / "Moss Garden [0100ABCD00020800][v65536].nsp").write_bytes(b"update" * 100)
    for _ in range(3):
        app.state.runtime.cycle(batch=10)
    return app


def _announce(boss: TestClient, **fields: str) -> Any:
    return _post(boss, "/admin/messages/new", "/admin/messages/new", **fields)


def _first(console: TestClient) -> dict[str, Any]:
    return dict(console.get(f"{API}/messages").json()["items"][0])


# -- the text -------------------------------------------------------------------------


def test_the_marks_become_blocks_whose_plain_text_reads_alone() -> None:
    found = blocks("Before:\n- **one**;\n• two\nthen go\n\n# Last\nBye **now**", "Update")
    assert found == [
        {"kind": "heading", "runs": [{"text": "Update"}]},
        {"kind": "paragraph", "runs": [{"text": "Before:"}]},
        {
            "kind": "list",
            "items": [{"runs": [{"text": "one", "bold": True}, {"text": ";"}]}, {"runs": [{"text": "two"}]}],
        },
        {"kind": "paragraph", "runs": [{"text": "then go"}]},
        {"kind": "heading", "runs": [{"text": "Last"}]},
        {"kind": "paragraph", "runs": [{"text": "Bye "}, {"text": "now", "bold": True}]},
    ]
    assert plain_rich(found) == "Update\n\nBefore:\n\n- one;\n- two\n\nthen go\n\nLast\n\nBye now"


@pytest.mark.parametrize(
    "text", ["Hello", "Two\nlines\n\nand more", "2 ** 3 ** 4", "****", "#1 of all", "-5 degrees", "a - b"]
)
def test_a_text_without_a_mark_has_no_blocks(text: str) -> None:
    assert blocks(text) is None


# -- what is offered, and off --------------------------------------------------------------


def test_the_apps_are_told_what_is_on(tmp_path: Path) -> None:
    limits = _console(_bridge(tmp_path)).get("/.well-known/lantern").json()["limits"]
    assert limits["message_levels"] == ["quiet", "info", "important"]
    assert limits["message_image"] == 512 * 1024 and "poster" in limits["message_displays"]
    assert "answer" in limits["message_actions"] and limits["message_rich"] == 32
    assert limits["message_views"] is True


def test_off_the_form_is_a_text_and_nothing_more_is_taken(tmp_path: Path) -> None:
    app = _bridge(tmp_path, messages=Messages(rich=False, views=False))
    boss, console = _operator(app), _console(app)
    assert not [
        k
        for k in console.get("/.well-known/lantern").json()["limits"]
        if k.startswith("message_") and k not in ("message_size", "message_days")
    ]
    page = boss.get("/admin/messages/new").text
    assert (
        'value="important"' in page
        and "data-rich" not in page
        and 'name="display"' not in page
        and 'name="action1"' not in page
    )
    fields = {"title": "T", "display": "poster", "action1": "open_screen", "action1_open_screen": "updates"}
    assert _announce(boss, body="**Plain**", level="important", image="0" * 64, **fields).status_code == 303
    got = _first(console)
    assert got["body"] == "**Plain**" and got["level"] == "important"
    assert not {"rich", "display", "image", "actions"} & set(got)
    assert _announce(boss, body="Hush", level="quiet").status_code == 400
    refused = _announce(boss, body="Look", image_data=base64.b64encode(_png()).decode())
    assert refused.status_code == 400


def test_the_setting_is_on_by_default_and_the_page_changes_it(tmp_path: Path) -> None:
    from test_admin_pages import _settings, _token

    assert parse_text("").messages.rich and not parse_messages({"rich": False}).rich
    with pytest.raises(ConfigError):
        parse_messages({"rich": "yes"})
    client, path = _settings(tmp_path)
    assert re.search(r'name="messages_rich" checked', client.get("/admin/config/messages").text)
    client.post("/admin/config/messages", data={"csrf": _token(client), "name": "Shelf", "messages": "on"})
    found = parse_text(path.read_text(encoding="utf-8")).messages
    assert found.enabled and not found.rich
    news = next(n for n in NEWS if n.id == "rich_messages")
    assert news.on(parse_text("")) and not news.on(parse_text("[messages]\nrich = false\n"))


# -- what is sent ------------------------------------------------------------------------------


def test_an_announcement_with_everything_reaches_a_console(tmp_path: Path) -> None:
    app = _stocked(tmp_path)
    boss, console = _operator(app), _console(app)
    sent = _announce(
        boss,
        title="Moss Garden grew",
        body="First:\r\n- **save**",
        level="important",
        display="poster",
        days="7",
        image_data=base64.b64encode(_png()).decode(),
        action1="get_title",
        action1_get_title="Moss Garden, update [0100abcd00020800]",
        action2="answer",
        action2_answer1="Done",
        action2_answer3="Later",
        action3="link",
        action3_link="https://example.org/notes",
        action3_label="The notes",
    )
    assert sent.status_code == 303, sent.text
    got = _first(console)
    assert got["body"] == "Moss Garden grew\n\nFirst:\n\n- save"
    assert [b["kind"] for b in got["rich"]] == ["heading", "paragraph", "list"]
    assert (got["level"], got["display"]) == ("important", "poster") and got["expires"]
    get, ask, link = got["actions"]
    assert (get["title_id"], get["app_id"], get["name"]) == (GAME, "0100ABCD00020800", "Moss Garden")
    assert ask["choices"] == [{"id": "c1", "label": "Done"}, {"id": "c2", "label": "Later"}]
    assert link["url"] == "https://example.org/notes" and link["label"] == "The notes"
    assert console.get(got["image"]["url"]).content == _png()
    page = boss.get("/admin/messages/sent").text
    assert "<h3>Moss Garden grew</h3>" in page and "<strong>save</strong>" in page and "example.org" in page
    shown = boss.get(f"/admin/messages/image/{got['image']['sha256']}")
    assert shown.content == _png() and shown.headers["content-type"] == "image/png"
    assert boss.get(f"/admin/messages/image/{'0' * 64}").status_code == 404


def test_a_plain_answer_stays_a_plain_text(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, console = _operator(app), _console(app)
    done = _post(
        boss, "/admin/messages/with/lea", "/admin/messages/with/lea", body="It is back.", level="info", display="brief"
    )
    assert done.status_code == 303
    got = _first(console)
    assert got["body"] == "It is back." and got["display"] == "brief" and "rich" not in got and "actions" not in got


@pytest.mark.parametrize(
    ("fields", "said"),
    [
        ({"display": "poster"}, "needs an end"),
        ({"display": "banner", "days": "1", "level": "quiet"}, "quiet message stays"),
        ({"display": "sky"}, "how it is shown"),
        ({"level": "urgent"}, "a priority"),
        ({"action1": "run"}, "a button from the list"),
        ({"action1": "open_screen", "action1_open_screen": "shell"}, "a screen"),
        ({"action1": "answer", "action1_answer1": "Only one"}, "at least two different"),
        ({"action1": "answer", "action1_answer1": "A", "action1_answer2": "A"}, "at least two different"),
        ({"action1": "answer", "action1_answer1": "A", "action1_answer2": "b" * 81}, "too long"),
        (
            {f"action{n}": "answer" for n in (1, 2)} | {f"action{n}_answer{k}": f"{k}" for n in (1, 2) for k in (1, 2)},
            "one question",
        ),
        ({"action1": "link", "action1_link": "http://example.org"}, "https://"),
        ({"action1": "link", "action1_link": "https://me:word@example.org"}, "https://"),
        ({"action1": "open_title", "action1_open_title": "0100000000001000"}, "a game this server offers"),
        ({"action1": "open_homebrew", "action1_open_homebrew": "org.example.none"}, "a homebrew this server offers"),
        ({"image_data": base64.b64encode(b"GIF89a").decode()}, "cannot be used"),
        ({"image_data": "%%%"}, "cannot be used"),
        ({"image_data": base64.b64encode(_png(32, 32)).decode()}, "cannot be used"),
        ({"image": "../../etc/passwd"}, "cannot be used"),
        ({"body": "\n\n".join(["# x"] * 40)}, "Too much formatting"),
    ],
)
def test_a_form_that_is_not_right_is_given_back_with_why(tmp_path: Path, fields: dict[str, str], said: str) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    refused = _announce(boss, **{"body": "Kept text", "author": "Robin", **fields})
    assert refused.status_code == 400
    alert = re.search(r'<p class="error" role="alert">([^<]*)', refused.text)
    assert alert and said in alert[1]
    assert fields.get("body", "Kept text") in refused.text and 'value="Robin"' in refused.text
    assert app.state.runtime.messages.every() == []


def test_a_form_given_back_keeps_its_image_and_its_buttons(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, console = _operator(app), _console(app)
    asked = {"action2": "answer", "action2_answer1": "Yes", "action2_answer2": "No"}
    refused = _announce(boss, body="Look", display="poster", image_data=base64.b64encode(_png()).decode(), **asked)
    sha256 = re.search(r'name="image" value="([0-9a-f]{64})"', refused.text)
    assert sha256 and 'value="Yes"' in refused.text and 'value="No"' in refused.text
    assert re.search(r'value="poster" checked', refused.text)
    assert _announce(boss, body="Look", display="poster", days="1", image=sha256[1], **asked).status_code == 303
    assert _first(console)["image"]["sha256"] == sha256[1]
    assert _announce(boss, body="Again", image=sha256[1], no_image="on").status_code == 303
    assert "image" not in _first(console)


def test_only_the_forms_of_messages_take_a_large_body(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    assert _post(boss, "/admin/messages/rights", "/admin/messages/new", image_data="A" * 9000).status_code == 403
    assert _post(boss, "/admin/messages/preview", "/admin/messages/new", body="é" * 9000).status_code == 200


def test_the_preview_reads_the_marks_and_keeps_nothing(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    shown = _post(
        boss,
        "/admin/messages/preview",
        "/admin/messages/new",
        body="**<b>x</b>**",
        action1="open_screen",
        action1_open_screen="updates",
    ).text
    assert "<strong>&lt;b&gt;x&lt;/b&gt;</strong>" in shown and "See the updates" in shown and "<html" not in shown
    said = _post(boss, "/admin/messages/preview", "/admin/messages/new", body="x", action1="link").text
    assert "https://" in said
    assert app.state.runtime.messages.every() == []


def test_the_preview_is_bold_only_where_a_console_is(tmp_path: Path) -> None:
    boss = _operator(_bridge(tmp_path))

    def shown(**fields: str) -> str:
        return str(_post(boss, "/admin/messages/preview", "/admin/messages/new", **fields).text)

    page = shown(title="Привет, été", body="**the pack** and **パック**")
    assert '<p class="title">Привет, été</p>' in page and '<p class="head">' in page
    assert "<strong>the pack</strong>" in page and "<strong>パック" not in page and "パック" in page
    page = shown(title="雪山 1.4.0", body="x")
    assert '<p class="title flat">雪山 1.4.0</p>' in page and '<p class="head flat">' in page


def test_the_preview_cuts_a_long_text_as_the_list_does() -> None:
    def said(text: str, bold: bool = False) -> dict[str, Any]:
        return {"kind": "paragraph", "runs": [{"text": text, **({"bold": True} if bold else {})}]}

    short = [said("one"), said("two", True)]
    assert console.excerpt(short, False) == (short, False)
    nine = [said(str(n)) for n in range(9)]
    assert console.excerpt(nine, False) == (nine, False)
    assert console.excerpt([*nine, said("more")], False) == (nine, True)
    assert console.excerpt(nine, True) == (nine[:5], True)
    long, cut = console.excerpt([said("a" * 1000, True)], False)
    assert cut and long == [said("a" * (9 * 62 - 1) + "…", True)]
    wide, cut = console.excerpt([said("雪" * 1000)], False)
    assert cut and len(wide[0]["runs"][0]["text"]) == (9 * 62 - 1) // 2 + 1
    items: dict[str, Any] = {"kind": "list", "items": [{"runs": [{"text": str(n)}]} for n in range(12)]}
    kept, cut = console.excerpt([items], False)
    assert cut and len(kept[0]["items"]) == 9 and items["items"][11]["runs"][0]["text"] == "11"


def test_the_fields_find_the_games_the_server_offers(tmp_path: Path) -> None:
    boss = _operator(_stocked(tmp_path))

    def find(kind: str, q: str) -> list[str]:
        return list(boss.get("/admin/messages/find", params={"kind": kind, "q": q}).json())

    assert find("open_title", "moss") == [f"Moss Garden [{GAME}]"]
    assert find("get_title", "moss") == [f"Moss Garden [{GAME}]", "Moss Garden, update [0100ABCD00020800]"]
    assert find("open_title", "nothing") == [] and find("open_homebrew", "") == []


# -- the account's side ---------------------------------------------------------------------------


def _asked(app: Any, **more: Any) -> str:
    lantern = app.state.admin_pages.lantern
    actions = [
        {"kind": "answer", "choices": [{"id": "c1", "label": "Done"}, {"id": "c2", "label": "Later"}]},
        {"kind": "link", "url": "https://example.org/a"},
        {"kind": "open_screen", "screen": "updates"},
        {"kind": "open_screen", "screen": "telemetry"},
    ]
    return str(
        lantern.write_message("Did it work?", everyone=True, actions=more.pop("actions", actions[:3]), **more).id
    )


def test_a_person_answers_on_their_page_and_the_operator_sees_who(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    asked = _asked(app)
    boss, lea = _operator(app), _signed(app)
    page = lea.get("/account/messages").text
    assert 'value="c1"' in page and 'rel="noreferrer noopener"' in page and "example.org" in page
    assert "See the updates" not in page  # a screen of the apps alone
    assert "0 of 2 answered" in boss.get("/admin/messages/sent").text  # zoe, a guest, cannot answer
    for choice in ("c2", "c1"):
        done = _post(lea, f"/account/messages/{asked}/answer", "/account/messages", choice=choice)
        assert done.status_code == 303
    assert re.search(r'value="c1" aria-pressed="true"', lea.get("/account/messages").text)
    seen = boss.get("/admin/messages/sent").text
    assert "1 of 2 answered" in seen and re.search(r"/messages/with/lea[^>]*>lea</a></td>.*?>Done</td>", seen)
    assert re.search(r">Done</span><progress[^>]*></progress><span[^>]*>1<", seen)
    assert _first(_console(app))["actions"][0]["chosen"] == "c1"  # the same for the person's consoles
    assert _post(lea, f"/account/messages/{asked}/answer", "/account/messages", choice="c9").status_code == 400
    zoe = _signed(app, "zoe", "203.0.113.10")
    assert _post(zoe, f"/account/messages/{asked}/answer", "/account/messages", choice="c1").status_code == 403


def test_an_image_is_for_who_has_the_message(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    lantern = app.state.admin_pages.lantern
    sha256 = lantern.keep_message_image(_png())
    lantern.write_message("For you", user="lea", image=sha256)
    lea, tom = _signed(app), _signed(app, "tom", "203.0.113.10")
    path = f"/account/messages/image/{sha256}"
    assert path in lea.get("/account/messages").text and lea.get(path).content == _png()
    assert lea.get(path).headers["cache-control"] == "no-store"
    assert tom.get(path).status_code == 404


def test_a_quiet_message_counts_nowhere_and_is_read_all_the_same(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lantern = app.state.admin_pages.lantern
    lantern.write_message("Psst", user="lea", level="quiet")
    lea = _signed(app)
    space, user = app.state.admin_pages.space, app.state.accounts.user("lea")
    assert space.unread(user) == 0
    lantern.write_message("Hello", user="lea")
    assert space.unread(user) == 1
    assert "Psst" in lea.get("/account/messages").text
    assert lantern.message_counts("lea")[1] == 0


def test_a_child_does_not_get_a_button_above_their_age(tmp_path: Path) -> None:
    app = _stocked(tmp_path)
    app.state.accounts.update_user("lea", rating_cap=RatingCap(age=7, unrated="hide"))
    lantern = app.state.admin_pages.lantern
    lantern.write_message("New", user="lea", actions=[{"kind": "open_title", "platform": "switch", "title_id": GAME}])
    assert "actions" not in _first(_console(app))
    assert "Moss Garden" not in _signed(app).get("/account/messages").text


# -- what is kept, and for how long --------------------------------------------------------------------


def _images(state: Path) -> int:
    with sqlite3.connect(state / FILE) as db:
        found = db.execute("SELECT COUNT(*) FROM message_images").fetchone()[0]
    db.close()
    return int(found)


def test_an_image_goes_with_its_last_message(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lantern, state = app.state.admin_pages.lantern, tmp_path / "state"
    lantern.write_message("For you", user="lea", image=lantern.keep_message_image(_png()))
    lantern.keep_message_image(_png(100, 100))  # of a form that may still be sent
    assert _images(state) == 2
    app.state.accounts.delete_user("lea")
    assert _images(state) == 1


def test_an_image_never_sent_goes_after_a_day_even_while_messages_are_off(tmp_path: Path) -> None:
    from lantern.server.messages import StoredImage

    store = BridgeMessages(tmp_path)
    store.keep_image(StoredImage("a" * 64, "image/png", 80, 64, 3), b"png", "2020-01-01T00:00:00Z")
    store.tidy(90)
    assert store.image("a" * 64) is None
    store.close()


def test_the_copy_of_an_account_holds_the_whole_message(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lantern = app.state.admin_pages.lantern
    asked = _asked(
        app,
        image=lantern.keep_message_image(_png()),
        display="brief",
        rich=[{"kind": "paragraph", "runs": [{"text": "Did it "}, {"text": "work?", "bold": True}]}],
    )
    lea = _signed(app)
    _post(lea, f"/account/messages/{asked}/answer", "/account/messages", choice="c2")
    copy = lea.get("/account/export")
    with zipfile.ZipFile(BytesIO(copy.content)) as archive:
        message = json.loads(archive.read("account.json"))["messages"][0]
        assert archive.read(message["image"]) == _png()
    assert message["answer"] == "c2" and message["display"] == "brief"
    assert message["rich"][0]["runs"][1]["bold"] and len(message["actions"]) == 3
    assert _events(app, "message_sent") == []  # an answer is another line of the journal


# -- the visual editor --------------------------------------------------------------------------


def test_a_sign_typed_for_what_it_is_stays_a_sign() -> None:
    typed = {"escaped": "1", "body": "\\# five \\*\\*stars\\*\\*\n\n- a \\\\ b\n- **c \\* d**"}
    found = composer.read_blocks(composer.typed_text(typed))
    assert found[0] == {"kind": "paragraph", "runs": [{"text": "# five **stars**"}]}
    assert [i["runs"] for i in found[1]["items"]] == [[{"text": "a \\ b"}], [{"text": "c * d", "bold": True}]]
    assert composer.typed_text({"body": "a \\* b"}) == "a \\* b"  # typed without the editor, a backslash is one
    plain = composer.compose({**typed, "body": "2 \\* 3"}, MessageParts(), cast("composer.Shelf", None))
    assert plain["body"] == "2 * 3" and "rich" not in plain


def test_all_that_is_missing_is_said_at_once_and_the_rest_is_still_shown(tmp_path: Path) -> None:
    boss = _operator(_stocked(tmp_path))

    def look(**fields: str) -> str:
        return str(_post(boss, "/admin/messages/preview", "/admin/messages/new", **fields).text)

    shown = look(body="Kart **night**", display="banner", action1="link", action2="answer", to="one")
    assert re.findall(r'class="is-todo" data-field="(\w+)"', shown) == ["user", "days", "action1", "action2"]
    assert "<strong>night</strong>" in shown and "Ready to send" not in shown
    assert re.search(r'data-view="banner">', shown) and re.search(r'data-view="list" hidden>', shown)
    fine = look(body="Hello", display="poster", days="1", action1="get_title", action1_get_title=f"[{GAME}]")
    assert "Ready to send" in fine and "each person&#39;s agreement" in fine and "Get Moss Garden" in fine
    assert "is-todo" not in fine and "People have to scroll" in look(body="long " * 120, display="poster", days="1")
    assert 'data-field="body"' in look(body="é" * 3000) and 'data-size="6000"' in look(body="é" * 3000)
    assert "Write a title or a text first." in look()


def test_the_editor_opens_for_a_person_and_goes_on_with_an_answer(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, console = _operator(app), _console(app)
    page = boss.get("/admin/messages/new?to=lea").text
    assert "Send to lea" in page and "data-given" not in page
    assert "Send to lea" not in boss.get("/admin/messages/new?to=nobody").text
    begun = {"to": "one", "user": "lea", "body": "**Hi**"}
    opened = _post(boss, "/admin/messages/new", "/admin/messages/with/lea", open="1", **begun)
    assert opened.status_code == 303
    draft = boss.get(opened.headers["location"]).text
    assert "<p><strong>Hi</strong></p></template>" in draft and "Send to lea" in draft
    assert app.state.runtime.messages.every() == []
    nobody = _post(boss, "/admin/messages/new", "/admin/messages/new", **{**begun, "user": "nobody"})
    assert nobody.status_code == 400 and "Choose who receives it." in nobody.text
    sent = _post(boss, "/admin/messages/new", "/admin/messages/new", **begun)
    assert sent.headers["location"].endswith("/admin/messages/with/lea?m=message_sent")
    assert _first(console)["body"] == "Hi"
    assert boss.post("/admin/messages", data={"body": "x"}).status_code == 405


def test_the_text_has_an_id_that_is_not_its_name(tmp_path: Path) -> None:
    """The editor takes the id away from the text area; Firefox then no longer finds a field named the same."""
    page = _operator(_stocked(tmp_path)).get("/admin/messages/new").text
    area = re.search(r"<textarea[^>]*>", page)
    assert area is not None and 'name="body"' in area[0] and 'id="body"' not in area[0]

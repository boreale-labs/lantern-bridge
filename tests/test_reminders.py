# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Writing again to who did not see or answer a message: who may be told so, who is never guessed, and by whose hand."""

from __future__ import annotations

import json
import re
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from lantern_bridge.conditions import RuleError, dumps, loads
from lantern_bridge.config import Messages, TelemetryPlan
from lantern_bridge.fleet import FIELDS
from lantern_bridge.reminders import ALL_FIELDS, about, mixes, readable
from test_account_pages import _bridge, _operator, _signed
from test_messages import API
from test_targeting import WHERE, _drawn, _firmware, _form, _got, _people
from test_telemetry import API as TELEMETRY
from test_telemetry import CONSOLE, SHELF, _document, _full, _send
from test_views import _agree, _saw

SENT = "/admin/messages/sent"
ASK = [{"kind": "answer", "choices": [{"id": "c1", "label": "Yes"}, {"id": "c2", "label": "No"}]}]


def _rule(*rows: tuple[str, str], match: str = "all") -> dict[str, str]:
    conditions = [{"field": f, "operator": "eq", "value": v} for f, v in rows]
    return {"filter": dumps(loads(_text(conditions, match), ALL_FIELDS))}


def _text(conditions: list[dict[str, Any]], match: str = "all") -> str:
    return json.dumps({"schema": 1, "match": match, "conditions": conditions})


def _announce(app: Any, text: str = "Kart night on Friday?", **more: Any) -> str:
    return str(app.state.admin_pages.lantern.write_message(text, everyone=True, **more).id)


def _answer(console: TestClient, ident: str, choice: str) -> None:
    assert console.put(f"{API}/messages/{ident}/answer", json={"schema": 1, "choice": choice}).status_code < 300


def _chosen(boss: TestClient, asked: dict[str, str]) -> tuple[int, set[str]]:
    page = boss.get(WHERE, params=asked).text
    found = re.search(r"Consoles chosen: (\d+)", page)
    return int(found[1]) if found else 0, set(re.findall(r"<strong>(\w+)</strong> · ", page))


def _buttons(page: str) -> dict[str, str]:
    row = re.search(r'<p class="chips reminders">(.*?)</p>', page, re.S)
    return {
        unescape(text): unescape(href)
        for href, text in re.findall(r'href="([^"]+)">([^<]+)</a>', row[1] if row else "")
    }


# -- who is said not to have seen it --------------------------------------------------------------


def test_not_seen_is_only_who_shares_their_views_since_before_it_was_sent(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="22.1.0", mia="22.1.0", ada="22.1.0")
    for name in ("lea", "tom"):
        _agree(people[name])
    ident = _announce(app)
    store = app.state.runtime.messages
    store.share_views("ada", True)  # after it was sent
    store._handled["views"]["ada"] = "2999-01-01T00:00:00Z"
    _saw(people["lea"], ident)
    boss = _operator(app)
    assert _chosen(boss, _rule((f"seen:{ident}", "no"))) == (1, {"tom"})
    assert _chosen(boss, _rule((f"seen:{ident}", "yes"))) == (1, {"lea"})
    page = boss.get(WHERE, params=_rule((f"seen:{ident}", "no"))).text
    assert "Kart night on Friday?: not seen" in unescape(page) and "2 did not say what is asked" in page
    _agree(people["tom"], False)  # stopped: from "not seen" to not known
    assert _chosen(boss, _rule((f"seen:{ident}", "no"))) == (0, set())


def test_who_did_not_agree_to_be_chosen_is_never_reminded(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="22.1.0")
    for console in people.values():
        _agree(console)
    _send(people["tom"], uses=["view", "statistics"], system=_firmware("22.1.0"))
    _announce(app)
    boss = _operator(app)
    page = boss.get(SENT).text
    assert "2 not yet" in " ".join(re.sub(r"<[^>]+>", " ", page).split())
    assert list(_buttons(page)) == ["Write to those who have not seen it (1)"]
    assert "agreed to be chosen for a message" in page


def test_an_account_it_was_not_sent_to_is_not_one_that_has_not_seen_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0")
    _agree(people["lea"])
    ident = _announce(app, actions=ASK)
    late = _people(app, tom="22.1.0")["tom"]
    _agree(late)
    boss = _operator(app)
    for field in ("seen", "answered"):
        assert _chosen(boss, _rule((f"{field}:{ident}", "no"))) == (1, {"lea"}), field


def test_answers_are_known_whoever_shares_their_views(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="22.1.0", mia="22.1.0")
    ident, plain = _announce(app, actions=ASK), _announce(app, "The server stops on Saturday")
    _answer(people["lea"], ident, "c1")
    _answer(people["tom"], ident, "c2")
    boss = _operator(app)
    assert _chosen(boss, _rule((f"answered:{ident}", "no"))) == (1, {"mia"})
    assert _chosen(boss, _rule((f"answered:{ident}", "yes"))) == (2, {"lea", "tom"})
    assert _chosen(boss, _rule((f"answer:{ident}", "c1"))) == (1, {"lea"})
    assert _chosen(boss, _rule((f"answered:{plain}", "no"))) == (0, set()), "it asked nothing"
    buttons = _buttons(boss.get(SENT, params={"of": ident}).text)
    assert list(buttons) == [
        "Write to those who have not answered (1)",
        "Write to those who answered Yes (1)",
        "Write to those who answered No (1)",
    ]
    assert "answered Yes" in unescape(boss.get(buttons["Write to those who answered Yes (1)"]).text)


# -- a reminder of a message that was itself for chosen consoles ----------------------------------------


def test_a_reminder_of_a_chosen_message_is_for_the_consoles_it_was_for(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="22.1.0")
    for console in people.values():
        _agree(console)
    other = _full(app, name="Bedroom")  # of lea, on a newer system: the message is not for it
    where = f"{TELEMETRY}/{'B' * len(CONSOLE)}/{SHELF}?platform=switch"
    uses = ["view", "statistics", "messages"]
    assert other.put(where, json=_document(uses=uses, system=_firmware("23.0.1"))).status_code == 201
    boss = _operator(app)
    assert boss.post(WHERE, data=_form(_drawn(boss))).headers["location"].endswith("m=message_sent")
    _saw(people["tom"], _got(people["tom"])[0]["id"])
    (link,) = _buttons(boss.get(SENT).text).values()
    page = boss.get(link).text
    assert "Consoles chosen: 1 · accounts: 1" in page and "s console" in page and "Bedroom" not in page
    asked = {k: v[0] for k, v in parse_qs(urlsplit(link).query).items()}
    form = _form(_drawn(boss, asked), body="Did you see it?")
    assert boss.post(WHERE, data=form).headers["location"].endswith("m=message_sent")
    assert _got(people["lea"])[0]["body"] == "Did you see it?" and len(_got(people["tom"])) == 1


def test_who_saw_it_while_the_reminder_was_written_does_not_get_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="22.1.0")
    for console in people.values():
        _agree(console)
    ident = _announce(app)
    boss = _operator(app)
    asked = _rule((f"seen:{ident}", "no"))
    form = _form(_drawn(boss, asked))
    _saw(people["lea"], ident)
    again = boss.post(WHERE, data=form)
    assert again.status_code == 409 and "not the same any more" in again.text
    assert boss.post(WHERE, data=_form(again.text)).headers["location"].endswith("m=message_sent")
    assert len(_got(people["lea"])) == 1 and len(_got(people["tom"])) == 2


# -- what the pages must not tell ------------------------------------------------------------------------


def test_with_another_filter_who_is_not_to_be_named_is_not_even_looked_at(tmp_path: Path) -> None:
    """The page of a message names who answered it: one more filter would say what the console of that person holds."""
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="22.1.0")
    _send(people["tom"], uses=["messages"], system=_firmware("22.1.0"))
    one, two = _announce(app, actions=ASK), _announce(app, "Another?", actions=ASK)
    _answer(people["tom"], one, "c1")
    boss = _operator(app)
    alone = boss.get(WHERE, params=_rule((f"answer:{one}", "c1"))).text
    assert "Consoles chosen: 1" in alone and "Chosen but not named: 1." in alone and "<strong>tom" not in alone
    for more in (("firmware", "22.1.0"), ("firmware", "9.9.9"), (f"answered:{two}", "no")):
        page = boss.get(WHERE, params=_rule((f"answer:{one}", "c1"), more)).text
        assert "Consoles chosen" not in page and "would say who they are: 1." in page, more
        joined = boss.get(WHERE, params=_rule((f"answer:{one}", "c1"), more, match="any")).text
        assert "Chosen but not named" not in joined, more
    # lea agreed to be seen: she is still chosen by both
    assert _chosen(boss, _rule((f"answered:{one}", "no"), ("firmware", "22.1.0"))) == (1, {"lea"})


def test_only_the_page_that_writes_reads_what_was_seen(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0")
    _agree(people["lea"])
    asked = _rule((f"seen:{_announce(app)}", "no"))
    boss = _operator(app)
    assert "cannot be read" in boss.get("/admin/statistics/consoles", params=asked).text
    with pytest.raises(RuleError):
        loads(asked["filter"], FIELDS)


@pytest.mark.parametrize(
    "row",
    [
        {"field": "seen:m_1", "operator": "ne", "value": "yes"},
        {"field": "seen:m_1", "operator": "present"},
        {"field": "seen:m_1", "operator": "eq", "value": "maybe"},
        {"field": "seen:m 1", "operator": "eq", "value": "no"},
        {"field": "read:m_1", "operator": "eq", "value": "no"},
    ],
)
def test_what_the_pages_do_not_write_chooses_nobody(tmp_path: Path, row: dict[str, Any]) -> None:
    app = _bridge(tmp_path)
    _people(app, lea="22.1.0")
    page = _operator(app).get(WHERE, params={"filter": _text([row])}).text
    assert "nobody is chosen" in page and "Consoles chosen" not in page


def test_what_a_rule_asks_of_messages_is_found_in_its_groups() -> None:
    inner = {
        "match": "any",
        "conditions": [
            {"field": "seen:m_1", "operator": "eq", "value": "no"},
            {"field": "answered:m_1", "operator": "eq", "value": "no"},
        ],
    }
    one = loads(_text([inner]), ALL_FIELDS)
    assert list(about(one)) == ["m_1"] and not mixes(one) and readable(one)
    assert mixes(loads(_text([inner, {"field": "model", "operator": "eq", "value": "Switch"}]), ALL_FIELDS))
    assert mixes(loads(_text([inner, {"field": "seen:m_2", "operator": "eq", "value": "no"}]), ALL_FIELDS))
    assert about(None) == {} and not mixes(None) and readable(None)


# -- the form, the settings, and what is gone ------------------------------------------------------------


def test_the_form_adds_a_message_to_the_filters(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _agree(_people(app, lea="22.1.0")["lea"])
    ident, boss = _announce(app), _operator(app)
    page = boss.get(WHERE).text
    assert f'<option value="{ident}">Kart night on Friday?' in page and 'value="not_seen"' in page
    moved = boss.get(WHERE, params={"message": ident, "op": "not_seen"}, follow_redirects=False)
    assert moved.status_code == 303
    more = boss.get(moved.headers["location"]).text
    assert "Consoles chosen: 1" in more and "Add a filter" in more, "others can still be added"
    for odd in ({"message": ident, "op": "x"}, {"message": "a b", "op": "seen"}):
        answer = boss.get(WHERE, params=odd)
        assert answer.status_code == 200 and "This filter cannot be read" in answer.text


@pytest.mark.parametrize(
    ("settings", "left"),
    [
        ({"messages": Messages(views=False)}, ["Write to those who have not answered (1)"]),
        ({"telemetry": TelemetryPlan(messages=False)}, []),
        ({"telemetry": TelemetryPlan(enabled=False)}, []),
    ],
)
def test_turned_off_there_is_no_such_button(tmp_path: Path, settings: dict[str, Any], left: list[str]) -> None:
    app = _bridge(tmp_path, **settings)
    lea = _full(app)
    _send(lea, uses=["view", "statistics", "messages"], system=_firmware("22.1.0"))
    _announce(app, actions=ASK)
    boss = _operator(app)
    page = boss.get(SENT).text
    assert list(_buttons(page)) == left and ("A reminder is always" in page) is bool(left)
    assert 'value="not_seen"' not in boss.get(WHERE).text


def test_a_message_that_is_gone_chooses_nobody(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _agree(_people(app, lea="22.1.0")["lea"])
    ident, boss = _announce(app), _operator(app)
    app.state.runtime.messages.purge("2999-01-01T00:00:00Z", "2999-01-01T00:00:00Z")
    page = boss.get(WHERE, params=_rule((f"seen:{ident}", "no"))).text
    assert "Consoles chosen" not in page and "A message no longer kept: not seen" in page
    alone = app.state.admin_pages.lantern.write_message("To you alone", user="lea")
    assert _chosen(boss, _rule((f"seen:{alone.id}", "no"))) == (0, set()), "a conversation is not a sending"


def test_the_person_is_told_before_they_agree(tmp_path: Path) -> None:
    for name in ("on", "off"):
        (tmp_path / name).mkdir()
    said = "write again to you when you have not seen one"
    assert said in _signed(_bridge(tmp_path / "on")).get("/account/messages").text
    off = _bridge(tmp_path / "off", telemetry=TelemetryPlan(messages=False))
    assert said not in _signed(off).get("/account/messages").text

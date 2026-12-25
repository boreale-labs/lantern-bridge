# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Who is told of a maintenance: one notice, another when its time changes, and its end for those it stopped alone."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator, Mapping
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lantern_bridge.admin import maintenance_page
from lantern_bridge.admin.i18n import LANGUAGES, counter
from lantern_bridge.complete import _settle_maintenance
from lantern_bridge.composer import ComposeError
from lantern_bridge.maintenance import FILE, WARN, Keeper
from lantern_bridge.maintenance_notices import SETTLED, Herald
from lantern_bridge.notices import (
    ACCOUNT,
    APP,
    BACK,
    BEGUN,
    DUE,
    ENDING,
    LIMIT,
    MOVED,
    OFF,
    OPERATOR,
    PLANNED,
    Notices,
    NoticeStore,
    Quiet,
    Reader,
    passed,
    span,
    told_text,
    words,
)
from test_account_pages import _bridge, _console, _pair, _post, _signed
from test_api_writing import _do
from test_api_writing import _open as _writable
from test_feeds import _app as _with_feeds
from test_feeds import _ids, _made, _titles
from test_mail_choices import _ready, _said
from test_maintenance import _run

HOUR, DAY = 3600.0, 86400.0
LEA = Reader(ACCOUNT, "lea", "2026-12-01T00:00:00Z")
ZOE = Reader(ACCOUNT, "zoe", "2026-12-01T00:00:00Z")
TOM = Reader(OPERATOR, "tom", "1.0")
LATER = 10**11  # past every wait


class _Channel:
    key, label = "push", "On my devices"

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, str]]] = []

    def ready(self, who: Reader) -> bool:
        return True

    def send(self, who: Reader, subject: str, facts: Mapping[str, str], key: str) -> None:
        assert subject == "maintenance"
        self.sent.append((who.name, dict(facts)))


class Desk:
    """A keeper on a clock of its own, two people and an operator who want to hear of a maintenance."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.now = folder, float(int(time.time()))
        self.start = self.now + 3 * DAY
        self.hooks: list[str] = []
        self.channel = _Channel()
        self.open()
        for who in (LEA, ZOE, TOM):
            self.notices.set(who, "maintenance", "push", True)

    def open(self) -> None:
        """The bridge starts, or starts again."""
        self.keeper = Keeper(self.folder, clock=lambda: self.now)
        self.notices = Notices(NoticeStore(self.folder / "notices.sqlite3"))
        self.notices.register(self.channel)
        self.keeper.herald = Herald(
            self.keeper,
            self.notices,
            account=lambda name: SimpleNamespace(name=name, created=LEA.created),  # type: ignore[arg-type, return-value]
            hook=lambda event, item: self.hooks.append(event.removeprefix("maintenance.")),
        ).turn

    def close(self) -> None:
        self.keeper.store.close()
        self.notices.store.close()

    def at(self, now: float, *, leave: bool = True) -> list[tuple[str, str]]:
        """The bridge looks at the clock then, and again once it is sure; what leaves."""
        for self.now in (now, now + SETTLED):
            self.keeper.turn()
        return self.leave() if leave else []

    def leave(self) -> list[tuple[str, str]]:
        self.notices.turn(LATER)
        out, self.channel.sent = self.channel.sent, []
        return sorted((name, facts["what"]) for name, facts in out)

    def lines(self, who: Reader = LEA) -> list[str]:
        return [line.facts["what"] for line in self.notices.store.lines(who)]


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    made = Desk(tmp_path)
    yield made
    made.close()


def _both(what: str) -> list[tuple[str, str]]:
    return [("lea", what), ("zoe", what)]


# -- the people ------------------------------------------------------------------------------------------------------


def test_a_maintenance_is_told_once_a_day_before(desk: Desk) -> None:
    desk.keeper.plan(desk.start, desk.start + HOUR)
    assert desk.at(desk.now) == [] and desk.at(desk.start - DAY - 2 * SETTLED) == []
    assert desk.at(desk.start - DAY) == _both(PLANNED)
    assert desk.at(desk.start - HOUR) == [] and desk.at(desk.start) == []
    assert desk.lines() == [PLANNED]


def test_one_that_begins_now_is_told_then(desk: Desk) -> None:
    desk.keeper.plan(lasts=HOUR)
    assert desk.at(desk.now) == _both(BEGUN)


def test_the_operator_chooses_when_people_are_told_or_that_they_are_not(desk: Desk) -> None:
    desk.keeper.plan(desk.start, desk.start + HOUR, warn=3600)
    assert desk.at(desk.start - 2 * HOUR) == [] and desk.at(desk.start - HOUR) == _both(PLANNED)
    desk.keeper.stop()
    assert desk.at(desk.now) == _both(OFF)
    desk.keeper.plan(lasts=HOUR, warn=None)
    desk.keeper.waited.add("lea")
    assert desk.at(desk.now) == []
    desk.keeper.stop()
    assert desk.at(desk.now) == [] and desk.lines() == [OFF]


def test_who_did_not_choose_it_is_told_nothing(desk: Desk) -> None:
    desk.notices.set(ZOE, "maintenance", "push", False)
    desk.keeper.waited.add("zoe")
    desk.keeper.plan(lasts=HOUR)
    assert desk.at(desk.now) == [("lea", BEGUN)]
    desk.keeper.stop()
    assert desk.at(desk.now) == []


def test_what_an_operator_corrects_at_once_is_told_once(desk: Desk) -> None:
    start = desk.now + HOUR
    desk.keeper.plan(start, start + HOUR)
    desk.keeper.turn()
    desk.now += SETTLED / 2
    desk.keeper.plan(start + HOUR, start + 2 * HOUR)
    desk.keeper.turn()
    desk.now += SETTLED / 2
    desk.keeper.turn()
    assert desk.leave() == []
    assert desk.at(desk.now) == _both(PLANNED)
    desk.keeper.stop()
    desk.at(desk.now)
    desk.keeper.plan(lasts=HOUR)  # opened again before anybody was told
    desk.keeper.turn()
    desk.keeper.stop()
    assert desk.at(desk.now) == []


def test_another_time_takes_the_place_of_the_first_notice(desk: Desk) -> None:
    desk.keeper.plan(desk.start, desk.start + HOUR)
    desk.at(desk.start - DAY)
    desk.keeper.plan(desk.start + 2 * HOUR, desk.start + 3 * HOUR)
    assert desk.at(desk.now) == _both(MOVED)
    assert desk.lines() == [MOVED]
    assert float(desk.notices.store.lines(LEA)[0].facts["start"]) == desk.start + 2 * HOUR


@pytest.mark.parametrize(("start", "end", "told"), [(240, 0, 0), (300, 0, 1), (0, 840, 0), (0, 900, 1), (0, None, 1)])
def test_a_few_minutes_more_are_not_told(desk: Desk, start: int, end: int | None, told: int) -> None:
    desk.keeper.plan(desk.start, desk.start + HOUR)
    desk.at(desk.start - DAY)
    desk.keeper.plan(desk.start + start, None if end is None else desk.start + HOUR + end)
    assert desk.at(desk.now) == _both(MOVED) * told


def test_small_steps_add_up(desk: Desk) -> None:
    desk.keeper.plan(lasts=HOUR)
    desk.at(desk.now)
    heard = []
    for _ in range(3):
        desk.keeper.extend(600)
        heard.append(len(desk.at(desk.now)))
    assert heard == [0, 2, 0]


def test_a_change_before_anybody_was_told_tells_nothing(desk: Desk) -> None:
    desk.keeper.plan(desk.start, desk.start + HOUR)
    desk.at(desk.now)
    desk.keeper.plan(desk.start + DAY, desk.start + DAY + HOUR)
    assert desk.at(desk.now) == []
    desk.keeper.stop()
    assert desk.at(desk.now) == [] and desk.lines() == []


def test_one_called_off_is_said_to_those_who_knew(desk: Desk) -> None:
    desk.keeper.plan(desk.start, desk.start + HOUR)
    desk.at(desk.start - DAY)
    late = Reader(ACCOUNT, "tim", "2026-12-02T00:00:00Z")
    desk.notices.set(late, "maintenance", "push", True)
    desk.keeper.stop()
    assert desk.at(desk.now) == _both(OFF) and desk.lines() == [OFF]


def test_its_end_is_told_to_those_whose_console_waited(desk: Desk) -> None:
    desk.keeper.plan(lasts=HOUR)
    desk.at(desk.now)
    desk.keeper.waited.add("zoe")
    end = desk.keeper.window.end if desk.keeper.window else 0.0
    assert desk.at(desk.now) == []
    desk.keeper.herald()
    desk.now = end or 0.0
    desk.keeper.turn()
    assert desk.leave() == []  # it may begin again at once
    assert desk.at(desk.now) == [("zoe", BACK)] and desk.lines(ZOE) == [BACK] and desk.lines() == [BEGUN]
    desk.keeper.plan(lasts=HOUR)
    assert desk.at(desk.now) == _both(BEGUN)
    desk.keeper.stop()
    assert desk.at(desk.now) == []  # who waited the last time did not this time


def test_nobody_is_told_it_is_over_while_another_one_is_under_way(desk: Desk) -> None:
    desk.keeper.plan(lasts=HOUR)
    desk.at(desk.now)
    desk.keeper.waited.add("lea")
    desk.keeper.turn()
    desk.keeper.stop()
    desk.keeper.plan(lasts=HOUR)
    assert BACK not in [what for _, what in desk.at(desk.now)]
    desk.keeper.stop()
    assert desk.at(desk.now) == [("lea", BACK)]


def test_what_waits_for_the_end_of_the_quiet_hours_says_what_is_so_by_then(desk: Desk) -> None:
    start = desk.now + HOUR
    desk.keeper.plan(start, start + HOUR)
    desk.at(desk.now, leave=False)
    desk.keeper.plan(start + HOUR, start + 2 * HOUR)
    desk.at(desk.now, leave=False)
    assert desk.lines() == [PLANNED]  # nobody knew of the first hour
    desk.at(start + HOUR, leave=False)
    assert desk.lines() == [BEGUN]
    desk.keeper.stop()
    assert desk.at(desk.now) == []


def test_one_called_off_before_the_notice_left_is_not_told(desk: Desk) -> None:
    desk.keeper.plan(desk.now + HOUR, desk.now + 2 * HOUR)
    desk.at(desk.now, leave=False)
    desk.keeper.stop()
    assert desk.at(desk.now) == [] and desk.lines() == []


def test_a_restart_tells_nothing_twice_and_forgets_nothing(desk: Desk) -> None:
    desk.keeper.plan(lasts=HOUR)
    desk.keeper.waited.add("lea")
    assert desk.at(desk.now) == _both(BEGUN)
    desk.close()
    desk.open()
    assert desk.at(desk.now) == [] and desk.hooks == ["started"]
    desk.close()
    desk.open()
    assert desk.at(desk.now + 2 * HOUR) == [("lea", BACK)] and desk.hooks == ["started", "ended"]
    desk.close()
    desk.open()
    assert desk.at(desk.now) == [] and desk.hooks == ["started", "ended"]


def test_what_was_over_long_before_the_bridge_came_back_is_told_to_nobody(desk: Desk) -> None:
    desk.keeper.plan(lasts=HOUR)
    desk.keeper.waited.add("lea")
    desk.at(desk.now)
    desk.close()
    desk.open()
    assert desk.at(desk.now + 2 * DAY) == []


# -- the operators ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("resume", "what"), [(True, ENDING), (False, DUE)])
def test_an_operator_hears_of_the_end_ten_minutes_before(desk: Desk, resume: bool, what: str) -> None:
    desk.keeper.plan(lasts=2 * HOUR, resume=resume, warn=None)
    end = desk.now + 2 * HOUR
    assert desk.at(end - 720) == [] and desk.at(end - 600) == [("tom", what)] and desk.at(end - 480) == []
    desk.keeper.extend(HOUR)
    assert desk.at(desk.now) == [] and desk.at(end + HOUR - 600) == [("tom", what)]


def test_a_short_one_does_not_remind_and_one_without_an_end_does_before_the_longest(desk: Desk) -> None:
    desk.keeper.plan(lasts=1200, warn=None)
    assert desk.at(desk.now + 700) == []
    desk.keeper.stop()
    desk.at(desk.now)
    began = desk.now
    desk.keeper.plan(warn=None)
    assert desk.at(began + 22 * HOUR) == [] and desk.at(began + 23 * HOUR) == [("tom", LIMIT)]
    assert desk.at(began + 23 * HOUR + 600) == []


# -- other programs --------------------------------------------------------------------------------------------------


def test_the_webhooks_follow_it_whoever_changes_it(desk: Desk) -> None:
    desk.keeper.plan(desk.start, desk.start + HOUR, warn=None)
    desk.keeper.turn()
    other = Keeper(desk.folder, clock=lambda: desk.now)  # the command line
    other.plan(desk.start + 60, desk.start + HOUR, warn=None)
    desk.keeper.turn()
    desk.now = desk.start + 60
    desk.keeper.turn()
    other.stop()
    desk.keeper.turn()
    other.plan(desk.start + DAY)
    desk.keeper.turn()
    other.stop()
    desk.keeper.turn()
    desk.keeper.turn()
    other.store.close()
    assert desk.hooks == ["planned", "changed", "started", "ended", "planned", "cancelled"]


def test_without_notices_the_webhooks_go_on(desk: Desk) -> None:
    desk.notices.store.close()
    desk.keeper.plan(lasts=HOUR)
    desk.keeper.turn()
    desk.keeper.stop()
    desk.at(desk.now)
    assert desk.hooks == ["started", "ended"]
    assert desk.keeper.store.told(0)[0].state["closed"] is True


# -- the words -------------------------------------------------------------------------------------------------------


def _at(day: int, hour: int) -> str:
    return str(datetime(2026, 12, day, hour, 30, tzinfo=UTC).timestamp())


def test_a_notice_says_from_when_to_when_on_the_clock_of_its_reader() -> None:
    facts = {"start": _at(27, 20), "end": _at(27, 22), "zone": "Europe/Paris"}
    assert span(facts) == "2026-12-27 21:30 – 23:30 (Europe/Paris)"  # noqa: RUF001
    assert span({**facts, "end": _at(27, 23)}) == "2026-12-27 21:30 – 2026-12-28 00:30 (Europe/Paris)"  # noqa: RUF001
    assert span({"start": facts["start"]}) == "2026-12-27 20:30 (UTC)" and span({}) == ""


def test_a_line_knows_when_it_is_no_news() -> None:
    now = time.time()
    assert passed({"start": str(now - HOUR), "end": str(now - 60)}) and not passed({"start": str(now - HOUR)})
    assert not passed({"start": str(now - HOUR), "end": str(now + 60)}) and not passed({"what": BACK})


def test_every_word_has_its_own_sentence_in_every_language() -> None:
    for lang in LANGUAGES:
        count = counter(lang)
        said = [words(LEA, "maintenance", {"what": w}, count).body for w in (PLANNED, MOVED, BEGUN, OFF, BACK)]
        said += [words(TOM, "maintenance", {"what": w}, count).body for w in (ENDING, DUE, LIMIT)]
        assert len({*said}) == 8, lang


def test_the_words_of_the_operator_are_in_the_language_of_the_reader() -> None:
    facts = {"text": json.dumps({"en": "A larger disk.", "fr": "Un disque plus grand."})}
    assert told_text(facts, "fr") == "Un disque plus grand." and told_text(facts, "de") == "A larger disk."
    assert told_text({"text": json.dumps("Back soon.")}, "ja") == "Back soon." and told_text({}, "fr") == ""


# -- on the bridge ---------------------------------------------------------------------------------------------------


def _settle(app: Any) -> None:
    """The bridge looks at the maintenance, and again a minute after."""
    keeper, then = app.state.runtime.maintenance, time.time()
    keeper.turn()
    keeper.clock = lambda: then + SETTLED + 1
    try:
        keeper.turn()
    finally:
        keeper.clock = time.time


def test_the_page_of_a_person_has_one_line_with_the_time_and_the_words(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _signed(app)
    who = Reader(ACCOUNT, "lea", app.state.accounts.user("lea").created)
    app.state.notices.set(who, "maintenance", APP, True)
    app.state.notices.store.set_quiet(who, Quiet(zone="Europe/Paris"))
    start = time.time() + HOUR
    app.state.runtime.maintenance.plan(
        start, start + HOUR, text={"en": "A larger disk.", "fr": "Un disque plus grand."}
    )
    _settle(app)
    page = lea.get("/account/notifications").text
    assert page.count("The server will be in maintenance.") == 1
    assert "A larger disk." in page and "Un disque plus grand." not in page


def test_a_console_told_to_wait_is_what_the_end_is_told_for(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _console(app, _pair(app, "lea", "Attic", ("library",))).get("/api/lantern/v1/apps")
    assert app.state.runtime.maintenance.waited == set()
    app.state.runtime.maintenance.plan(lasts=HOUR)
    _console(app, _pair(app, "lea", "Attic", ("library",))).get("/api/lantern/v1/apps")
    app.state.runtime.maintenance.turn()
    assert [who.name for who in app.state.notices.store.waited()] == ["lea"]


def test_an_e_mail_says_when(tmp_path: Path) -> None:
    app, box, lea, _ = _ready(tmp_path)
    assert _post(lea, "/account/notifications", **{"mail:maintenance": "mail"}).status_code == 303
    start = time.time() + HOUR
    app.state.runtime.maintenance.plan(start, start + HOUR, text="A larger disk.")
    _settle(app)
    (mail,) = _said(app, box)
    assert "The server will be in maintenance" in mail.text and "A larger disk." in mail.text and "(UTC)" in mail.text


def test_a_maintenance_is_one_entry_of_its_feed(tmp_path: Path) -> None:
    app = _with_feeds(tmp_path)
    path, keeper = _made(app, "maintenance"), app.state.runtime.maintenance
    start = time.time() + 2 * DAY
    keeper.plan(start, start + HOUR)
    _settle(app)
    assert _titles(app, path) == []  # as the people: a day before
    keeper.plan(start - DAY - HOUR, start - DAY)
    _settle(app)
    assert _titles(app, path) == ["Maintenance planned"]
    was = _ids(app, path)
    keeper.stop()
    _settle(app)
    assert _titles(app, path) == ["Maintenance called off"] and _ids(app, path) == was


def test_the_form_keeps_when_people_are_told(tmp_path: Path) -> None:
    fields = {"now": "1", "lasts": "60", "resume": "1", "grace": "15"}
    for given, warn in (("1440", WARN), ("60", 3600), (maintenance_page.SOONEST, 366 * 86400), ("", None)):
        assert maintenance_page.asked({**fields, "warn": given}, None, time.time())["warn"] == warn
    for wrong in ("-1", "9999999", "soon", "²"):
        with pytest.raises(ComposeError):
            maintenance_page.asked({**fields, "warn": wrong}, None, time.time())
    assert next(iter(maintenance_page.warnings({"warn": "180"}))) == "180"


def test_the_api_says_when_people_are_told(tmp_path: Path) -> None:
    app = _writable(tmp_path)
    assert _do(app, "PUT", "/maintenance", {"minutes": 60})["warn_minutes"] == 1440
    assert _do(app, "PUT", "/maintenance", {"minutes": 60, "warn_minutes": 60})["warn_minutes"] == 60
    assert _do(app, "PUT", "/maintenance", {"minutes": 60, "warn_minutes": None}).get("warn_minutes") is None
    _do(app, "PUT", "/maintenance", {"minutes": 60, "warn_minutes": -1}, status=400)


@pytest.mark.parametrize(("argv", "minutes"), [((), 1440), (("--warn", "2h"), 120), (("--warn", "never"), None)])
def test_the_command_line_says_when_people_are_told(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], argv: tuple[str, ...], minutes: int | None
) -> None:
    assert _run(tmp_path, capsys, "on", "--for", "1h", *argv)[0] == 0
    assert json.loads(_run(tmp_path, capsys, "status", "--json")[1])["warn_minutes"] == minutes


# -- the file --------------------------------------------------------------------------------------------------------


def test_a_file_from_before_gets_what_it_misses(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / FILE)) as db, db:
        db.execute(
            "CREATE TABLE windows (id INTEGER PRIMARY KEY, start REAL NOT NULL, stop REAL, resume INTEGER NOT NULL, "
            "grace INTEGER NOT NULL, text TEXT, begun INTEGER NOT NULL, ended REAL)"
        )
        db.execute("CREATE UNIQUE INDEX one ON windows (ended IS NULL) WHERE ended IS NULL")
        db.execute("INSERT INTO windows VALUES (1, ?, NULL, 1, 900, NULL, 0, NULL)", (time.time() + DAY,))
        db.execute("PRAGMA user_version = 1")
    keeper = Keeper(tmp_path)
    window = keeper.store.current()
    assert window is not None and window.warn == WARN and keeper.store.told(0)[0].state == {}
    keeper.store.close()


def test_a_copy_that_comes_back_tells_nobody_of_the_end_of_then(desk: Desk) -> None:
    desk.keeper.plan(lasts=HOUR)
    desk.keeper.waited.add("lea")
    desk.at(desk.now)
    desk.close()
    with closing(sqlite3.connect(desk.folder / FILE)) as db, db:
        _settle_maintenance(db, desk.now)
    desk.open()
    assert desk.at(desk.now) == [] and desk.hooks == ["started"]

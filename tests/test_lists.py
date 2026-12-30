# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The one list of the pages (search, kinds, order, pages) and the figures, sizes, moments and rights in words."""

from __future__ import annotations

import time
from collections.abc import Sequence
from pathlib import Path

import pytest
from jinja2 import Environment

from lantern_bridge.admin import words
from lantern_bridge.admin.i18n import counter, marked, translator
from lantern_bridge.admin.listing import Column, Listing, arrange
from lantern_bridge.admin.presets import PRESETS
from test_admin import _admin, _client

ROWS = [("ada", 3), ("Bo", None), ("cy", 1), ("dee", 2)]
COLUMNS = {
    "name": Column[tuple[str, int | None]]("Name", lambda r: r[0]),
    "count": Column[tuple[str, int | None]]("Count", lambda r: r[1], down=True),
}


def _list(asked: dict[str, str], rows: Sequence[tuple[str, int | None]] = ROWS, **more: object) -> Listing:  # type: ignore[type-arg]
    return arrange(rows, asked, "/l", COLUMNS, default="name", text=lambda r: r[0], **more)  # type: ignore[arg-type]


def test_a_list_is_sorted_and_what_has_no_value_stays_at_the_end() -> None:
    assert [r[0] for r in _list({}).rows] == ["ada", "Bo", "cy", "dee"]  # whatever the case
    assert [r[0] for r in _list({"sort": "count"}).rows] == ["cy", "dee", "ada", "Bo"]
    assert [r[0] for r in _list({"sort": "-count"}).rows] == ["ada", "dee", "cy", "Bo"]
    assert _list({"sort": "nothing"}).order == "name"


def test_the_address_says_only_what_differs_and_a_change_goes_back_to_the_first_page() -> None:
    many = [(f"n{i:03d}", i) for i in range(100)]
    shown = _list({"q": " n0 ", "page": "2", "sort": "-count"}, many, kept={"of": "m&1"}, anchor="here")
    assert (shown.q, shown.total, shown.every, shown.first, shown.last, shown.pages) == ("n0", 100, 100, 26, 50, 4)
    assert shown.query(page=2) == "/l?of=m%261&q=n0&sort=-count&page=2"
    assert shown.by("name") == "/l?of=m%261&q=n0#here"  # the order when none is said, from page 1
    assert shown.by("count") == "/l?of=m%261&q=n0&sort=count#here"  # the other way round
    assert _list({"page": "99"}, many).page == 4
    for odd in ("0", "-1", "x", "²", "9999999"):
        assert _list({"page": odd}, many).page == 1


def test_a_search_wants_every_word_and_a_kind_has_its_count() -> None:
    kinds = [("some", "Some", lambda r: bool(r[1])), ("none", "None", lambda r: r[1] is None)]
    found = _list({"q": "D"}, kinds=kinds)
    assert [r[0] for r in found.rows] == ["ada", "dee"] and found.kinds == []  # one kind alone is no choice
    found = _list({"kind": "none"}, kinds=kinds)
    assert [r[0] for r in found.rows] == ["Bo"] and [k[2] for k in found.kinds] == [3, 1] and found.narrowed
    assert _list({"kind": "odd"}, kinds=kinds).total == 4
    assert not _list({}).searches and _list({"q": "x"}).searches  # a box over four rows only finds itself


@pytest.mark.parametrize(
    ("lang", "count", "size"),
    [
        ("en", "12,480", "1.7 GiB"),
        ("fr", "12\u202f480", "1,7 Gio"),
        ("de", "12.480", "1,7 GiB"),
        ("ru", "12 480", "1,7 ГиБ"),
    ],
)
def test_figures_are_written_as_the_language_does(lang: str, count: str, size: str) -> None:
    assert words.number(12480, lang).replace("\u00a0", " ") == count
    assert words.size(1_825_361_100, lang).replace("\u00a0", " ") == size


def test_sizes_and_durations_say_no_more_than_one_reads() -> None:
    assert [words.size(n).replace("\u00a0", " ") for n in (0, 512, 1024, 587202560, 1048575, 1572864)] == [
        "0 B",
        "512 B",
        "1 KiB",
        "560 MiB",
        "1 MiB",
        "1.5 MiB",
    ]
    assert [words.duration(n).replace("\u00a0", " ") for n in (4, 120, 5400, 200000)] == [
        "4 s",
        "2 min",
        "1 h 30 min",
        "2 d",
    ]
    assert (
        words.playtime(0).replace("\u00a0", " ") == "0 min" and words.playtime(36000).replace("\u00a0", " ") == "10 h"
    )


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="the zone of the process cannot be changed")
def test_a_moment_is_marked_for_the_reader_and_says_its_zone_without_the_script(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    try:
        shown = words.moment("2026-10-24T01:47:40Z")
        assert shown == '<time class="ago" datetime="2026-10-24T01:47:40+00:00">2026-10-24 07:17 UTC+5:30</time>'
    finally:
        monkeypatch.undo()
        time.tzset()
    assert words.moment(None) == words.moment("nonsense") == words.when(0) == words.NONE
    assert "2026-12-21" in words.date("2026-12-21") and 'class="date"' in words.date("2026-12-21")
    assert "&lt;b&gt;" in marked("en")("no news since {day}", day="<b>")


def test_rights_are_said_in_words() -> None:
    tr = translator("en")
    full = PRESETS["full"]
    assert words.rights(full, tr) == "Everything a player needs"
    assert words.rights([s for s in full if s != "cheats"], tr) == "Everything but: Cheats"
    assert words.rights((*full, "admin"), tr) == "Everything a player needs + Administration from an app"
    assert words.rights(("library",), tr) == "Library" and words.rights((), tr) == "None"
    assert words.rights(full, translator("fr")) == "Tout ce qu'il faut pour jouer"
    assert set(full) <= set(words.RIGHTS), "a new right needs its words"


def test_versions_and_what_a_scan_found_are_said_in_words() -> None:
    tr, tn = translator("en"), counter("en")
    assert words.version(196608, None, tr) == "update 3" and words.version(196608, "1.3.0", tr) == "1.3.0"
    assert words.version(0, None, tr) == "" and words.version(70000, None, tr) == "v70000"
    assert words.happened("scan", "+16 ~0 -1", tr, tn) == "16 files added, 1 file removed"
    assert words.happened("account_changed", "right added: sync.read", tr, tn) == "Sync, reading"
    assert words.happened("settings", "+1 ~0 -0", tr, tn) == "+1 ~0 -0"


def test_the_pages_have_the_list_whatever_the_number_of_rows(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    accounts = client.app.state.runtime  # type: ignore[attr-defined]
    assert accounts is not None
    for n in range(99):  # with the owner's own, a hundred
        client.app.state.accounts.create_user(f"player{n:03d}", ("library",))  # type: ignore[attr-defined]
    page = client.get("/admin/accounts").text
    assert page.count('<td class="lead">') == 25 and "1 to 25 of 100" in page and 'type="search"' in page
    last = client.get("/admin/accounts?page=4").text
    assert "76 to 100 of 100" in last and 'rel="next"' not in last and 'rel="prev"' in last
    one = client.get("/admin/accounts?q=PLAYER042").text
    assert one.count('<td class="lead">') == 1 and "1 of 100" in one
    none = client.get("/admin/accounts?q=<b>nobody").text
    assert (
        "Nothing matches “&lt;b&gt;nobody”." in none and 'href="/admin/accounts"' in none and "Show everything" in none
    )


@pytest.mark.parametrize(
    ("held", "said"),
    [("1.2.0", "1.2.0"), ("v0", "first version"), ("v196608", "update 3"), ("v7", "v7"), (None, "")],
)
def test_a_bare_code_of_version_is_said_in_words(held: str | None, said: str) -> None:
    env = Environment(autoescape=True)
    words.install(env)
    assert env.from_string("{{ held | version }}").render(held=held, _=translator("en")) == said

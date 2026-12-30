"""What the pages promise to people who read them differently: contrast, focus, motion, colour modes, landmarks."""

from __future__ import annotations

import re
from importlib import resources
from pathlib import Path

from test_admin import _admin, _client

CSS = resources.files("lantern_bridge.admin").joinpath("static/app.css").read_text(encoding="utf-8")


def _colours() -> dict[str, str]:
    root = CSS[CSS.index(":root{") : CSS.index("}", CSS.index(":root{"))]
    return dict(re.findall(r"--([a-z]+):(#[0-9a-fA-F]{6})", root))


def _luminance(colour: str) -> float:
    r, g, b = (int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5))

    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _ratio(a: str, b: str) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_the_text_colours_clear_aa_on_every_surface() -> None:
    colours = _colours()
    for text in ("snow", "mist", "dusk", "aurora", "ice", "danger", "warn"):
        for surface in ("abyss", "night"):
            assert _ratio(colours[text], colours[surface]) >= 4.5, (text, surface)


def test_the_button_text_is_readable_on_its_fill() -> None:
    colours = _colours()
    assert _ratio(colours["abyss"], colours["snow"]) >= 7


def test_the_main_action_is_readable_in_both_themes() -> None:
    for theme in (CSS[CSS.index(":root{") :], CSS[CSS.index(':root[data-theme="light"]{') :]):
        colours = dict(re.findall(r"--(primary|on-primary):(#[0-9a-fA-F]{3,6})", theme[: theme.index("}")]))
        fill, text = (c if len(c) == 7 else "#" + "".join(x * 2 for x in c[1:]) for c in colours.values())
        assert _ratio(fill, text) >= 4.5, colours


def test_the_stylesheet_keeps_focus_motion_and_colour_modes() -> None:
    assert ":focus-visible{outline" in CSS
    assert "prefers-reduced-motion:no-preference" in CSS and "prefers-reduced-motion:reduce" in CSS
    assert "prefers-contrast:more" in CSS and "forced-colors:active" in CSS
    assert "min-height:44px" in CSS  # fields and buttons are big enough to touch


def test_every_page_has_its_landmarks_and_a_way_past_the_menu(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    for path in ("/admin/", "/admin/library", "/admin/activity", "/admin/config", "/admin/pairings", "/admin/start"):
        page = client.get(path).text
        assert '<html lang="en"' in page and '<a class="skip" href="#content">' in page, path
        assert '<main id="content"' in page and '<nav class="side"' in page, path
        assert page.count("<h1") == 1, path
        assert 'name="viewport"' in page, path


def test_a_field_always_has_its_label(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    for path in ("/admin/library", "/admin/config", "/admin/start"):
        page = client.get(path).text
        inputs = re.findall(r"<(?:input|select)\b[^>]*>", page)
        for tag in inputs:
            if 'type="hidden"' in tag or 'type="submit"' in tag:
                continue
            name = re.search(r'name="([^"]+)"', tag)
            assert name, tag
            before = page[: page.index(tag)]
            assert before.rfind("<label") > before.rfind("</label>") or "aria-label" in tag, (path, tag)


def _light() -> dict[str, str]:
    start = CSS.index(':root[data-theme="light"]{')
    block = CSS[start : CSS.index("}", start)]
    return dict(re.findall(r"--([a-z]+):(#[0-9a-fA-F]{6})", block))


def test_the_light_theme_clears_aa_too() -> None:
    colours = _light()
    for text in ("snow", "mist", "dusk", "aurora", "ice", "violet", "danger", "warn"):
        for surface in ("abyss", "night"):
            assert _ratio(colours[text], colours[surface]) >= 4.5, (text, surface)
    assert _ratio(colours["abyss"], colours["snow"]) >= 7  # the buttons are snow with abyss text


def test_dark_is_the_default_and_light_is_a_choice_kept_in_a_cookie(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    page = client.get("/admin/")
    assert 'data-theme="dark"' in page.text and 'value="auto" aria-pressed="true"' in page.text
    reply = client.post("/admin/theme", data={"theme": "light", "next": "/admin/library"})
    assert reply.status_code == 303 and reply.headers["location"] == "/admin/library"
    assert "lb_theme=light" in reply.headers["set-cookie"] and "HttpOnly" in reply.headers["set-cookie"]
    light = client.get("/admin/")
    assert 'data-theme="light"' in light.text and 'value="light" aria-pressed="true"' in light.text
    back = client.post("/admin/theme", data={"theme": "dark", "next": "//evil.example.org"})
    assert back.headers["location"] == "/admin/"
    assert 'data-theme="dark"' in client.get("/admin/").text
    client.post("/admin/theme", data={"theme": "purple"})  # anything else is the default
    assert 'data-theme="dark"' in client.get("/admin/").text


def test_the_menu_depends_on_the_role_and_marks_where_you_are(tmp_path: Path) -> None:
    from lantern_bridge.admin import nav

    def tr(text: str) -> str:
        return text

    assert nav.build(None, False, tr).entries == []
    observer = nav.build("observer", True, tr)
    assert [e.key for e in observer.entries] == ["home", "library", "activity", "health"]
    assert [e.key for e in observer.bar] == ["home", "library", "activity"]
    assert [g.label for g in observer.groups] == ["", "Content", "Monitoring", "Bridge"]  # an empty group is not drawn
    owner = nav.build("owner", True, tr)
    assert len(owner.entries) == 11 and [e.key for e in owner.bar] == ["home", "library", "messages", "consoles"]
    health, off = owner.at("developer"), nav.build("owner", False, tr)
    assert health is not None and health.key == "health" and off.at("developer") is None
    assert (
        "sources bridges mirrors standby tasks" in owner.rest(owner.bar)
        and "devices" not in owner.rest(owner.bar).split()
    )  # the Menu button counts the rest
    near = nav.build("owner", True, tr, far=False)  # nothing is kept where every source is a folder of the machine
    assert owner.at("kept") is not None and near.at("kept") is None
    assert [d["href"] for d in owner.deeds] and nav.build("observer", True, tr).deeds == ()
    client = _admin(_client(tmp_path, sources=True))
    page = client.get("/admin/config").text
    menu = page.split('<nav class="side"', 1)[1].split("</nav>", 1)[0]
    assert menu.count("aria-current") == 1 and '<a href="/admin/config" aria-current="page">' in menu
    assert '<nav class="tabs"' not in page  # too many pages for tabs: they are its content
    page = client.get("/admin/sessions").text  # one of its pages: the entry holds it, it is not that page
    assert (
        '<a href="/admin/config" aria-current="true">' in page
        and "<title>Sessions" in page
        and "<h1>Access and security</h1>" in page
    )


def test_one_menu_starts_with_ones_own_pages_and_shows_no_other_without_a_role() -> None:
    from lantern_bridge.account import places
    from lantern_bridge.admin import nav

    mine = places.build({"games", "messages"}, str)
    player = nav.joined(nav.build(None, False, str), mine, str)
    assert [g.label for g in player.groups] == [""] and not player.runs
    assert [e.href for e in player.entries] == ["/account", "/account/games", "/account/messages", "/account/me"]
    owner = nav.joined(nav.build("owner", False, str), mine, str)
    assert [g.label for g in owner.groups][:3] == ["My space", "Administration", "Content"] and owner.runs
    assert [e.label for e in owner.groups[1].entries] == ["Overview"] and owner.groups[1].entries[0].bar == "Home"
    assert [e.key for e in owner.bar] == ["home", "library", "messages", "consoles"]
    assert owner.own_bar == list(owner.groups[0].entries)
    assert not any(key.startswith("own-") for key in owner.rest(owner.own_bar).split())
    assert not any(page["href"].startswith("/account") for page in owner.pages)  # places.py lists those


def test_every_page_of_the_menu_opens_and_says_which_one_it_is(tmp_path: Path) -> None:
    from lantern_bridge.admin import nav, settings

    client = _admin(_client(tmp_path, sources=True))
    for entry in nav.build("owner", False, str, far=False).entries:
        for tab in entry.tabs:
            page = client.get(tab.href)
            assert page.status_code == 200 and page.text.count("<h1") == 1, tab.href
            name = entry.label
            if entry.key == "settings":  # a page of a subject has its name as its tab, and the subject above
                subject = next((x for x in settings.SUBJECTS if any(y.href == tab.href for y in x.topics)), None)
                assert subject is None or f"<h1>{tab.label}</h1>" in page.text or 'class="tabs"' in page.text, tab.href
                name = tab.label if f"<h1>{tab.label}</h1>" in page.text or subject is None else subject.label
                assert f"<title>{tab.label}" in page.text, tab.href
            # the title of the home page is how the bridge is
            shown = '<h1 data-part="title">' if entry.key == "home" else f"<h1>{name}</h1>"
            assert shown in page.text, tab.href
            assert page.text.count(f'href="{tab.href}" aria-current="page"') >= 1, tab.href


def test_counts_add_up_with_the_most_urgent_level() -> None:
    from lantern_bridge.admin import nav

    badges = {
        "sources": {"n": 2, "level": "wait"},
        "tasks": {"n": 1, "level": "bad"},
        "library": {"n": 4, "level": "info"},
    }
    assert nav.total(badges, "sources tasks") == {"n": 3, "level": "bad"}
    assert nav.total(badges, "library") == {"n": 4, "level": "info"} and nav.total(badges, "devices") is None


def test_the_theme_is_automatic_until_a_browser_chooses(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    page = client.get("/admin/").text
    assert 'data-mode="auto"' in page and '<script src="/admin/static/theme.js"></script>' in page
    assert 'value="auto" aria-pressed="true"' in page
    signed_out = _client(tmp_path / "signed-out", sources=True)
    page = signed_out.get("/admin/setup").text  # nobody is signed in: one button that turns
    assert re.search(r'class="icon cycle"[^>]*value="light"[^>]*data-mode="auto"', page)  # one button: next is light
    assert client.get("/admin/static/theme.js").status_code == 200
    reply = client.post("/admin/theme", data={"theme": "dark", "next": "/admin/"})
    assert "lb_theme=dark" in reply.headers["set-cookie"]
    forced = client.get("/admin/").text
    assert 'data-mode="dark"' in forced and 'value="dark" aria-pressed="true"' in forced
    signed_out.post("/admin/theme", data={"theme": "dark", "next": "/admin/setup"})
    forced = signed_out.get("/admin/setup").text
    assert re.search(r'class="icon cycle"[^>]*value="auto"[^>]*data-mode="dark"', forced)
    client.post("/admin/theme", data={"theme": "auto", "next": "/admin/"})
    assert 'data-mode="auto"' in client.get("/admin/").text  # the cookie is gone: the browser decides again

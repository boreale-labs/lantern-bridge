#!/usr/bin/env python3
"""Builds the Lantern Bridge's website into <out-dir> (site/README.md).

    python3 tools/build_site.py <out-dir>

In the fifteen languages of Boréale's sites (English at the root, each other
language in its folder): the home page (site/home.html), getting started
(start/, site/start.html), sending a game from Atlas to a console (send/,
site/send.html), what a second bridge is for (several/, site/several.html), the operating guide (operations/, written from
docs/operations*.md), the reference of the API (api/, written from docs/api.md) and the page not found. site/template.html is the page
around them, in boreale-site's landscape (its docs/design.md); each {{key}} is
the key's text in the language's catalog, site/i18n/<language>.json. What Boréale's sites share
(the languages, the header's two menus, the links out and their UTM tags, the
audience, the fonts and marks) is boreale-site's, the submodule
library/boreale-site. Served at https://bridge.lantern.boreale.dev/
(SITE_URL for another address). Python's standard library only.
"""

import html
import json
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "library" / "boreale-site"))
import boreale_site as boreale  # noqa: E402  (library/boreale-site)
import md_page  # noqa: E402  (tools/md_page.py)
import site_scene  # noqa: E402  (tools/site_scene.py)
from boreale_site import CODES, LANGUAGES, OG_LOCALES, fill, folder, landscape  # noqa: E402

SITE = ROOT / "site"
REPO = "https://github.com/boreale-labs/lantern-bridge"
LANTERN_URL = "https://lantern.boreale.dev/"
# This site in boreale-site's sites.json: its address, its utm_source, its place in the menu.
BRIDGE = boreale.Site("bridge", os.environ.get("SITE_URL"))
SITE_URL = BRIDGE.url
ENGLISH = CODES[0]
VERSIONS: dict = {}


# ---- The header and the footer.


def page_header(language: str, catalog: dict, root: str, path: str) -> str:
    """The links in the pages' order, the same on each page: to this page's sections from the home page, to the home
    page's from the others."""
    home = "" if path == "" else f"{root}{folder(language)}"
    return landscape.header(
        BRIDGE,
        language,
        catalog,
        root,
        path or "",
        links=[
            ("nav_does", f"{home}#features"),
            ("nav_start", f"{root}{folder(language)}start/"),
            ("nav_guide", f"{root}{folder(language)}operations/"),
        ],
        cta=("nav_try", f"{home}#try"),
        github=REPO,
        current={"start/": "nav_start", "operations/": "nav_guide"}.get(path or ""),
        label=catalog["nav_label"],
        latest=VERSIONS,
    )


def page_footer(language: str, catalog: dict, root: str) -> str:
    here = f"{root}{folder(language)}"
    return landscape.footer(
        BRIDGE,
        language,
        catalog,
        root,
        columns=[
            (
                catalog["foot_site"],
                [
                    (catalog["nav_does"], f"{here}#features"),
                    (catalog["nav_start"], f"{here}start/"),
                    (catalog["send_title"], f"{here}send/"),
                    (catalog["several_title"], f"{here}several/"),
                    (catalog["nav_guide"], f"{here}operations/"),
                    ("API", f"{here}api/"),
                ],
            ),
            (
                catalog["nav_project"],
                [
                    (catalog["nav_spec"], f"{LANTERN_URL}spec/"),
                    (catalog["footer_conformance"], f"{LANTERN_URL}conformance/"),
                    (catalog["end_code"], REPO),
                ],
            ),
        ],
        about=[catalog["foot_about"]],
        fine=catalog["footer_trademarks"],
    )


# ---- The home page.

SOURCES = ("folders", "ownfoil", "aerofoil", "romm", "tinfoil", "storage")
# The home page's switches: a Tinfoil shop is read as well, and left to its questions and to start/.
SHELVES = ("folders", "ownfoil", "aerofoil", "romm")
# The made-up games of the home page's shelf (their covers: site/assets/covers/; the administration's screenshots show
# the same ones), and the sources each is in. What is on at first: FIRST.
SHELF = (
    ("Cinder Harbor", "ownfoil romm"),
    ("Ember Quarry", "romm"),
    ("Frostline Tales", "folders ownfoil"),
    ("Kite Valley", "folders romm"),
    ("Lumen Drift", "ownfoil"),
    ("Moss & Ember", "folders aerofoil"),
    ("Orchard Knights", "aerofoil romm"),
    ("Paper Comet", "aerofoil"),
    ("Saltmarsh Detective", "romm"),
    ("Tidepool Racers", "folders aerofoil"),
)
FIRST = ("folders", "ownfoil")


def sources(catalog: dict) -> str:
    """The switches of the shelf; site/assets/shelf.js makes them work, and they are off limits without it."""
    items = "".join(
        f'<li><button type="button" role="switch" aria-checked="{"true" if key in FIRST else "false"}" data-source="{key}" disabled>'
        f"<span><strong>{catalog[f'bridge_src_{key}_t']}</strong> <small>{catalog[f'src_{key}_x']}</small></span></button></li>"
        for key in SHELVES
    )
    return f'<ul class="switches">{items}</ul>'


def shelf(catalog: dict, root: str) -> str:
    """The library those sources make: a game found twice is there once, with its mark. As many places as there are
    games, so that nothing moves when a source is turned on."""
    games = [(name, places.split(), sum(p in FIRST for p in places.split())) for name, places in SHELF]
    shown = sorted(games, key=lambda game: not game[2])
    items = "".join(
        f'<li data-in="{" ".join(places)}" data-seen="{seen}">'
        f'<img src="{root}assets/covers/{name.replace(" & ", " ").replace(" ", "-").lower()}.svg" alt="" width="240" height="320" loading="lazy">'
        f'<span class="name">{html.escape(name)}</span></li>'
        for name, places, seen in shown
    )
    found, kept = sum(seen for *_, seen in games), sum(1 for *_, seen in games if seen)
    return (
        f'<div class="shelf-panel"><h3>{catalog["try_shelf"]}</h3>'
        f'<ul class="shelf">{items}</ul>'
        f'<dl class="tally" aria-live="polite"><div><dt>{catalog["try_found"]}</dt><dd id="found">{found}</dd></div>'
        f'<div><dt>{catalog["try_shown"]}</dt><dd id="kept">{kept}</dd></div></dl>'
        f'<p class="shelf-note"><span><span class="twice" aria-hidden="true">&times;2</span> {catalog["try_twice"]}</span>'
        f"<span>{catalog['try_note']}</span></p></div>"
    )


# Where a game goes from a server at home to the console: each step's words (path_*) and its project's key in
# boreale-site's sites.json, whose mark, name and address it takes (none for the visitor's own library).
PATH = (("library", None), ("bridge", "bridge"), ("lantern", "lantern"), ("pulka", "pulka"))
SITES = {site["key"]: site for _, group in BRIDGE.groups for site in group}
LIBRARY_ICON = (
    '<svg class="icon" viewBox="0 0 24 24" width="24" height="24" aria-hidden="true" fill="none" stroke="currentColor" '
    'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="4" width="17" height="7" rx="2"/>'
    '<rect x="3.5" y="13" width="17" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01M11 7.5h6M11 16.5h6"/></svg>'
)


def path_of_a_game(language: str, catalog: dict, root: str) -> str:
    """The four steps from the visitor's library to the console, in order."""

    def step(what: str, key: str | None) -> str:
        if key is None:
            mark, name = f'<span class="own">{LIBRARY_ICON}</span>', catalog["path_library"]
        else:
            site = SITES[key]
            mark = f'<img src="{root}assets/marks/{key}.svg" alt="" width="56" height="56">'
            name = site["name"]
            if key != BRIDGE.key:
                name = f'<a href="{site["url"]}{folder(language)}">{name}</a>'
            # Without a release, the menu's own words for it.
            if key != BRIDGE.key and site["status"] == "soon" and key not in VERSIONS:
                name += f' <span class="state">{catalog["sites_soon"]}</span>'
        return f"<li>{mark}<h3>{name}</h3><p>{catalog[f'path_{what}_text']}</p></li>"

    return f'<ol class="path swipe">{"".join(step(*one) for one in PATH)}</ol>'


def webp_size(file: Path) -> tuple[int, int]:
    """The width and height of a lossy WebP, from its header."""
    head = file.read_bytes()[:30]
    if head[:4] != b"RIFF" or head[12:16] != b"VP8 ":
        sys.exit(f"build_site: {file}: not a lossy WebP (tools/site_shots.mjs writes them)")
    return int.from_bytes(head[26:28], "little") & 0x3FFF, int.from_bytes(head[28:30], "little") & 0x3FFF


def shot(name: str, alt: str, language: str, root: str) -> str:
    """A screenshot of the administration in the page's language (tools/site_shots.mjs), each theme's, and its phone's
    cut. Their height follows the language's texts: it is read in the files."""
    here = f"shots/{folder(language)}{name}"
    address = f"{root}assets/{here}"
    width, height = webp_size(SITE / "assets" / f"{here}-light.webp")
    small = webp_size(SITE / "assets" / f"{here}-phone-light.webp")
    return landscape.shot(
        f"{address}-light.webp",
        alt,
        width,
        height,
        dark=f"{address}-dark.webp",
        phone=(f"{address}-phone-light.webp", f"{address}-phone-dark.webp", *small),
    )


MORE = ("services", "msg", "brew", "requests", "send", "foryou", "queue", "stats", "alerts", "mail", "self")
HOME_QUESTIONS = ("q_server", "q_open", "q_change", "q_apps", "q_net")
SEND_QUESTIONS = ("send_off", "send_auto", "send_none", "send_age", "send_atlas")
SEVERAL_QUESTIONS = ("several_auto", "several_keep", "several_fast", "several_tried")
START_QUESTIONS = ("faq_2", "faq_3", "faq_5", "faq_11", "faq_10", "faq_9", "faq_6", "faq_12", "faq_8")


def questions(catalog: dict, keys: tuple[str, ...]) -> str:
    """The questions, one fold each: native <details>, no script."""
    return (
        '<div class="questions">'
        + "".join(
            f"<details><summary>{html.escape(catalog[f'{key}_q'])}</summary><p>{catalog[f'{key}_a']}</p></details>"
            for key in keys
        )
        + "</div>"
    )


def home_values(language: str, catalog: dict, root: str) -> dict:
    # Its two sentences, each on lines of its own (Chinese makes one of them).
    title = " ".join(f"<span>{part}</span>" for part in re.findall("[^.。\uff0c]+[.。\uff0c]", catalog["home_title"]))
    return {
        "theme": landscape.theme(root),
        "sky": landscape.sky(),
        "hero": (
            f'<section class="hero">\n    <h1>{title}</h1>\n    <p class="lede">{catalog["home_lede"]}</p>\n'
            f'    <div class="actions"><a class="button primary" href="#try">{catalog["home_try"]}</a>'
            f'<a class="button" href="{REPO}">{catalog["home_follow"]}</a><small>{catalog["home_status"]}</small></div>\n  </section>'
        ),
        "scene": landscape.scene(
            site_scene.WIDE, catalog["scene_label"], ground=site_scene.GROUND, phone=site_scene.PHONE, css="crossing"
        ),
        "facts": landscape.facts([(catalog[f"fact_{k}_t"], catalog[f"fact_{k}_x"]) for k in ("needs", "price", "net")]),
        "sources": sources(catalog),
        "shelf": shelf(catalog, root),
        "path": path_of_a_game(language, catalog, root),
        **{
            f"shot_{name}": shot(name, catalog[f"{key}_alt"], language, root)
            for name, key in (("library", "lib"), ("player", "ply"), ("invitation", "inv"), ("roles", "roles"))
        },
        "more": landscape.rows(
            [
                (
                    catalog[f"more_{k}_t"],
                    catalog[f"more_{k}_x"] + (f' <a href="send/">{catalog["send_how"]}</a>' if k == "send" else ""),
                )
                for k in MORE
            ],
            phone="fold",
        ),
        "questions": questions(
            {**catalog, "q_server_a": f'{catalog["q_server_a"]} <a href="several/">{catalog["several_title"]}</a>'},
            HOME_QUESTIONS,
        ),
        "scripts": script(root, "count") + script(root, "shelf"),
        "structured": structured_data(language, catalog),
    }


# ---- Getting started.

# What each kind of source gives the library, by feature (docs/sources.md, "A Tinfoil shop /
# An Ownfoil / An AeroFoil / A RomM / An S3, a WebDAV or an SFTP server as a source"), in SOURCES' order: 1 where the source does it.
COMPAT_ROWS = (
    ("cmp_row_library", (1, 1, 1, 1, 1, 1)),
    ("cmp_row_place", (1, 0, 0, 0, 0, 0)),
    ("cmp_row_sheets", (0, 1, 0, 1, 0, 0)),
    ("cmp_row_live", (0, 1, 0, 0, 0, 0)),
    ("cmp_row_saves", (0, 0, 1, 0, 0, 0)),
    ("cmp_row_cheats", (0, 0, 1, 0, 0, 0)),
    ("cmp_row_requests", (0, 0, 1, 0, 0, 0)),
)
# The two files before anything is typed: what site/assets/config.js writes for the form's first values.
COMPOSE = """services:
  lantern-bridge:
    image: ghcr.io/boreale-labs/lantern-bridge:dev
    restart: unless-stopped
    ports:
      - "8080:8080"
    volumes:
      - ./config:/config
      - "/srv/games:/games:ro"
"""
CONFIG = """schema = 1
name = "Lantern Bridge"

[[sources]]
id = "games"
kind = "folder"
path = "/games"
"""

# An HTTPS address, for the consoles: a certificate of one's own and Caddy in front of the bridge. The certificate is made
# once, for ten years, because a console remembers its key: `tls internal`, which makes a new key every few hours, would
# have each of them ask again. ADDRESS is what the page's field replaces (site/assets/config.js).
ADDRESS = "192.168.1.10"
HTTPS_MAKE = f"""mkdir certs
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \\
  -nodes -days 3650 -keyout certs/key.pem -out certs/cert.pem \\
  -subj "/CN={ADDRESS}" -addext "subjectAltName=IP:{ADDRESS}"
sudo cp certs/cert.pem config/
"""
HTTPS_CADDY = f"""{{
	default_sni {ADDRESS}
}}

https://{ADDRESS} {{
	tls /certs/cert.pem /certs/key.pem
	reverse_proxy lantern-bridge:8080
}}
"""
HTTPS_COMPOSE = """  https:
    image: caddy:2
    restart: unless-stopped
    ports:
      - "443:443"
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - ./certs:/certs:ro
"""
HTTPS_CONFIG = """trusted_proxies = ["172.16.0.0/12"]
tls_certificate = "/config/cert.pem"
"""
HTTPS_RUN = """docker compose up -d
docker compose restart
"""


def compat(catalog: dict) -> str:
    """The sources against what they give, as a table: a tick and, for a screen reader, the word."""
    title = html.escape(catalog["cmp_title"])
    head = "".join(f'<th scope="col">{catalog[f"bridge_src_{c}_t"]}</th>' for c in SOURCES)
    rows = []
    for key, marks in COMPAT_ROWS:
        cells = "".join(
            f'<td class="cmp-{"yes" if m else "no"}"><span aria-hidden="true">{"✓" if m else "&ndash;"}</span>'
            f'<span class="sr">{catalog["cmp_yes" if m else "cmp_no"]}</span></td>'
            for m in marks
        )
        rows.append(f'<tr><th scope="row">{catalog[key]}</th>{cells}</tr>')
    return (
        f'<div class="table compat" tabindex="0" role="region" aria-label="{title}"><table>'
        f'<caption class="sr">{title}</caption><thead><tr><td></td>{head}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def shops(catalog: dict) -> str:
    """The generator's shops: a box to tick, then the address and the user it needs."""

    def field(shop: str, what: str, kind: str, more: str = "") -> str:
        return (
            f'<label class="field"><span>{catalog[f"gen_{what}"]}</span>'
            f'<input name="{what}-{shop}" type="{kind}" spellcheck="false" autocapitalize="off"{more}></label>'
        )

    out = []
    for shop, port in (("ownfoil", 8465), ("aerofoil", 8465), ("romm", 8080), ("tinfoil", 8000)):
        fields = field(shop, "url", "url", f' placeholder="http://192.168.1.20:{port}"')
        fields += f'<p class="hint">{catalog["gen_romm"]}</p>' if shop == "romm" else field(shop, "user", "text")
        out.append(
            f'<div data-shop="{shop}"><label class="tick"><input type="checkbox" name="use-{shop}"> <span>{catalog[f"bridge_src_{shop}_t"]}</span></label>'
            f'<div class="more" hidden>{fields}</div></div>'
        )
    return "".join(out) + f'<p class="hint">{catalog["gen_note"]}</p>'


# The arrival folder: one mount, so that a file is renamed rather than copied.
INBOX_COMPOSE = """    volumes:
      - ./config:/config
      - /srv/lantern:/data   # /data/arrival, /data/games"""
INBOX_CONFIG = """[[sources]]
id = "games"
kind = "folder"
path = "/data/games"
writable = true

[inbox]
path = "/data/arrival"
to = "games"
"""
INBOX_CONFIG = INBOX_CONFIG.rstrip()


def inner_hero(title: str, lede: str) -> str:
    return f'<section class="hero hero-inner">\n    <h1>{title}</h1>\n    <p class="lede">{lede}</p>\n  </section>'


def start_values(catalog: dict, root: str) -> dict:
    return {
        "title": f"{catalog['nav_start']} · Lantern Bridge",
        "description": html.escape(catalog["start_description"], quote=True),
        "hero": inner_hero(catalog["nav_start"], catalog["start_lede"]),
        "shops": shops(catalog),
        "compose": html.escape(COMPOSE, quote=False),
        "config": html.escape(CONFIG, quote=False),
        "https_make": html.escape(HTTPS_MAKE, quote=False),
        "https_caddy": HTTPS_CADDY,
        "https_compose": HTTPS_COMPOSE,
        "https_config": HTTPS_CONFIG,
        "https_run": HTTPS_RUN,
        "inbox_compose": INBOX_COMPOSE,
        "inbox_config": INBOX_CONFIG,
        "compat": compat(catalog),
        "questions": questions(catalog, START_QUESTIONS),
        "scripts": script(root, "count")
        + copy_script(catalog, root)
        + script(root, "config")
        + script(root, "identify"),
    }


# ---- From Atlas to a console.


def soon(catalog: dict) -> str:
    """Said until the bridge and Pulka both have a release."""
    waited = [key for key in ("bridge", "pulka") if SITES[key]["status"] == "soon" and key not in VERSIONS]
    return f'<p class="hint">{catalog["send_soon"]}</p>' if waited else ""


def send_values(language: str, catalog: dict, root: str) -> dict:
    return {
        "title": f"{catalog['send_title']} · Lantern Bridge",
        "description": html.escape(catalog["send_description"], quote=True),
        "hero": inner_hero(catalog["send_title"], catalog["send_lede"]),
        "soon": soon(catalog),
        "needs": landscape.facts(
            [(catalog[f"send_need_{k}_t"], catalog[f"send_need_{k}_x"]) for k in ("account", "console", "atlas")]
        ),
        "shot_send": shot("send", catalog["send_pick_alt"], language, root),
        "shot_sent": shot("sent", catalog["send_after_alt"], language, root),
        "questions": questions(catalog, SEND_QUESTIONS),
        "atlas": f"{SITES['atlas']['url']}{folder(language)}explore/",
        "scripts": script(root, "count"),
    }


# ---- With a second bridge.


def several_values(language: str, catalog: dict, root: str) -> dict:
    return {
        "title": f"{catalog['several_title']} · Lantern Bridge",
        "description": html.escape(catalog["several_description"], quote=True),
        "hero": inner_hero(catalog["several_title"], catalog["several_lede"]),
        "soon": soon(catalog),
        **{
            f"shot_{name}": shot(name, catalog[f"several_{key}_alt"], language, root)
            for name, key in (("mirrors", "mir"), ("going_on", "on"), ("standby", "std"))
        },
        "needs": landscape.rows(
            [(catalog[f"several_{k}_t"], catalog[f"several_{k}_x"]) for k in ("name", "box", "vpn", "move")]
        ),
        "questions": questions(catalog, SEVERAL_QUESTIONS),
        "several_guide": f"{REPO}/blob/main/docs/several-bridges.md",
        "scripts": script(root, "count"),
    }


# ---- The operating guide.


def guide_values(catalog: dict, root: str, guide: str) -> dict:
    """docs/operations*.md as a page: its title is the page's, its chapters a contents list beside the text."""
    text = md_page.to_html(re.sub(r"\A\s*# [^\n]*\n", "", guide, count=1))
    chapters = "".join(
        f'<li><a href="#{key}">{name}</a></li>' for key, name in re.findall(r'<h2 id="(\w+)">(.*?)</h2>', text)
    )
    contents = catalog["toc_label"]
    return {
        "title": f"{catalog['nav_guide']} · Lantern Bridge",
        "description": html.escape(catalog["ops_description"], quote=True),
        "hero": inner_hero(html.escape(catalog["nav_guide"]), html.escape(catalog["ops_description"])),
        "body": (
            f'<div class="wrap guide"><nav class="toc" aria-label="{html.escape(contents, quote=True)}">'
            f"<details open><summary>{contents}</summary><ul>{chapters}</ul></details></nav>"
            f'<article class="prose">{text}</article></div>'
        ),
        "scripts": script(root, "count") + copy_script(catalog, root) + script(root, "toc"),
    }


# ---- The reference of the API.


def api_values(catalog: dict, root: str, reference: str) -> dict:
    """docs/api.md as a page. It is in English only, and says so to a reader of another language by its `lang`."""
    text = md_page.to_html(re.sub(r"\A\s*# [^\n]*\n", "", reference, count=1), named=True)
    chapters = "".join(
        f'<li><a href="#{key}">{name}</a></li>' for key, name in re.findall(r'<h2 id="([\w-]+)">(.*?)</h2>', text)
    )
    contents = catalog["toc_label"]
    return {
        "title": "API · Lantern Bridge",
        "description": html.escape(catalog["api_description"], quote=True),
        "hero": inner_hero("API", html.escape(catalog["api_description"])),
        "body": (
            f'<div class="wrap guide"><nav class="toc" aria-label="{html.escape(contents, quote=True)}">'
            f'<details open><summary>{contents}</summary><ul lang="en">{chapters}</ul></details></nav>'
            f'<article class="prose" lang="en">{text}</article></div>'
        ),
        "scripts": script(root, "count") + copy_script(catalog, root) + script(root, "toc"),
    }


# ---- Every page.


def script(root: str, name: str) -> str:
    return f'<script src="{root}assets/{name}.js" defer></script>'


def copy_script(catalog: dict, root: str) -> str:
    texts = " ".join(
        f'data-{name}="{html.escape(catalog[key], quote=True)}"'
        for name, key in (("copy", "ui_copy"), ("copied", "ui_copied"), ("failed", "ui_copy_failed"))
    )
    return f'<script src="{root}assets/code.js" defer {texts}></script>'


# The pages some languages show in English (boreale-site's Site.indexing()): the API's reference is docs/api.md.
WRITTEN = {"api/": [ENGLISH]}


def page_html(template: str, language: str, catalog: dict, path: str | None, guide: str = "") -> str:
    """A page: `path` in its language's folder, "" the home page, "start/", "send/", "several/", "operations/"
    or "api/" (`guide`, their Markdown), or None, the page not found."""
    root = "../" * ((language != ENGLISH) + bool(path))
    if path is None:
        root = boreale.urlparse(SITE_URL).path  # 404.html is served at any depth
    values = dict(catalog)
    values.update(
        {
            "lang": boreale.html_lang(language),
            "root": root,
            "home": folder(language),
            "site": SITE_URL,
            "page": "home" if path == "" else "inner",
            "url": SITE_URL + folder(language) + (path or ""),
            "title": catalog["title_bridge"],
            "description": html.escape(catalog["description_bridge"], quote=True),
            "og_locale": OG_LOCALES[language],
            "share_image": BRIDGE.share_image(language, catalog["title_bridge"]),
            "theme": landscape.theme(),
            "indexing": BRIDGE.indexing(language, path or "", path is None, languages=WRITTEN.get(path)),
            "structured": "",
            "lost": "",
            "skip": BRIDGE.skip(catalog),
            "sky": BRIDGE.sky(home=False),
            "scene": "",
            "header": page_header(language, catalog, root, path),
            "footer": page_footer(language, catalog, root),
            "audience": BRIDGE.audience(root),
            "scripts": "",
            "repo": REPO,
        }
    )
    if path == "":
        values.update(home_values(language, catalog, root))
        values["body"] = fill((SITE / "home.html").read_text(encoding="utf-8"), values)
    elif path == "start/":
        values.update(start_values(catalog, root))
        values["body"] = fill((SITE / "start.html").read_text(encoding="utf-8"), values)
    elif path == "send/":
        values.update(send_values(language, catalog, root))
        values["body"] = fill((SITE / "send.html").read_text(encoding="utf-8"), values)
    elif path == "several/":
        values.update(several_values(language, catalog, root))
        values["body"] = fill((SITE / "several.html").read_text(encoding="utf-8"), values)
    elif path == "operations/":
        values.update(guide_values(catalog, root, guide))
    elif path == "api/":
        values.update(api_values(catalog, root, guide))
    else:
        # The root's 404.html (the English one) sends a visitor reading another language to that language's 404.html
        # (boreale-site's lang.js); the site's path tells it where.
        values.update(
            {
                "title": catalog["lost_page_title"],
                "description": html.escape(catalog["lost_text"], quote=True),
                "hero": fill((SITE / "lost.html").read_text(encoding="utf-8"), values),
                "body": "",
                "lost": f' data-lost="{root}"' if language == ENGLISH else "",
            }
        )
    if path:
        values["structured"] = page_data(language, path, values["title"], html.unescape(values["description"]))
    return BRIDGE.links_out(fill(template, values))


def structured_data(language: str, catalog: dict) -> str:
    """What the page is, for search engines: schema.org's SoftwareApplication, in the page's language. A data block,
    which the Content-Security-Policy leaves alone."""
    data = {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        "name": "Lantern Bridge",
        "description": catalog["description_bridge"],
        "url": SITE_URL + folder(language),
        "codeRepository": REPO,
        "applicationCategory": "UtilitiesApplication",
        "operatingSystem": "Linux, macOS, Windows, Docker",
        "license": "https://spdx.org/licenses/MIT.html",
        "inLanguage": boreale.html_lang(language),
        "isPartOf": {"@type": "SoftwareSourceCode", "name": "Lantern", "url": LANTERN_URL},
    }
    questions = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "inLanguage": boreale.html_lang(language),
        "mainEntity": [
            {
                "@type": "Question",
                "name": catalog[f"{key}_q"],
                "acceptedAnswer": {"@type": "Answer", "text": catalog[f"{key}_a"]},
            }
            for key in HOME_QUESTIONS
        ],
    }
    return data_blocks(data, questions)


def data_blocks(*blocks: dict) -> str:
    return "".join(
        '<script type="application/ld+json">'
        + json.dumps(block, ensure_ascii=False).replace("<", "\\u003c")
        + "</script>"
        for block in blocks
    )


def sitemap(paths: tuple) -> str:
    """sitemap.xml, each page dated by the last commit that touched its sources (a shallow clone dates none)."""
    site = boreale.changed(ROOT, "site", "tools/build_site.py")
    lastmod = dict.fromkeys(paths, site)
    lastmod["operations/"] = {
        language: boreale.changed(
            ROOT, "docs/operations.md" if language == ENGLISH else f"docs/operations.{language}.md"
        )
        for language, _, _, _ in LANGUAGES
    }
    lastmod["api/"] = boreale.changed(ROOT, "docs/api.md", "site", "tools/build_site.py")
    return BRIDGE.sitemap(paths, languages=WRITTEN, lastmod=lastmod)


def page_data(language: str, path: str, title: str, description: str) -> str:
    """Structured data of a page below the home page: a web page of the Bridge's site, and the way to it. The API's
    reference is in English in every language."""
    home = SITE_URL + folder(language)
    name = title.removesuffix(" · Lantern Bridge")
    page = {
        "@context": "https://schema.org",
        "@type": "TechArticle" if path in ("operations/", "api/") else "WebPage",
        "headline" if path in ("operations/", "api/") else "name": name,
        "description": description,
        "url": home + path,
        "inLanguage": boreale.html_lang(ENGLISH if path == "api/" else language),
        "isPartOf": {"@type": "WebSite", "name": "Lantern Bridge", "url": SITE_URL},
    }
    trail = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Lantern Bridge", "item": home},
            {"@type": "ListItem", "position": 2, "name": name, "item": home + path},
        ],
    }
    return data_blocks(page, trail)


def main() -> None:
    global VERSIONS
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    out = Path(sys.argv[1])
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copytree(SITE / "assets", out / "assets")
    boreale.copy_assets(out)
    catalogs = boreale.catalogs(SITE / "i18n")
    template = (SITE / "template.html").read_text(encoding="utf-8")
    VERSIONS = boreale.latest_versions()
    paths = ("", "start/", "send/", "several/", "operations/", "api/")
    for language, _, _, _ in LANGUAGES:
        guide = "operations.md" if language == ENGLISH else f"operations.{language}.md"
        guide = (ROOT / "docs" / guide).read_text(encoding="utf-8")
        reference = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")
        for path in (*paths, None):
            target = out / folder(language) / ("404.html" if path is None else f"{path}index.html")
            target.parent.mkdir(parents=True, exist_ok=True)
            text = reference if path == "api/" else guide
            target.write_text(page_html(template, language, catalogs[language], path, text), encoding="utf-8")
    (out / "sitemap.xml").write_text(sitemap(paths), encoding="utf-8")
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITE_URL}sitemap.xml\n", encoding="utf-8")
    if os.environ.get("SITE_NOINDEX") != "1":
        (out / "llms.txt").write_text(
            BRIDGE.llms(
                "Lantern Bridge",
                "A gateway that presents an Ownfoil, AeroFoil or RomM server, a Tinfoil shop or plain folders of games as a Lantern server.",
                {language: catalogs[language]["description_bridge"] for language, _, _, _ in LANGUAGES},
                [
                    (
                        "Source code",
                        REPO,
                        "The Bridge's repository: the code, the configuration reference and the tests.",
                    ),
                    ("Lantern", LANTERN_URL, "The protocol the Bridge speaks."),
                    ("Specification", f"{LANTERN_URL}spec/", "The Lantern specification the Bridge follows."),
                ],
            ),
            encoding="utf-8",
        )
    host = boreale.urlparse(SITE_URL).hostname if hasattr(boreale, "urlparse") else SITE_URL.split("/")[2]
    if host and host != "github.io" and not host.endswith(".github.io"):
        (out / "CNAME").write_text(host + "\n", encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    print(f"build_site: {len(paths)} pages in each language in {out}")


if __name__ == "__main__":
    main()

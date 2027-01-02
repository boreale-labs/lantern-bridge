# The Bridge's website

`bridge.lantern.boreale.dev`, in the fifteen languages of Boréale's sites (English at the root, each other language in
its folder), on GitHub Pages (Settings › Pages › Source: GitHub Actions, custom domain `bridge.lantern.boreale.dev`).

| Page | What it is for |
| --- | --- |
| Home (`/`) | What it changes for someone who has a server already, then their own case: they turn on the places where their games are and see the library it makes. The way of a game from their shelf to the console; what the bridge does, a promise and its screenshot each; what else it does, five questions. Under nine phone screens in every language: what is added there takes the place of something. |
| Getting started (`/start/`) | The two files, written in the page from what the reader has, then the three steps to a paired console. Below, for who hesitates: without Docker, which file names are recognised, what each source gives, trust. |
| From Atlas to a console (`/send/`) | For a player rather than an operator: the five steps from a game on Atlas to its download on the console, with two pictures of a person's own pages. Atlas and Pulka lead here. The buttons it names are in `<em>`, as each app writes them (`tests/test_site_send.py` holds the bridge's own). |
| With a second bridge (`/several/`) | Mirrors, going on with one's other bridge and the standby, a picture each; what the machines need; four questions, one of which says what was only simulated. It speaks of the reader's own bridges alone. The details are in `docs/several-bridges.md`, in English. Its buttons are held by `tests/test_site_several.py`. |
| Operating guide (`/operations/`) | `docs/operations.md` and its translations, with their chapters beside them. |
| Reference of the API (`/api/`) | `docs/api.md`, in English, linked from the footer. |

It says what the bridge does today, plainly that nothing is released yet, and names no draft of the specification: the
text changes with the bridge.

For search engines and assistants, the home page carries its structured data (the software and its questions), every
other page a web page (a technical article for the guide and the reference) with its breadcrumb (`page_data()`), and
`llms.txt` says where things are.

| Path | What it is |
| --- | --- |
| `site/template.html` | What is around every page, in boreale-site's landscape (`library/boreale-site/docs/design.md`). `{{key}}` is the key's text in the language's catalog. |
| `site/home.html`, `site/start.html`, `site/send.html`, `site/several.html`, `site/lost.html` | The pages. |
| `site/i18n/<language>.json` | Their texts, in the fifteen languages. What Boréale's sites share (the menus, the footer) is `library/boreale-site`'s. |
| `site/assets/site.css` | What the landscape does not have: the shelf, the forms, the code, the guide. |
| `site/assets/*.js` | `shelf.js` (the home page's shelf), `config.js` (the two files), `identify.js` (the bridge's naming rule, held to it by `tests/test_site_identify.py`), `toc.js`, `code.js` (the copy buttons), `lang-key.js`. Every page reads without them. |
| `site/assets/covers/` | The covers of ten made-up games, on the shelf and in the screenshots. |
| `site/assets/shots/` | The administration's screenshots, taken by `tools/site_shots.mjs`. |
| `tools/site_scene.py` | The bridge drawn over the landscape's lake. |
| `tools/build_site.py` | `python3 tools/build_site.py build`; `SITE_OFFLINE=1` skips boreale.dev's `versions.json`. Standard library only. |
| `tools/check_site.py` | `python3 tools/check_site.py build`: the checks every Boréale site passes (links, catalogs, Content-Security-Policy, UTM, weight, no e-mail address). |

A text added goes in all fifteen catalogs, rewritten in the language rather than translated word for word. The site's
marks are the brand kit's (`boreale/branding/bridge/`).

`site/assets/social/` holds the picture of a shared link in each language. `tools/share_images.py` of `library/boreale-site` draws them from the built home pages: the scene, and the page's title.
Draw them again when one of those changes (Playwright for Python, and the package `fonts-noto-cjk`):
`python3 tools/build_site.py build && python3 library/boreale-site/tools/share_images.py build site/assets/social`.

## The screenshots

A change to the library, a person's games, the page of a game, the games sent, an invitation or the roles takes them again, in every language and
both themes, whole and cut for a phone:

```bash
uv sync
PYTHON=.venv/bin/python node tools/site_shots.mjs    # about four minutes; --language fr, --only library
```

It starts `tools/demo_serve.py` (a made-up library, its texts in `tools/demo_texts.json`) once per language, and needs
`playwright` for Node and Pillow. What each picture shows is `SHOTS`, at the top of the script: a page, the element the
picture starts at and the one it ends with. A page that moves changes one line there.

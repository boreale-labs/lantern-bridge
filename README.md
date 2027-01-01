<div align="center">

<picture>
  <source media="(prefers-color-scheme: light)" srcset=".github/readme/banner-light.webp">
  <img src=".github/readme/banner-dark.webp" alt="Lantern Bridge: your game libraries, served over Lantern" width="760">
</picture>

</div>

# Lantern Bridge

A self-hosted gateway that presents existing game libraries as one [Lantern](https://lantern.boreale.dev/?utm_source=github&utm_medium=readme) server: plain folders, Ownfoil, AeroFoil, RomM, any Tinfoil shop, or an S3, WebDAV or SFTP storage. Python, built on the [Lantern SDK](https://github.com/boreale-labs/lantern-sdk), with an administration in the browser.

[![Coming soon](https://img.shields.io/badge/status-coming%20soon-blue.svg)](#requirements)
[![ci](https://github.com/boreale-labs/lantern-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/boreale-labs/lantern-bridge/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSES/MIT.txt)

[Getting started](https://bridge.lantern.boreale.dev/start/?utm_source=github&utm_medium=readme) · [Sources](docs/sources.md) · [Administration](docs/administration.md) · [Running it in production](docs/operations.md)

> [!WARNING]
> **Coming soon.** Nothing is released yet. The development image, `ghcr.io/boreale-labs/lantern-bridge:dev`, follows `main` and can break.

## Requirements

- Docker on `linux/amd64` or `linux/arm64`, or Python 3.12 and [uv](https://docs.astral.sh/uv/) from a checkout.
- A client that speaks Lantern, such as [Pulka](https://github.com/boreale-labs/Pulka) (coming soon too).

## Run it

```sh
mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
docker run --name lantern-bridge -p 8080:8080 -v ./config:/config -v /srv/games:/games:ro ghcr.io/boreale-labs/lantern-bridge:dev
```

`/srv/games` is the folder of games, mounted read-only. Open `http://<host>:8080/admin/` and enter the one-time setup code printed in the log. Consoles only accept `https://`: [how to add it](https://bridge.lantern.boreale.dev/start/?utm_source=github&utm_medium=readme#https). Without a certificate, a setting lets an app that offers it use `http://` on your network only, after a warning: [what it costs](docs/administration.md#without-https). [Image tags and a locked-down compose file](docs/container.md)

## Services

The bridge does only what you turn on. The first start asks what it is for, and *Settings › Services* changes it later; what is off leaves the pages and the consoles. A bridge can live without games, for saves or shared play time only.

| Service | What is in it |
|---|---|
| Games | library, sheets and images, requests, games sent to a console, wishes, arrivals, cheats |
| Homebrew | Bivouac and other lists, GitHub releases |
| Downloads | kept games, waiting line, mirrors, passes while the bridge is down |
| Backups | game saves, app backups |
| Household | families, shared play time |
| Messages and alerts | messages, browser notifications, e-mail, alerts, RSS |
| Sharing and statistics | what consoles share, history, rankings |
| Between bridges | linked bridges, companion consoles, standby |
| Connections | Home Assistant (MQTT), webhooks, API, metrics |

[Each switch in detail](docs/administration.md#services)

## Sources

Several at once, merged by SHA-256. Every file is hashed before it is served.

| Source | What is read |
|---|---|
| `folder` | packages on the disk, hashed in place (recommended) |
| `ownfoil` | [Ownfoil](https://github.com/a1ex4/ownfoil)'s files, sheets and images, through its GraphQL API |
| `aerofoil` | [AeroFoil](https://github.com/luketanti/aerofoil)'s files, saves, cheats and requests |
| `romm` | [RomM](https://github.com/rommapp/romm) 5.3 or later: Switch games, sheets and covers |
| `s3`, `webdav`, `sftp` | the packages on an S3 or compatible storage, a WebDAV server (Nextcloud) or an SFTP server, without mounting it |
| `lantern` | another bridge, or any Lantern server: its games, sheets and covers, within the rights it gives |
| `tinfoil` | any shop with a Tinfoil index |

The files of a source are not modified, unless a folder is opened to changes (`writable = true`) to convert packages. AeroFoil also receives the saves, cheats and requests that clients send. [Configuration of each source](docs/sources.md)

## Features

- **Arrival folder**: drop the copies of your own games in one folder; the bridge waits for the copy to end, names and files them in your library, and [sets aside what it cannot](docs/sources.md#the-arrival-folder). Nothing is deleted or written over, and a filing can be undone. It has its page (*Library › Arrivals*), its command, API, notifications and webhooks.
- **Cleaning up**: [what your folders could do without](docs/administration.md#cleaning-up-the-folders) (old updates, duplicates, games nobody downloaded lately) and the room it would free, as a list to copy or export; nothing is deleted.
- **Game sheets** you can [correct or complete](docs/administration.md#changing-the-sheet-of-a-game): what you write, the age rating you choose, and the covers and screenshots you send, go before every source, and one gesture brings the source's value back.
- **Accounts and devices**: pairing by code, QR code or invitation; rights and an age limit per account; [the parents of a child](docs/administration.md#families), who set its age limit, pause it and answer what it asks for, from their own pages; each token bound to the device's key.
- **Administration** at `/admin/`: library, sources, activity, logs, settings, one account for the administration and for playing, four roles and your own permission by permission, two-factor sign-in, passkeys, OpenID Connect or proxy sign-in. By default it answers the local network only.
- **Homebrew**: what you choose from [Bivouac](https://boreale-labs.github.io/Bivouac/) or another list in the same open format, known risks first; each file is taken once from its author, checked, and served to every console from here. The releases of a GitHub repository too ([how](docs/administration.md#homebrew-sources)), and you are [told when a new version comes](docs/administration.md#homebrew-news).
- **People's pages** at `/account`: the library with their updates, their devices, activity and messages, the games and series they follow, the day each wished game comes out, the games they send to a console to be downloaded there, a page that says who can read what, and a status page that says which services work. RSS feeds, if you turn them on. An account with [a role](docs/administration.md#operators-and-roles) finds the administration pages in the same menu, below its own.
- **Messages** to and from the people who use the server, with buttons and answers.
- **Statistics and rankings**: who downloads what, when, and what is missing; the games and the time played only from the consoles whose user agreed.
- **E-mail**, off until you set it: invitations, forgotten passwords and what changes on an account, and the notifications or the summary each person chooses, what goes wrong for the administrators who ask, and your messages to many when you say so, through Resend or any SMTP server; an address that refuses them gets no more ([how](docs/mail.md)).
- **Integrations**: MQTT, [webhooks](docs/webhooks.md) for Home Assistant, n8n or a script, ntfy, Prometheus, Web Push (administrators and people, on phones and computers), metadata from [Atlas](https://github.com/boreale-labs/Atlas); one page with the state of each and [recipes](docs/administration.md#connections) to paste in Home Assistant, n8n, RomM, Grafana, Homepage, Homarr and Uptime Kuma, some acting through the [API](docs/api.md).
- **Backups** on a schedule: the settings alone, or [everything](docs/administration.md#complete-copy), accounts and pairings included, sealed with a recovery key only you have, to come back on another machine, [also sent to S3, WebDAV or SFTP](docs/administration.md#a-copy-off-this-machine); and storage for the encrypted backups of client apps.
- **Discovery** on the LAN: Lantern's datagram (UDP 47115) and DNS-SD.

<picture>
  <source media="(prefers-color-scheme: light)" srcset="site/assets/shots/library-light.webp">
  <img src="site/assets/shots/library-dark.webp" alt="The library page of the administration, with six made-up games" width="100%">
</picture>

<table>
<tr>
<td width="33%">

<picture>
  <source media="(prefers-color-scheme: light)" srcset="site/assets/shots/player-light.webp">
  <img src="site/assets/shots/player-dark.webp" alt="The games of a member on their own pages, with what is new and what waits for an update" width="100%">
</picture>

</td>
<td width="33%">

<picture>
  <source media="(prefers-color-scheme: light)" srcset="site/assets/shots/invitation-light.webp">
  <img src="site/assets/shots/invitation-dark.webp" alt="An invitation: the address of the server and the code to type" width="100%">
</picture>

</td>
<td width="33%">

<picture>
  <source media="(prefers-color-scheme: light)" srcset="site/assets/shots/messages-light.webp">
  <img src="site/assets/shots/messages-dark.webp" alt="A message with an image and three answers" width="100%">
</picture>

</td>
</tr>
</table>

## Development

```sh
git clone --recurse-submodules https://github.com/boreale-labs/lantern-bridge   # sdk/ is the Lantern SDK
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run lantern-bridge --version
uv run lantern-bridge serve --port 8080   # then: curl http://127.0.0.1:8080/.well-known/lantern
```

Python 3.12 or later. The Lantern SDK is the `sdk/` submodule, fixed on a commit (`git submodule update --init` after a pull). [CONTRIBUTING.md](CONTRIBUTING.md) says how to propose a change; a security flaw is reported privately, as [SECURITY.md](SECURITY.md) says.

The conformance suite of the specification runs in CI against the bridge, over fake upstreams.

## Documentation

- [Sources](docs/sources.md): each kind of source, and how a file is identified.
- [Several bridges](docs/several-bridges.md): which link for what, what goes on when a machine is off, behind a home router, over Tailscale, moving a bridge.
- [Mirrors](docs/mirrors.md): other machines that keep copies of the most wanted games, and give them to the consoles, also while the bridge is down.
- [Linked bridges](docs/linked-bridges.md): share games between bridges, choose what each one sees, how much it may take, who sees what it gives, and let your consoles go on with your other one when this one is down.
- [Standby](docs/standby.md): another bridge that keeps sealed copies of yours, and takes over when you ask.
- [Administration pages](docs/administration.md): what each does, and its settings in `config.toml`.
- [Lists of web sites](docs/site-lists.md): how a site such as Atlas keeps a person's own list of games in their account.
- [E-mail](docs/mail.md): setting it up, what is sent, what each one chooses, and what is kept.
- [API](docs/api.md): for scripts and other tools, off by default.
- [The waiting line](docs/queue.md): when too many consoles download at once, who goes first, the fast passes.
- [Where the downloads slow down](docs/network.md): what holds them back, what a console can take, the metrics.
- [RSS feeds](docs/feeds.md): new games, answers to requests, maintenances and what needs an administrator's attention, in a feed reader.
- [In a container](docs/container.md): images, compose file, pairing from the command line.

The [Lantern Bridge site](https://bridge.lantern.boreale.dev/?utm_source=github&utm_medium=readme) (15 languages) walks through the sources, pairing and the administration pages. To run the bridge in production (hardened install, backups and restores, the index, sources that stop answering, updates, access to the pages), read [docs/operations.md](docs/operations.md) (English; [français](docs/operations.fr.md), [Deutsch](docs/operations.de.md), [Español](docs/operations.es.md), [Español (Latinoamérica)](docs/operations.es-419.md), [Italiano](docs/operations.it.md), [Nederlands](docs/operations.nl.md), [Português](docs/operations.pt.md), [Português (Brasil)](docs/operations.pt-BR.md), [Русский](docs/operations.ru.md), [日本語](docs/operations.ja.md), [한국어](docs/operations.ko.md), [简体中文](docs/operations.zh-Hans.md), [繁體中文](docs/operations.zh-Hant.md), [Français (Canada)](docs/operations.fr-CA.md)). The protocol is on [lantern.boreale.dev](https://lantern.boreale.dev/?utm_source=github&utm_medium=readme).

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) · [Code of conduct](CODE_OF_CONDUCT.md) · [Security](SECURITY.md)

Issues and pull requests go on this repository. A change to the protocol itself is proposed in [the specification's repository](https://github.com/boreale-labs/lantern). A security flaw is reported privately, as [SECURITY.md](SECURITY.md) says.

## How it's made

[![Human-led, AI-assisted](https://raw.githubusercontent.com/boreale-labs/boreale/main/branding/badge-ai.svg)](https://boreale.dev/how/?utm_source=github&utm_medium=readme)

Lantern Bridge is built by [JigSawFr](https://github.com/JigSawFr), a full-stack
engineer who has shipped production software for years, with AI coding
assistants as part of the toolbox.

- **I decide**: architecture, scope, what ships and what doesn't.
- **AI helps write**: first drafts of code and tests, docs, and the translations.
- **I review everything**: every change is read, tested and signed before it
  reaches `main`.

Nothing in the bridge calls an AI service. More on [boreale.dev](https://boreale.dev/how/?utm_source=github&utm_medium=readme).

## License and credits

**MIT**, see [`LICENSES/MIT.txt`](LICENSES/MIT.txt); every file says its licence ([REUSE](https://reuse.software/)). Maintained by [JigSawFr](https://github.com/JigSawFr), part of [Boréale](https://boreale.dev/?utm_source=github&utm_medium=readme).

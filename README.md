<div align="center">

<picture>
  <source media="(prefers-color-scheme: light)" srcset=".github/readme/banner-light.webp">
  <img src=".github/readme/banner-dark.webp" alt="Lantern Bridge: keep your server, add your consoles" width="100%">
</picture>

### Lantern Bridge — Present your game libraries to Lantern.

It reads the games in your folders, Ownfoil, AeroFoil or RomM,<br>and shows them to your consoles as one library.

[![Coming soon](https://img.shields.io/badge/status-coming%20soon-blue.svg)](#try-it-today)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSES/MIT.txt)

[**Try&nbsp;it&nbsp;in&nbsp;your&nbsp;browser**](https://bridge.lantern.boreale.dev/?utm_source=github&utm_medium=readme) ·
[**Try&nbsp;it&nbsp;at&nbsp;home**](#try-it-today) ·
[**Documentation**](#documentation) ·
[**What&nbsp;is&nbsp;Lantern?**](https://lantern.boreale.dev/?utm_source=github&utm_medium=readme)

</div>

> [!WARNING]
> **Coming soon.** Nothing is released yet. A development image follows every change, for the curious, and it can break.

## It reads, it never touches

<picture>
  <source media="(prefers-color-scheme: light)" srcset="site/assets/shots/library-light.webp">
  <img src="site/assets/shots/library-dark.webp" alt="The library page of the administration: six made-up games with their covers, their versions and their sizes" width="100%">
</picture>

Your games stay where they are: nothing is moved, renamed or changed. The bridge runs beside your server, makes one library of all your places, and gives each file the checksum that proves it whole. The one server it writes to is AeroFoil: the saves, cheats and requests that an app sends. Apps that speak [Lantern](https://github.com/boreale-labs/lantern), such as [Pulka](https://github.com/boreale-labs/Pulka) (coming soon too), browse it and download from it.

| Your games are in | What the bridge brings |
|---|---|
| plain folders | read in place, the fastest way |
| [Ownfoil](https://github.com/a1ex4/ownfoil) | the games, with their descriptions and pictures |
| [AeroFoil](https://github.com/luketanti/aerofoil) | the games, with their saves, cheats and requests |
| [RomM](https://github.com/rommapp/romm) | the Switch games, with their sheets and covers |
| any Tinfoil shop | the games of its index |

## Everyone gets their own shelf

<table>
<tr>
<td width="50%">

<picture>
  <source media="(prefers-color-scheme: light)" srcset="site/assets/shots/player-light.webp">
  <img src="site/assets/shots/player-dark.webp" alt="The account of a child in the administration: the rights, and an age limit of 10" width="100%">
</picture>

</td>
<td width="50%">

<picture>
  <source media="(prefers-color-scheme: light)" srcset="site/assets/shots/invitation-light.webp">
  <img src="site/assets/shots/invitation-dark.webp" alt="An invitation in the administration: the server's address and the code to type on the console" width="100%">
</picture>

</td>
</tr>
</table>

One account per person: full, child or guest. Set an age limit, and the games rated above it leave their shelf. To invite someone, give a name and what they may do: their console pairs with a code, and you take its access back at any time.

## A word to the whole house

<picture>
  <source media="(prefers-color-scheme: light)" srcset="site/assets/shots/messages-light.webp">
  <img src="site/assets/shots/messages-dark.webp" alt="A message about a race night, with its picture, three possible answers and the number of people who saw it" width="100%">
</picture>

Announce a game night, ask who is coming, and read the answers on the same page. And when you want more:

- **Requests.** Your players ask for a game. You answer, and they see it.
- **Statistics, if they agree.** Only the consoles whose player said yes are counted.
- **Alerts** in your browser, ntfy, a webhook or Home Assistant, when a source stops answering.
- **Your own sign-in**: Authelia, Authentik or any OpenID Connect provider.
- **Backups** on a schedule, read back before they are kept, and encrypted ones that the consoles' apps keep here.

By default, only your local network reaches its pages, and a new device reads nothing before it is paired.

## Try it today

A PC or an ARM board with Docker:

```sh
mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
docker run --name lantern-bridge -p 8080:8080 -v ./config:/config -v /srv/games:/games:ro ghcr.io/boreale-labs/lantern-bridge:dev
```

Replace `/srv/games` with your folder of games. Then open `http://<host>:8080/admin/`: the log gives a one-time setup code, and a guide takes it from there. [Getting started](https://bridge.lantern.boreale.dev/start/?utm_source=github&utm_medium=readme) has the whole way, and [In a container](docs/container.md) the tags and a locked-down compose file.

## Documentation

- [The places where your games are](docs/sources.md): each kind of source, and how a file is recognised.
- [The administration pages](docs/administration.md): what each does, and its settings.
- [In a container](docs/container.md): the images, a compose file, pairing a device.

The [Lantern Bridge site](https://bridge.lantern.boreale.dev/?utm_source=github&utm_medium=readme) (15 languages) walks through the sources, pairing and the administration pages. To run the bridge in production (hardened install, backups and restores, the index, sources that stop answering, updates, access to the pages), read [docs/operations.md](docs/operations.md) (English; [français](docs/operations.fr.md), [Deutsch](docs/operations.de.md), [Español](docs/operations.es.md), [Español (Latinoamérica)](docs/operations.es-419.md), [Italiano](docs/operations.it.md), [Nederlands](docs/operations.nl.md), [Português](docs/operations.pt.md), [Português (Brasil)](docs/operations.pt-BR.md), [Русский](docs/operations.ru.md), [日本語](docs/operations.ja.md), [한국어](docs/operations.ko.md), [简体中文](docs/operations.zh-Hans.md), [繁體中文](docs/operations.zh-Hant.md), [Français (Canada)](docs/operations.fr-CA.md)). The protocol is on [lantern.boreale.dev](https://lantern.boreale.dev/?utm_source=github&utm_medium=readme).

## Contributing

[![ci](https://github.com/boreale-labs/lantern-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/boreale-labs/lantern-bridge/actions/workflows/ci.yml)

[CONTRIBUTING.md](CONTRIBUTING.md) · [Code of conduct](CODE_OF_CONDUCT.md) · [Security](SECURITY.md)

Issues and pull requests go on this repository. A change to the protocol itself is proposed in [the specification's repository](https://github.com/boreale-labs/lantern). A security flaw is reported privately, as [SECURITY.md](SECURITY.md) says.

<details>
<summary><b>Development</b></summary>
<br>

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

</details>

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

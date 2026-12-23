<div align="center">

<img src=".github/readme/banner.png" alt="Lantern Bridge" width="100%">

### Lantern Bridge — Present your game libraries to Lantern.

**Lantern · Ownfoil · AeroFoil · RomM · Tinfoil**

[![ci](https://github.com/boreale-labs/lantern-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/boreale-labs/lantern-bridge/actions/workflows/ci.yml)
[![Coming soon](https://img.shields.io/badge/status-coming%20soon-blue.svg)](#-releases)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSES/MIT.txt)

[**Documentation**](https://bridge.lantern.boreale.dev/?utm_source=github&utm_medium=readme) ·
[**Specification**](https://lantern.boreale.dev/?utm_source=github&utm_medium=readme) ·
[**SDK**](https://github.com/boreale-labs/lantern-sdk) ·
[**Features**](#-features) ·
[**Quick&nbsp;start**](#-quick-start) ·
[**Releases**](#-releases)

</div>

---

A gateway that presents a library which does not speak [Lantern](https://github.com/boreale-labs/lantern) yet (an [Ownfoil](https://github.com/a1ex4/ownfoil) or an [AeroFoil](https://github.com/luketanti/aerofoil) server, a [RomM](https://github.com/rommapp/romm) library, any Tinfoil shop, or plain folders of games) as a Lantern server, so that Lantern clients can browse it, download from it and sync with it. It runs next to your library, changes nothing in it, and is built on the [Lantern SDK](https://github.com/boreale-labs/lantern-sdk)'s Python server toolkit.

> [!WARNING]
> **Coming soon.** Nothing is released yet. To try it, use the development image, `ghcr.io/boreale-labs/lantern-bridge:dev`, which follows every change and can break (see [In a container](#-in-a-container)), or a checkout (see [Development](#-development)). It follows the latest draft of the specification until 1.0.

## ✨ Features

- 🗂️ **Sources** — plain folders, any Tinfoil shop, Ownfoil (its GraphQL API and live changes) AeroFoil (saves, cheats, requests, content rating) and RomM (its Switch games with their sheets and covers, through a read-only token), several at once, merged by SHA-256.
- #️⃣ **Hashes** — Lantern asks for the SHA-256 of every file. The recommended way is to mount the games read-only in the bridge, which hashes them on disk and serves them itself; a remote mode, slower and documented as a fallback, hashes what it downloads once.
- 🔐 **Pairing and tokens** — everything the SDK's toolkit does: pairing with a code or a QR code, device-bound tokens, invitations, a rating cap carried by the token.
- 👤 **Pages for each account** — a person signs in at `/account`, sees their devices and their activity, and approves a new device for themselves, without the administration. A Lantern app can show them the same on the console.
- 💬 **Messages** — people write to whoever runs the server from their Lantern app or their page, and the administrators answer, or announce something to everyone: with a title, an image, buttons that open a game or a link, and a question whose answers they count. They write it when they have the time, and it leaves when they choose. They see who saw each one, among the people who agree to say so. They can also write only to the consoles that filters find, those on an old system for example, once their users agreed to it.
- 🗝️ **App backups** — the consoles' apps keep encrypted backups of their own settings and activity here. The bridge cannot read them; it shows who keeps how many, their size and their date.
- 📊 **Telemetry, with their agreement** — a console can tell you its system, its games, its homebrew and its play time by week. Its app asks first, and the person sees, stops and erases what was sent. If they choose it, the bridge also keeps the history of what changed.
- 📈 **Statistics** — how many consoles are on which system, model and app, which games and homebrew they have and how many are outdated, today and day by day, with a comparison, filters and a list to sort, the time played week by week, and what was downloaded here since a version came. Only the consoles whose user agreed are counted, and the counts name nobody.
- 🏆 **Rankings, with their agreement** — the most played, rising, most installed and most downloaded games of the server, which the apps show to every account: an order alone, with no name and no number. You choose how many accounts a game needs, from 1.
- 🖥️ **A small web interface** — status of the sources and of the hashing queue, devices to approve, live logs, configuration.
- 📡 **Found on its own** — on the local network the bridge answers Lantern's discovery datagram (UDP 47115) and announces itself with DNS-SD (`_lantern._tcp`), so a console or a phone lists it without an address typed.
- 🛡️ **Distrustful of its upstream** — it follows no URL outside the origin it was configured with, and caps what it reads.
- 🧪 **Tested against the specification's conformance suite**, over fake upstreams, in CI.

## 🚀 Quick start

Nothing is released yet, so the bridge runs from a checkout (Python 3.12 or later, [uv](https://docs.astral.sh/uv/)). It serves the Switch packages of the folders you list in `config.toml` (created on the first run, with the server's uid), once they are hashed; any Lantern client, or `curl`, can shake hands with it:

```sh
git clone --recurse-submodules https://github.com/boreale-labs/lantern-bridge
cd lantern-bridge && uv sync
uv run lantern-bridge serve --port 8080
curl http://127.0.0.1:8080/.well-known/lantern
```

A folder is a source in `config.toml`, and its files are named `Name [0100ABCD00010000][v0].nsp`:

```toml
[[sources]]
id = "games"
kind = "folder"
path = "/games"
```

A package cut in parts to fit a FAT32 card is read as one file: `Name [0100ABCD00010000][v0].nsp.00`, `.nsp.01`… (also for `.xci`, `.nsz` and `.xcz`, and the old `.xc0`, `.xc1`… and `.ns0`… suffixes), or a folder named like the package (`Name [0100ABCD00010000][v0].nsp/`) holding the files `00`, `01`… (the console's concatenation file; its archive bit is not read, the name is enough). The parts count as one title in the library: the size is the sum, the SHA-256 is the one of the parts end to end, and a download (ranges included) is read across them, so the console receives the whole package. The parts must run from 0 without a gap, in the same folder; a set with a gap is not served and is listed among the files the names do not identify. Only the first part is a row of the index. Such a package cannot be converted (nsz) from the pages.

`lantern-bridge status` shows the hashing progress, and `lantern-bridge rehash` computes it again.

`lantern-bridge inspect <file>` (`--json` for a machine) lists what a game package says of itself without any key: for a NSP, NSZ, XCI or XCZ (the first part of a cut one), the format, the files it holds and how many are NCA, the cartridge partitions and whether a XCI is trimmed, each ticket's title id and key generation (which gives the system version the game asks for at least), the id, type and version of the `*.cnmt.xml` files that tools like NSC_Builder add, the display version, titles and languages of a `*.nacp.xml`, the system version a `*.cnmt.xml` asks for (`RequiredSystemVersion`, as `18.1.0`; without one, the floor a ticket's key generation implies, marked as such), and the size the game takes once installed (the NCA as they are; for a NCZ, where its sections end once decompressed, read from two numbers per section: the key and the counter that follow them are never read). The reader never opens an NCA (so no name, publisher or icon is taken from inside a game), a ticket's key block, the encrypted part of a cartridge header or the key of a NCZ section, and refuses a hostile header (a huge count, a name with `..`, a size that overflows) instead of following it.

**The package says who a file is, before its name does.** When a game is hashed, the bridge reads its ticket and its `*.cnmt.xml`: the id and version they state are the file's. A file whose name carries no `[id]` (ignored until now) is a game of the library by what it holds; a name that says another id or another version than the package is served as the package says, and listed among the things to check (`/admin/library/checks`, "The name says another file than the package"). A plain package without ticket nor xml keeps its name. What was read is kept in `packages.sqlite3` (`schema` 1) beside the index, so that a file that did not change is not read again; a file from a newer bridge is read as absent and never written over. The installed size is given to the clients (`installed_size`) when it is exact, and the display version of a `*.nacp.xml` (`version_name`, the version people read, never compared). The system version a game asks for is given too (`min_system`, spec § 6.1), so that a client warns a console on an older system before the download: `exact` when a `*.cnmt.xml` states it (a client may then refuse the game), otherwise the minimum a ticket's key generation implies, which is only ever a warning. The page of a title shows it beside each file (`≈` for a minimum). The console a game is made for (`consoles`, Switch 1 or Switch 2) is not given: a package states it only in a part that takes a key to open, the bridge has none, and the specification forbids guessing it from the id or the name; for a client, absent means not known.

**A shop's file with no `[id]` in its name is known by its header.** On a RomM, a Tinfoil shop or an AeroFoil, the bridge reads the table of files of such a package with range requests, then its `*.cnmt.xml` or its ticket: three or four requests and a few hundred bytes for a usual NSP, at most 24 requests and 512 KiB, one file at a time and each shop on its own, so a slow one holds back no other. No key is used and no encrypted content is asked for. The answer is kept until the file changes; a request that fails is tried again later. Nobody sees the file, so the bridge does not guess: a cartridge dump (XCI, XCZ) and a package without ticket nor xml say nothing of their id, and a file that holds several packages, contradicts itself, or is an update that does not say its version is left out too. *Library › Ignored files* says which case it is; adding `[title id]` (and `[v65536]` for an update) to the name settles it, and so does choosing the game by hand (below). A shop that ignores range requests cannot be read this way. A `.nup` says all of itself, so its name never counts: the bridge reads its table of contents and the description of its game, a few MiB for a big one (never more than 96 MiB).

**A person may say which game an ignored file is.** On *Library › Ignored files*, an administrator presses *Choose the game* beside a package that nothing identifies, of a folder or of a shop: the page suggests games from the name of the file (the names Atlas and the library hold), searches others, or takes an id, and asks whether the file is the game, an update (with its version) or a DLC (with its number or its id). Nothing is picked for you. The file is then hashed and served like the others, under the name it has: neither the file nor its name is changed. The choice is for that very file (its source, path, size and date, and its SHA-256 once known); it outlives restarts and scans, can be changed or removed on the same page, and is dropped when another file takes its place. What a file says of itself comes first: a choice its header contradicts is refused, and when a header read later says another game, the choice is no longer used, *Home* and the page say so, and the file is served as what it says, or ignored again when that is not enough. A file its source no longer lists keeps its choice in case it comes back. Each change is a line of the journal, without path or name (`associated`, `association_removed`, `association_lost`, `association_conflict`). The choices are in `associations.json` (`schema` 1, 0600), which is in the backup; one from a newer bridge is read as absent and never written over.

A device has to be **paired** before it reads anything (only the handshake is open). `lantern-bridge invite` prints a code for a new device (`--user`, `--devices`, `--hours`, `--admin`), which the device enters in its Lantern client. To let anyone who can reach the server read it instead, set `public = true` in `config.toml`; that is not recommended outside a network you trust.

### 🛒 A Tinfoil shop as a source

```toml
[[sources]]
id = "shop"
kind = "tinfoil"
url = "http://nas.lan:8465/"
user = "me"                 # optional; the password is read from this variable, never from the file
password_env = "SHOP_PASSWORD"
```

The bridge reads the shop's JSON index (and the directories it names), then reads each file **once**, in the background and at `remote_rate` megabytes per second (10 by default, `0` for no limit, shared by the shops being hashed at the same time), to compute its SHA-256, and relays the shop's bytes afterwards, ranges included. The first pass therefore moves the whole library through the bridge: **mounting the games read-only in the bridge and using a `folder` source is faster and recommended**. The shop is treated as untrusted: the bridge follows nothing outside its origin, caps what it reads and ignores names that would leave a folder. A file present in a folder and in a shop is one app, served by the folder.

#### A shop with a self-signed certificate

A shop on `https://` is read only if its certificate passes the usual check. Otherwise (self-signed, expired, made for another name…) the bridge sends it **nothing, not even the login**, and the *Sources* page shows the fingerprint of its key (SHA-256 of the certificate's public key, the form Lantern uses) with three choices: trust it until the bridge restarts, pin it, or refuse it. Refusing is the default, and every choice can be changed there. The last two are kept with the source, and can be written by hand:

```toml
pin_spki = "<64 hexadecimal digits>"      # accept this key, and only this one
# refuse_spki = "<64 hexadecimal digits>" # or: never accept it, and stop asking
```

With an accepted key, the certificate is compared at the end of each TLS handshake, before a byte of the request is written; another key, even under a recognised certificate, blocks the shop and the bridge asks again. A certificate renewed with the same key stays accepted. Without a decision the usual check applies: it is never turned off for all shops. This applies to `tinfoil`, `ownfoil`, `aerofoil` and `romm` sources; it is a rule of the bridge, outside the Lantern specification (which covers a client and its Lantern server).

### 🦊 An Ownfoil as a source

```toml
[[sources]]
id = "ownfoil"
kind = "ownfoil"
url = "http://nas.lan:8465/"
user = "me"                 # optional; the password is read from this variable, never from the file
password_env = "OWNFOIL_PASSWORD"
```

The bridge asks Ownfoil's GraphQL API (`/api/graphql`) for what it holds: each file (identified by Ownfoil, not guessed from a name), then the **sheets** (name, summary, description, developer, publisher, release date, genres, languages) and the **images** (icon, banner and screenshots Ownfoil stores itself), which the bridge serves on its own address. An image Ownfoil only points to elsewhere is not fetched, and a file is taken for an image only if its first bytes say so. The files themselves are read once to be hashed and relayed afterwards, like a Tinfoil shop's: **mounting the games read-only and adding a `folder` source is faster**, and the folder then serves the files while Ownfoil keeps giving the sheets.

If the account may read Ownfoil's live feed (`/api/ws`, administrators only), the bridge reads the shop again as soon as a task of Ownfoil ends, instead of waiting for the next regular read (every five minutes). Without it, nothing is lost.

### 🪂 An AeroFoil as a source

```toml
[[sources]]
id = "aero"
kind = "aerofoil"
url = "http://aerofoil:8465/"
user = "bridge"            # the service account
password_env = "AEROFOIL_PASSWORD"

[[sources.logins]]         # optional: Lantern account "alice" acts as this AeroFoil user
account = "alice"
user = "alice"
password_env = "AEROFOIL_ALICE"
```

The shop is read like any Tinfoil shop (the bridge introduces itself as a Tinfoil client, which AeroFoil needs to
answer its index). An AeroFoil reached over HTTPS that checks its host (Tinfoil's `Hauth`) also needs
`hauth_env = "AEROFOIL_HAUTH"`: the variable holds the value AeroFoil stored from its first administrator
connection (*Settings › Shop*), and the `url` must use the host name AeroFoil is set up with. The *Add a source* form has a field for it too. On top of it, the first `aerofoil` source of the file also gives:

- **Saves.** The bridge keeps its own copy of each account's backups and mirrors it both ways: a backup made
  through Lantern is uploaded (`account` and `device` kinds, as AeroFoil's save types), and one that only
  AeroFoil has (from CyberFoil, say) is brought over, zip archives only. A backup deleted on one side is
  deleted on the other. The bridge turns encrypted backups off, since AeroFoil keeps plain archives.
- **Cheats.** The cheat sets of AeroFoil appear as Lantern cheat sets. A client with the `cheats.write` scope
  writes through to AeroFoil, whose login must then be an administrator's, or the write is refused.
- **Requests.** A request is also made on AeroFoil, and when AeroFoil closes it (`done`) or denies it
  (`declined`), the account is told. An answer given on the bridge's own page (*Game requests*) stays there: AeroFoil
  is not told of it.

A stock AeroFoil needs three settings for this to work (checked against a running AeroFoil 2.6, without its Lantern support):

- *Settings › Shop › Encrypt the shop* must be **off**, or encrypted for a key of the bridge's (below): AeroFoil encrypts its index for Tinfoil's key by default, and the bridge cannot read that (the source then says the index is encrypted).
- Each account needs *shop access*, and *backup access* for the saves; the cheat writes need an administrator.
- AeroFoil takes a Basic login for the shop, the saves and the cheat files, but keeps the cheat list, cheat writes and requests behind a web session, so for those the bridge signs in through the `/login` form with the same user and password and keeps the session cookie. AeroFoil's failed-login protection applies to it like to any browser, so a wrong password repeated will lock the bridge's address out.

A Lantern account with no `logins` entry acts as the service account; with neither, nothing is mirrored for it.
The age-rating ceiling is not read from AeroFoil: set it on the Lantern token.

#### An AeroFoil that keeps its index encrypted

If the shop's encryption has to stay on, the bridge can have a key of its own, which AeroFoil then encrypts for:

```sh
lantern-bridge aerofoil-key -o /config/aerofoil-index.pem
```

It writes the private key (readable by you only, never over an existing file) and prints the public key: paste it in AeroFoil under *Settings › Shop › Public key*, keep the encryption on, and name the file in the source:

```toml
index_key_file = "/config/aerofoil-index.pem"
```

**Tinfoil can then no longer read that AeroFoil**: the key is one for the whole shop, and Tinfoil's private key is in the console. Use it only when the bridge (so Lantern clients) is what reads the library. The key is not in the backup of the bridge's settings; keep a copy of the file, as without it the source reads nothing.

### 🖥️ Administration pages

Open `http://<host>:8080/admin/`. The first time, the server writes a one-time **setup code** in its log (look for `setup code`); enter it with the name and password you want for the owner. You are then signed in, and the **setup guide** opens (`/admin/start`), one step at a time: it offers the folders of games it can see (`/games`, `/mnt`, `/media`, `/srv`…; only names are read), follows the first read, then shows the address to type on a console, with a QR code, and the console's request to approve. Consoles only accept `https://`: opened over `http://`, the guide says so and leads to [how to add it](https://bridge.lantern.boreale.dev/start/?utm_source=github&utm_medium=readme#https). The pages then let you see the hashing progress and the sources, approve or refuse the devices that ask to pair, revoke a device, follow the logs live, and:

- **Library**: every title the bridge knows, as a shelf or a dense list (search, kind: games, updates, DLC and, when an AeroFoil gives some, the titles that have cheats; source, console, hashing state, sort), each title tagged Switch 1 or Switch 2 from its title id (`01…` or `04…`; a Switch 2 Edition that keeps its Switch 1 id shows as Switch 1; an unknown prefix shows nothing), and the exports carry it as `console` and a page per title: its games, updates and DLC, its files by source with their SHA-256, its cheats, what Atlas says of it, and a button to hash one file or the whole title again (`lantern-bridge rehash --title <id>` does the same). In the list, the Name, Version and Size headers sort both ways, and ticking titles opens a bar to hash them again together or to export them (CSV; the page's filters can be exported too, `/admin/library/export?format=csv&q=…`). The pages are paged, so a catalog of tens of thousands of titles stays light. A folder source can be opened to changes with `writable = true` (a checkbox when adding it, a button on the Sources page; off by default, and then the volume can stay read-only): the title page then offers to delete a file from the disk, with a confirmation, and the journal notes it (a count, never a name). Only a plain file of that folder, listed for that title, can be deleted: a link is never followed out of the folder. In the list, the Name, Version and Size headers sort both ways, and ticking titles opens a bar to hash them again together or to export them (CSV; the page's filters can be exported too, `/admin/library/export?format=csv&q=…`). The pages are paged, so a catalog of tens of thousands of titles stays light.
- **Activity**: what the bridge is doing, live (the transfers, by the name of their title and of their console, the conversions, the hashing), in one line when nothing goes on; under it, for who may read it, the journal, with a search and six filters (files, consoles, accounts, messages, sign-ins, bridge). The line of a scan opens on the names of its files until the bridge restarts: the journal itself keeps no name. The *Traffic* tab has the rates, the last 24 hours, the machines that called the library and the last days; *Full screen* shows the figures to a screen across the room. Simple requests (the container's health check on `/.well-known/lantern`, a browser on `/` or `/favicon.ico`, a scanner's guesses) are counted apart and never make a machine or a rate; a request with a token is always the library's. (The live blocks arrive over one server-sent stream each, `/admin/live`, sent when the content changes; the server looks again at once when something happens (a pass ends, a file is hashed, a journal line is written, a request starts or ends), every second while a transfer or a rate is moving, and every five seconds otherwise; a browser without `EventSource` asks again every two seconds.)
- **Developer** (off unless `developer = true`): the last requests, the slowest hashing, a title as raw JSON, a few actions.
- **Settings**: a page for each subject, in four groups (the server, the alerts and connections, the people, the safekeeping), with how each one stands said on the first page. A search box finds a setting by its name, its explanation or its key in `config.toml`, and leads to it. A value that cannot be kept is explained beside its field, with what was typed still there; leaving a page with a change that is not saved asks first, and so does a change that erases something or opens the library to everyone. After a save, *Undo* is beside the word that says so. The pages write `config.toml` (keeping the keys it does not know); the bridge applies it as soon as it is saved, **with no restart**: it builds a new server from the file, swaps it in (the administrator stays signed in, a download in progress finishes on the old one), and the settings file is watched, so a hand edit is applied within a few seconds too. A file that does not load, or a server that cannot start, leaves the running one as it is and the pages say why. Only the address and port the server listens on (`--host`, `--port`) need a restart.
- **Sources**: add, remove, reorder and test a folder or a shop; each shows its state (reachable, **degraded**, unreachable) and, for a shop, how long its last read took.
- **Home**: one sentence says whether everything works, then *Needs your attention* lists what waits for a decision, the most urgent first, each with its button: a source that does not answer (*Read again*), a certificate to decide on, a console that asks to connect, with its code, a person who wrote. Under it, the state of the bridge, a line for each part: sources, games and how far their verification is, disk, backup, access, version. Then the games most downloaded this week, counted only on the consoles that share their downloads (the page says how many; without one, the block is not there), and what is new in the library. Each role reads only what it may open: a console or a person is named only to who can answer them.
- **Dots on the menu**: a small count marks where something needs a look (*Home*, a source that does not answer, a device waiting to pair, titles to check, a failed conversion; red when broken, amber when worth a look) or is going on (transfers, conversions in progress). An entry of the menu that holds several pages adds up theirs, and so does the phone's *Menu* button. They update live; the read-only account sees only its own pages' dots.
- **Sessions** (in *Settings*): who is signed in to the pages, from where (address and browser) and since when, with a button to end one (yours included) or all the others at once; a session ends by itself after a while without use. A sign-in that is blocked after too many wrong passwords is a line of the journal (no address in it), and so is a session ended from the page.
- **Export and import** (in *Settings*): the settings as one TOML file to keep or give to another bridge (no password in it: a source only names the variable that holds it). To import, choose a file or paste its text: the page lists what would change, and nothing is written until you confirm. The bridge keeps its own identity (`uid`) whatever the file says, and the import is a line of the journal like any save.
- **Install and alerts**: the pages carry a manifest and icons, so a browser can install them as an app (from its menu), and a small service worker that keeps nothing (the pages are private and always read from the bridge). In *Settings › Notifications*, *Alerts on this device* turns on notifications for this browser: when a source stops answering, a device waits to pair or a conversion fails, the page that is open (a tab, or the installed app) shows an alert. A browser that supports Web Push also gets them while no page is open (a source down or back, a newer release, a conversion done): the bridge sends a message encrypted for that browser (RFC 8291) and signed with its own key (VAPID, RFC 8292) through the push service of the browser (Google, Mozilla, Apple or Microsoft), which sees that a message goes by but not what it says; nothing else is reached (a subscription for any other address is refused), and a title or a path never travels. It needs the pages to be served over HTTPS (or from `localhost`), and it is opt-in per browser: turning alerts off there removes its subscription. The key and the subscriptions live in `push.json` in the configuration folder (0600, not in the backup: a copy of them would be a secret to guard); delete the file and every browser has to turn alerts on again.
- **Speed and disk** (in *Settings*): hashing already uses the processor's own SHA-256 instructions when it has them (OpenSSL picks them), and `hash_threads` sets how many files are hashed at once (0: half the cores, one to four; one or two is kinder to a spinning disk or a share). `compress_threads` caps the threads nsz converts with (0: its own choice, every core for a block compression). *Diagnostic* says what the machine offers. There is no graphics-card path: neither SHA-256 nor nsz has one.
- **Homebrew**: add the address of a GitHub repository (or `owner/name`) and the bridge serves its latest release as homebrew, like Sphaira does: it reads the repository through GitHub's API with the ETag of the last answer (an unchanged release costs one light read, and a repository is read every six hours), downloads the `.nro` (or the only `.zip`, or the asset a pattern names) once, keeps it by its SHA-256, and serves it again after a restart without reading GitHub. A project can describe itself with a `lantern.json` among the assets of its release (`id`, `name`, `kind`, `summary`, `description`, `author`, `license`, `tags`, `genres`, `language`); without it the bridge takes the name from the repository, the summary, licence and topics from GitHub, and the version from the tag. The console a program is built for (`consoles`, spec § 6.1) is given when the program itself states it, in its first 4 KiB, and for a zip when all its programs state the same; most Switch 1 programs state nothing. An entry kept by an older bridge gets it at its next release, or with *Read now*. A zip carries its own manifest of files, and one that writes outside `/switch/<id>/`, `/atmosphere/` or `/switch/.overlays/` is refused with a sentence, as the specification asks. Only public repositories and addresses of GitHub are read, and an asset over 256 MiB is refused. Without a token GitHub allows 60 reads an hour; name an environment variable holding one with `github_token_env` for 5 000.
- **Diagnostic**: the state of the bridge as text to paste in a support request (versions, access, sources and their state, integrations on or off, health, the number of warnings), with no password, token, address or path unless you tick *Include addresses, paths and messages*; even then the webhook and notification addresses (they may carry a secret) and any login in an address are left out. `/admin/diagnostic.json` is the same for a machine, to be shared: a shop's host and port but never its path (it may hold a secret), no folder path, no error text, and the time and level of the recent problems without their messages.
- **Accounts**: *Invite someone* makes an account and its invitation in one form; the page of an account has a tab for its consoles, invitations and app backups, one for its messages and one for its access (its rights, its own pages, freeze, delete); with an `aerofoil` source, the AeroFoil user it acts as (only the name of the variable holding the password is kept). See *Accounts and rights* below.
- **Game requests**: the games people ask for from their Lantern app, a line for each with who asked and when, with any source. *Decline* takes a word to explain, *Mark as added* is for a game the bridge does not see, *Write* opens a message, and an answer goes to everybody who asked. A request closes by itself when the game arrives. A line says when the game is not out yet (from Atlas) or is above the age limit of who asks. A person sees and takes back their own on `/account`. The bridge keeps who asked, for what, when, and the answer, in `requests.sqlite3` (for its own user only, not in the backup), and an account that is deleted takes its requests with it. `enabled = false` in `[requests]` turns it all off.
- **Invitations**: a code that pairs a device without approval, for 1, 7 or 30 days and a number of devices. Its page gives the server's address, the code and a QR code to scan with a phone, and says when the console has paired. The QR code is drawn by the bridge itself, and holds the address the pages were opened at.
- **Diagnostic**: a JSON file with versions, sources, counts and recent warnings, and no secret.

The pages wear Boréale's night, in the fifteen languages of Boréale (the browser's language, or the one chosen under your name in the menu: English, French and Canadian French, German, Spanish and Latin American Spanish, Italian, Dutch, Portuguese and Brazilian Portuguese, Russian, Japanese, Korean, Simplified and Traditional Chinese; a text a language lacks falls back to its base, then to English), with the fonts served from the bridge. The theme is automatic (it follows the browser's own light or dark preference, and when that changes), with a light and a dark choice one click away under your name in the menu (a choice of that browser, kept in a cookie). Both keep to WCAG AA contrast.

**Reading a list.** Accounts, consoles, messages, the activity and the library are the same list everywhere: a search box (*/* goes to it) that answers while you type and keeps what you asked in the address, so a list can be bookmarked or sent; columns that sort; pages of 25; and, when nothing matches, a way back to everything. On a phone a row is a few lines that open wherever they are touched. Moments are written in the time of whoever reads (*5 minutes ago*, *yesterday, 21:04*, then the date and the time), sizes, versions and rights in words. Without script the search has its button, and the moments say the server's zone.

**Finding one's way.** The menu at the side has a few entries in four groups: *Content* (library, homebrew, sources), *People* (accounts, consoles, messages), *Monitoring* (activity, statistics) and *Bridge* (settings, health and logs), and shows only what the role may open. Pages about the same thing are tabs of one entry: the pairings and the invitations are with the accounts, the tasks with the sources, the journal with the activity, the operators and the sessions with the settings, the logs with the health. On a phone, a bar at the bottom keeps the four everyday pages under the thumb and *Menu* opens all of them. *Ctrl K* (or *Search*) goes to any page, tabs included, and to any title of the library. The addresses of the pages have not changed. The menu, the tabs and the box under your name work without script and with the keyboard alone (*Escape* closes them).

The pages answer the local network only (private and loopback addresses). Three settings in `config.toml` fit them to a proxy or a stricter network:

- `admin_allow = ["192.168.1.0/24"]` narrows the allowed addresses to those networks (the machine itself always may).
- `trusted_proxies = ["172.18.0.0/16"]` names the reverse proxies whose `X-Forwarded-For` and `X-Forwarded-Proto` are believed (read from the right, so a client cannot write its own address); the checks above, the sign-in limits and the cookie's `Secure` flag then follow the real client and HTTPS. Without it those headers are ignored.
- `admin_hosts = ["bridge.example.org"]` lists the names the pages answer to (the `Host` header); without it they answer to addresses, one-word names and local ones (`bridge.lan`), which a DNS rebinding page cannot be called. Behind a proxy with a real domain, list it.

`trusted_proxies` also gives the consoles the right address: without it, a bridge behind a proxy that ends the TLS hands out an `http://` QR code and refuses the signed calls of the devices it paired.

Mind that Docker's userland proxy (and Docker Desktop) can show every request as coming from the gateway, a private address: `admin_allow` then protects nothing, and the password is the defence. Publish the port with the default bridge network on Linux, or put a proxy in front and name it in `trusted_proxies`. Wrong passwords are counted per address (5 in 5 minutes) and per name (30 in 15 minutes); a session ends after 30 idle minutes (8 hours at most) and keeps at most 8 live streams. The session cookie is `HttpOnly` and `SameSite=Strict`, and `Secure` over HTTPS. `/metrics`, when the settings turn it on, follows the same rule (the local network only, whatever `admin_lan_only` says). The browser loads nothing from elsewhere.

What an administrator types is trusted: a source's address, the webhook and the notification address are called from the bridge, `localhost` and a cloud's metadata address included (redirects are not followed). Keep the pages on a network you trust. The backup holds the settings (names of environment variables, never their values), the index, the journal and the games chosen by hand, nothing secret.

**Atlas.** By default (`atlas = true`) the bridge fetches one public file once a day, [Atlas](https://atlas.boreale.dev)'s `platforms/switch/games.json` (CC0: names, release dates, developers, publishers, genres, series and modes from Wikidata, themes, keywords, perspectives and the rating from IGDB, Steam's rating), from the jsDelivr CDN (`cdn.jsdelivr.net`, Atlas's documented address) and, when that does not answer, from `raw.githubusercontent.com`. It keeps the file in its state directory (`atlas.json`) and reads it lazily: a game's entry is built the first time its sheet is asked for. It fills in what a source leaves empty, field by field (the order for a game's texts is the source of the configuration, then Atlas, then the file name; a publisher missing from a source's sheet is Atlas's even when the summary is the source's), and the title's page says where each field comes from (`lantern-bridge` keeps this in its own state, the sheet Lantern serves does not carry it; the developer-mode check of a title prints it as JSON): the genres, developer, publisher and release date, the players (from the modes), the tags (genres, themes, perspectives, series and keywords, 32 at most) and the game's Wikidata item (`atlas`, when Atlas publishes it for the game). Three small files beside it (`names.json`, `versions.json`, `editions.json`, built from titledb) are fetched the same way, each kept in its own copy (`atlas-names.json`, `atlas-versions.json`, `atlas-editions.json`) and each optional: `names.json` gives a game's name when neither the source nor Atlas's games file does (the order for the name is the source, Atlas, titledb, then the file name), `versions.json` gives the languages and the most players when nothing better says, and the newest version of each game, so the Library shows an **update out** badge, the title's page a **Newest version known** card, *Home* an information line and the developer-mode check a note when a game has a newer version than the library holds, even when the library holds no update at all, and `editions.json` makes a regional edition (another id of the same game) take the entry, name, languages and versions of the game it is an edition of. A newer `schema` than the bridge reads is treated as absent. Nothing about your library is sent: it is a plain `GET`. Set `atlas = false` (or untick it in the settings) and the bridge contacts nothing outside your sources.

**Covers and artworks from Atlas.** Atlas also names the IGDB image of a game's cover (`igdb_cover`) and of an artwork (`igdb_art`). By default (`atlas_images = true`, needs `atlas`) the bridge takes each one **once**, the first time the sheet of a title it serves is made, and serves it itself from `/v1/media/<sha256>` (the content-addressed media of the specification, SPEC.md § 7.1): the cover becomes the sheet's `icon` and the artwork its `banner`, only when no source gives one (a source's image always wins), and the title's page says `atlas` for them. A console or a phone never calls IGDB, so nothing about your network reaches it. The bridge's own requests are plain `GET`s to one address, `images.igdb.com` (no redirect followed), one at a time with a pause between two, and what comes back is judged by its first bytes, never by what the server says, and is refused above 2 MiB. The images are kept in `atlas-images/` of the state directory, named by content, with an `index.json` (`schema` 1; a newer one is read as absent and not written over); the folder holds `atlas_images_mib` MiB at most (512 by default, 16 to 10240), and over it the images used longest ago leave first. An image IGDB does not have is asked for again after a week, one that failed after a day. IGDB's terms for its images are for you to read: the bridge is meant for your own server, for your own library. Set `atlas_images = false` (or untick it in the settings) to keep Atlas's text without its images.

**MQTT.** Give the bridge a broker (*Settings › Integrations*, or a `[mqtt]` table: `host`, `port`, `user`, `password_env`, `prefix`, `tls`) and it publishes under `<prefix>/<uid>` (`lantern-bridge` unless you change it): `state`, a retained JSON document of `schema` 1 every 30 seconds (status and checks, titles, files hashed and waiting, traffic, each source up or not, degraded or not, and how long its last read took, whether the index is sound or was rebuilt, and, with scheduled backups on, when the last one was written and whether the last attempt worked; no path and no name of a device), `problems` (how many checks are not good), `event` (one JSON line per journal entry as it happens, not retained: no path, no title), and `availability` (`online`, and `offline` as its last will). An order on `order/rescan` reads every source again now. Home Assistant's [Boréale integration](https://github.com/boreale-labs/boreale-ha) reads these topics.

**Webhook.** Set an address in *Settings › Notifications* (or `webhook` in `config.toml`) and the bridge sends it one POST of JSON when scans found changes, at most every ten seconds: `schema` 1, `event` `scan`, the bridge (id, name, version) and, per source, how many files were `added`, `changed` or `removed`. No path and no title. A call that fails is logged and not repeated. A secret the receiver wants goes in the address's path (no credentials in the address).

**Notifications.** Set an address in *Settings › Notifications*, where *Send a test* checks that it reaches you (or `notify` in `config.toml`) and the bridge sends it a short text when a source stops answering (priority high), when it is back, when a newer release is out, and when a person wrote to you (who and from which device, never the text): a POST of plain text with ntfy-style `Title`, `Priority` and `Tags` headers, which ntfy reads as is (`https://ntfy.sh/your-topic`). No path and no title of your library is in it; a call that fails is logged and not repeated.

**Compressing and decompressing.** In a folder open to changes (`writable = true`), a file of a title can be converted from its page (*Convert…*): NSP to NSZ and XCI to XCZ, or back. The bridge does not compress anything itself: it runs the [`nsz`](https://github.com/nicoboss/nsz) tool, one task at a time, which needs your own console keys. It comes with the bridge (a dependency, and so in the image); you only put your `prod.keys` in the configuration folder (the one with `config.toml`); the bridge never reads them, and the page says what is missing. Choose the level (3 to 22, 18 by default) and the mode (solid, the smallest; or block, readable without decompressing). The result is written next to the original, never over a file of the same name, and the original is kept unless you tick *Delete the original afterwards*: it then goes only once the tool finished and verified the contents. The form shows the size the result should have for the level and mode chosen (from the conversions already done here when there are some, else typical figures, which vary a lot with the game). The *Tasks* page (a tab of *Sources*) and the Activity page show the queue with a real progress bar (the tool's own, read from its machine-readable output), the percent, the time left, the speed and the step, then what was saved; a Cancel button stops one; a task that fails or is cancelled leaves the folder as it was, and a settings reload does not stop it.

**NUP files.** A `.nup` (NX Package, the container of decrypted Switch and Switch 2 dumps) in a folder is served like a package, as an app of format `nup` with the token `requires: ["sd-launcher"]`: no console installs it, a launcher the user put on the SD card runs it, and a client places it in `/Games/` (Lantern spec, Annex A.1). Its identity comes from the file, never from its name: the title id, the version code, the name and the display version are read from its header, and `includes` lists the updates and add-ons it holds (so a client does not offer the platform's update over it); a NUP of an update alone is an app of type `update`. Only a complete, valid file is hashed and offered: one still being copied, broken or in the wrong version waits, and *Library › NUP files* says why. The pages list every NUP with its console (Switch 1 or Switch 2, from the title id), title, version and contents. A NUP split into parts for a FAT32 card (`Name.nup.001`, `.002`… in the same folder, numbers without a gap) is one file of the library: the bridge reads its header across the parts, hashes them end to end, and serves them as a single file of the whole size, so the client sees the same NUP whether it is split or not (the same NUP split and unsplit is one app). It is offered only when all its parts are there: the header gives the full size, so a missing or unfinished part waits. There is no setting for it: the bridge serves what it finds.

A `.nup` of a RomM or of a Tinfoil shop is the same app, checked the same way: its header is read with range requests, then the file is hashed and relayed like any other of that shop. It is listed on the same page; until its header is read, and when it is refused, *Library › Ignored files* says so with the reason. A NUP split into parts is only read in a folder. Ownfoil and AeroFoil do not list NUP files.

**Backup.** *Settings › Backup* downloads a zip, and `lantern-bridge backup -o file.zip` writes one (the bridge may run): the settings (`config.toml`, no secret in it: passwords are read from the environment) with the logo the pages keep, the index with the hashes already computed, the activity history, the daily counts of *Statistics*, the games chosen by hand and the message templates. Pairings are not in it, so a device pairs again, and neither are the messages, the app backups nor the telemetry. To restore, stop the bridge and run `lantern-bridge restore file.zip` (in a container, with the file in the `./config` volume: `docker run --rm -v ./config:/config lantern-bridge restore file.zip`); it refuses an archive of a newer schema, and keeps what it replaces beside it as `.before-restore`.

**Scheduled backup.** Off by default, because it writes to the disk: turn it on in *Settings › Backup*, or in `config.toml`:

```toml
[backup]
enabled = true
every = "daily"      # or "weekly" (Mondays)
hour = 3             # local time of the machine, 0 to 23
keep = 7             # archives kept, 1 to 365
directory = "backups" # optional; relative to the settings' folder, which is the default
```

At the hour, the bridge writes the same archive as above to `lantern-bridge-backup-YYYYMMDD-HHMMSS.zip` (first as a hidden `.partial` file), then **reads it back as a restoration would**: the manifest and its `schema`, the settings, the integrity of the zip and of each database (`PRAGMA integrity_check`). Only a good archive is kept, and only then are the oldest ones beyond `keep` deleted; the schedule only ever deletes files named like its own, so nothing else in the folder is touched. A bridge that was off at the hour makes the missed backup when it starts. A failure leaves the old archives alone, is tried again an hour later, and shows as a `backup_failed` line of the journal (also sent to the notification address), a `backup` warning in the health (`/healthz` goes to `warn`) and an item of *Home*'s list of what needs a look; a bridge whose last archive is two days old (two weeks for a weekly one) warns too. Each good one is a `backup_done` line. The archives are on this machine like the files they copy: send them elsewhere (a synchronized folder, a NAS) if the disk is what you fear. They hold no secret (see above).

### 🗄️ A RomM as a source

**Mount its library first, if you can.** RomM keeps the games as plain files: give the bridge its library read-only and add `roms/switch` (and `roms/switch-2`) as `folder` sources. The bridge then hashes the files on the disk, reads packages cut in parts, moves nothing over the network and works with RomM off. No token is needed.

Otherwise, when RomM is on another machine:

```toml
[[sources]]
id = "romm"
kind = "romm"
url = "http://nas.lan:8080/"
token_env = "ROMM_TOKEN"   # the variable that holds the token, never the token
```

In RomM (5.3 or later), make a user for the bridge **without the administrator role**, and a client API token for it with two rights and no more: `roms.read` and `platforms.read`. The token is sent only to a server that answers as a RomM, and is written in no file and no log.

The bridge lists the games of the platforms `switch` and `switch-2`, page by page, and names each file by its path in RomM's library. A file RomM marks as missing from its disk is not served. A file that changes (its date or its size) is hashed again. A RomM older than 5.3 is refused, because its planned scan does not notice that a file was replaced under the same name: the source is shown as unreachable with the version found and the one needed, the other sources go on, and it is read again by itself once RomM is updated. Like any shop, each file is read **once** at `remote_rate` to compute its SHA-256, so the first pass moves the whole Switch library through the bridge, and RomM writes each of these reads, and each later download, as a download in its own log. The bytes are relayed afterwards, ranges included.

Left out, and listed with the reason under *Library › Ignored files*: a package cut in parts (only a folder reads it), an archive (`.zip`, `.7z`…), a homebrew `.nro`, a `.nup` that is split, unfinished or not valid, and a package that neither its name nor its header identifies (see above). RomM's saves, favourites and collections are not read.

**Sheets and covers.** What was chosen in RomM for a game (name, text, genres, developer, publisher, date, players, small cover, up to four screenshots, age ratings) becomes the sheet of the title its files name. The order is the one of every sheet: the sources that have one, in the order of the configuration and field by field, then Atlas, then the file name. A name RomM only read from the file is not taken. An age rating counts only with its organisation (`PEGI`, `ESRB`…): one typed in RomM as `PEGI:7`, or one of IGDB's or ScreenScraper's; rating caps then apply to it. Uploaded screenshots that RomM keeps in the game's own folder are not read.

The images are read from RomM's own address only, never from the addresses it notes elsewhere, judged by their first bytes, refused above 8 MiB, and served by the bridge from `/v1/media`; the token never goes to a client. Like those of an Ownfoil, they are kept in `shop-images/` of the state directory, 512 MiB at most, and removed once no sheet names them.

**Only the sheets.** When RomM's folder is already a `folder` source, add RomM with `files = false` (*Take only the sheets and the covers* on the page, which can be changed later): the files are read on the disk, once, and RomM is only asked for the sheets.

If you cannot make a token, RomM's own Tinfoil feed can be added as a `tinfoil` source instead (`url = "http://nas.lan:8080/api/feeds/tinfoil"`, with the user and the password of that account); it gives no date, so a file replaced at the same size is not seen, and one platform per address.

**Announcement.** On by default; *Settings › General* (`announce = false`) turns it off. The bridge answers Lantern's "who is there" datagram on UDP 47115 and advertises itself over multicast DNS as `_lantern._tcp` (spec § 4.1), so Lantern clients list it without an address typed. It says only its name and its uid, and only to addresses of local networks; a client still trusts it only through TLS and pairing. The port it announces is the HTTPS port clients must use, that is your reverse proxy's: `announce_port = 443` by default, set it if the proxy answers elsewhere. In a container, Docker's default network keeps the multicast inside: use the host network (`network_mode: host`, or `--network host`) for the announcement to reach the LAN, or leave it off and type the address.

**Updates.** On by default; *Settings › General* (`update_check = false`) turns it off. The bridge reads GitHub's latest release once a day and says on *Home* when it is newer (and `update` in the MQTT state). It sends only the request, so GitHub sees the machine's address as for any download, and it downloads and installs nothing.

**Disk space.** *Sources* shows the room left on the volume of each folder, *Home* the room left for the bridge itself, and the health warns when the volume of the state (the index) has less than `low_disk_mb` free (500 MiB by default, *Settings › Speed and disk*; it fails below 20 MiB). A folder full of games is not a fault, so a folder's room is shown and not judged.

**Integrity of the index.** The index (`index.sqlite3`, the SHA-256 of every file served) is checked when the bridge starts and then once a day: SQLite's own `quick_check`, and the rules a row must follow (a size is not negative, a hash is 64 lowercase hexadecimal digits). A file that fails at start is never served: it is set aside beside the state as `index.sqlite3.corrupt-<date>` (kept for you to look at, delete it when you are done), an empty index is created and the next pass reads the sources again and hashes the files again (the journal says *Index rebuilt*, and the health warns until the next start). A damage found while the bridge runs fails the health (`index`, the journal says *Index damaged*, and ntfy and Web Push tell you when they are on); restart the bridge to rebuild. A newer schema is not a damage: that file is left as it is.

**Changing the settings safely.** Each save keeps the file it replaces beside it (`config.toml.previous`, one level, same permissions); *Undo*, beside the word that says it was saved or under *Last change* on the first page of *Settings*, brings it back, and pressing it again brings the change back. What a change erased does not come back. *Try it first*, under *Add a source*, reads a folder or asks a shop for its listing without saving anything, and a refused form keeps what was typed. *Setup guide* (`/admin/start`) walks an empty bridge through its first source, its first read and its first pairing.

**Journal.** *Journal* lists what happened to the bridge, newest first: it started, a scan found changes (`+added ~changed -removed` for a source), a source stopped answering and came back (the turn, not every pass), a newer release came out, settings were saved or taken back, a device was paired, refused or revoked, a backup was restored (`lantern-bridge restore` writes that line itself), a scheduled backup was made or failed. Each line made from the pages carries the operator who did it (shown after the line, with its own column in the downloads and an `actor` key in the MQTT event); the bridge's own lines, a scan or a source going down, have none. A device paired, refused, changed or revoked names its account and its device. It can be downloaded as CSV or JSON (cells that a spreadsheet would run as a formula are quoted). It is kept in `activity.sqlite3` for 90 days (1000 lines at most), holds no path and no title, and is for managers and above. It is in the backup with the rest of that file. Every save of the settings (and every undo) leaves a line that says who made it (the account and its role), from which address, and what changed: a switch or a number as `public: false -> true`, a text (a name, an address, a path) only by its name, and a source that comes or goes by its id, so that no value that may be private reaches the journal.
**Slow or unstable shops.** Each shop is read in a thread of its own: a shop that is slow, or never answers, does not hold back the folders, the other shops or the pages, nor the hashing of another shop's files (a pass waits five seconds for the shops it starts and takes what they found at the next one). A read that fails makes the source *degraded*; three failures in a row make it *down* (`source_down`, the alerts). A failed shop is read again after 30 seconds, then 1, 2, 4 minutes… up to 30, each wait stretched or shrunk by a fifth at random, and a shop that answers but takes more than 15 seconds is degraded too. The Sources page, `/healthz` (a warning), `/metrics` (`source_degraded`, `source_read_seconds`) and MQTT (`degraded`, `latency` of each source) show it; the journal gets `source_degraded` and `source_recovered`, and no alert is sent for a degraded source.

**Journal.** *Journal* lists what happened to the bridge, newest first: it started, a scan found changes (`+added ~changed -removed` for a source), a source stopped answering and came back, or turned slow or unstable (`source_degraded`) and recovered (`source_recovered`) (the turn, not every pass), a newer release came out, settings were saved or taken back, a device was paired, refused or revoked, a backup was restored (`lantern-bridge restore` writes that line itself). Each line made from the pages carries the operator who did it (shown after the line, with its own column in the downloads and an `actor` key in the MQTT event); the bridge's own lines, a scan or a source going down, have none. A device paired, refused, changed or revoked names its account and its device. It can be downloaded as CSV or JSON (cells that a spreadsheet would run as a formula are quoted). It is kept in `activity.sqlite3` for 90 days (1000 lines at most), holds no path and no title, and is for managers and above. It is in the backup with the rest of that file. Every save of the settings (and every undo) leaves a line that says who made it (the account and its role), from which address, and what changed: a switch or a number as `public: false -> true`, a text (a name, an address, a path) only by its name, and a source that comes or goes by its id, so that no value that may be private reaches the journal.

**Operators and roles.** The first account, made with the setup code, is the owner. *Operators* (the owner's page) adds the others, each with one of four roles, every role able to do what the ones before it can:

| Role | Opens |
|---|---|
| Read-only | *Home*, the library (with its checks and exports) and the activity |
| Manager | also the journal, the pairings, the devices, the accounts and the invitations: who may use the bridge and with which consoles |
| Administrator | also the sources, the settings, the tasks, the logs, the diagnostic and the developer page, the messages, and the AeroFoil login of an account (it names a secret) |
| Owner | also the operators, the backup, and the export and import of the settings |

A role is checked on the server for every request, not only hidden in the menu, and a page that nothing names needs an administrator. Changing a role, setting a password or removing an operator acts on the sessions already open, at once. Everybody changes their own password from *My account* (a link in the footer), which ends their other sessions; too many wrong guesses of the current password are slowed down like a wrong sign-in. An owner who lost the password runs `lantern-bridge operator reset <name>` on the machine that runs the bridge (it asks for the new password twice, without showing it, or reads one line on the standard input; `lantern-bridge operator list` lists the operators). The last owner cannot be demoted or removed.

**Signing in through a proxy or a provider.** Besides the operators' own passwords, the pages can let in the people of an authentication proxy (Authelia, Authentik, oauth2-proxy…) or of an OpenID Connect provider. Both are set in `config.toml` (the pages do not edit them), and both turn a person's **groups** into a role; someone none of whose groups is listed does not get in (the journal says *Sign-in refused*, with their name):

```toml
[sign_in]
local = true                      # false: no password form (the proxy or the provider must be on)
logout_url = "https://sso.example.org/logout"   # where "Sign out" goes for those signed in from outside

[sign_in.roles]                   # group -> owner | admin | manager | observer; the highest one counts
"lantern-owners" = "owner"
"lantern-family" = "manager"

[sign_in.proxy]                   # the proxy puts the user and the groups in headers
enabled = true
user_header = "Remote-User"       # the defaults
groups_header = "Remote-Groups"   # "a,b,c"

[sign_in.oidc]                    # or, without a proxy, the provider itself (authorization code with PKCE)
enabled = true
issuer = "https://sso.example.org"
client_id = "lantern-bridge"
secret_env = "LANTERN_OIDC_SECRET"   # the variable holding the client secret (none: a public client)
public_url = "https://lantern.example.org"   # this bridge as the browser sees it; the provider's redirect address is <public_url>/admin/login/oidc/callback
groups_claim = "groups"           # and name_claim = "preferred_username", scopes = "openid profile email groups"
```

The proxy's headers are believed **only** from an address of `trusted_proxies` (and the mode refuses to start without one): keep the bridge reachable only through the proxy, and have the proxy remove any `Remote-User` a client sends. They are read again at every request, so a person whose groups change, or who leaves, loses the role at once. With a provider, the role is the one of the sign-in, until the session ends (the owner can end sessions from *Sessions*); groups the identity token does not carry are read from the provider's user information. The identity token comes straight from the provider's token endpoint over TLS and is not checked for a signature (OpenID Connect Core 3.1.3.7); its issuer, audience, expiry and nonce are. A person signed in from outside is not an operator of the bridge: they have no password here, and a name they share with an operator gives them nothing of that operator's. Whatever is set, `lantern-bridge operator reset` stays the way back for an owner who locked themselves out.

**Accounts and consoles from a terminal.** For an installation without a browser, or a script, the same store as the pages (the bridge may run): `lantern-bridge account list|create|freeze|unfreeze|delete` (`create <name> --preset full|child|guest --age 12 --hide-unrated`; `delete <name> --yes` takes the account's consoles, invitations and what is kept for it, and its AeroFoil login, with it) and `lantern-bridge device list|suspend|resume|revoke` (`device list --account <name>`; `suspend|resume|revoke <id>` with the id the list shows). `list` prints a table, or JSON of `schema` 1 with `--json`; neither shows a token or its hash. Each change is a line of the journal whose actor is `(command line)`. Add `--config <file>` when the bridge's files are not in the current folder (in a container: `docker exec <container> lantern-bridge account list`).

**Approving a device.** A device that pairs shows a code, a QR code and the short fingerprint of the server's key. The QR code opens `/pair`, which shows the code and the server's key to compare with the device, then leads to the administration: the operator signs in (a manager at least), sees the device, what it asks for, the code and the server's key, and approves or refuses. Opening the page approves nothing; a code works once, for ten minutes, and ten wrong codes from an address close the page to it for a while. From where the administration does not answer (`admin_lan_only`, `admin_hosts`), `/pair` shows the server's key and says what to do, never whether the code is a good one.

The bridge does not end the TLS, so name the certificate your proxy serves in `config.toml` for the pages to show its key; the file is read again each time, so a renewal is followed:

```toml
tls_certificate = "/certs/fullchain.pem"   # the PEM file, or instead the SHA-256 of the key (hex):
# tls_spki = "3f9a1c07…"   # openssl x509 -in cert.pem -pubkey -noout | openssl pkey -pubin -outform der | sha256sum
```

**The accounts' own pages.** On the *Access* tab of an account's page, *Make a link* gives a link that works once, within seven days. The person opens it, chooses a password or signs in through your OpenID Connect provider, and from then on signs in at `/account`. There they see their devices (rename one, sign one out), their rights and their activity, change their password, and sign their other browsers out. They approve a device for themselves: its QR code leads to *Sign in with my account*, the page shows the device's code and the server's key to compare, and only the rights the account holds can be given (never `admin`, which an operator approves). *I run this server* on the same page keeps the operator's way. *Close their pages* closes the pages to that account; its devices stay paired.

- An account never opens `/admin/`: its sessions (24 hours, 2 hours idle), cookies, form tokens and sign-in limits are its own.
- The pages answer wherever the library does, over HTTPS; `http://` only from the machine itself. Serve a certificate browsers accept: [the operating guide](docs/operations.md#the-accounts-own-pages) says how. After a browser's warning, nobody should type a password: use an invitation code, or approve the device yourself.
- With OpenID Connect, register `<public_url>/account/login/oidc/callback` as well at the provider. The person is linked by the provider's own identifier when they use the link, so a name given again to somebody else does not open the account.
- A Lantern app shows the same on the console: the account, its devices and its activity, which it can erase (Lantern spec § 5.8). It needs the right `account`, in the presets *Full* and *Child*, not in *Guest*; a device paired before its app asked for it pairs again. A device that signs itself out loses its access on the server at once, whatever its rights.
- The activity holds the devices paired and signed out, the downloads (with their titles), the save backups and the requests, for 30 days. For each download it also keeps the versions and when each was last downloaded, which goes with it. It holds no address. The person can erase it, everybody who shares the account sees the same list, and deleting the account erases it. The administration pages do not show it. When a person agreed to it in an app, they count what that console downloaded and can choose it by that (see *Statistics*). It is a file on your machine (`diary.sqlite3`), and the page tells people so.
- *Download a copy*, on the account's page, gives its person everything the bridge keeps about the account: a ZIP with `account.json` (a versioned document: devices, activity with the versions, messages, requests, the journal's lines about it), the save backups, the app backups, still encrypted, and the last telemetry of its consoles. No password, token or code is in it, nor anybody else's data or an operator's name. It holds the last network address of each device; everybody who shares the account can download it. [What each part holds](docs/account-export.md).

```toml
[account_pages]
enabled = true       # false: /account does not answer
activity_days = 30   # 0 to 90; 0 keeps nothing
```

The access of each account (a hashed password or the provider's identifier) is in `people.json`. Neither file is in the backup: after a restore, give new links.

**Messages.** An account and whoever runs the server write to each other (Lantern spec § 5.9): the person from their Lantern app or `/account/messages`, the administrators from *Messages*. There an administrator reads each conversation, answers, says that there is *Nothing to answer*, or announces something to every account, for a day, a week, a month or as long as it is kept. An account sees its own conversation only; a manager and a read-only operator see none, but *Home*'s count of those that wait.

- **What an administrator sends can be more than a text.** A title, bold words, headings and lists, an image, a priority (*Quiet*: in no count and no alert), how the apps show it (in the list, as a notification, as a banner or on the full screen, these two until a date), and up to three buttons: a game, an update or a homebrew this server offers, a screen of the app, an `https` link, or a question with two to four answers. *Messages* counts the answers and says who gave each; a person can change theirs, from the app or their page, where the buttons for the apps alone are not shown. The text is always sent too, for an app that shows nothing else, and the server names to each app only what it has on. `rich = false` turns all of it off: the form is then a text and its priority. *Send it to me first* gives the message to the account you choose, before the others get it.
- **The editor shows what will be read.** *New message* writes the text as it will look: a toolbar and the usual shortcuts, the text of a page or a document pasted with its bold words, headings and lists, and undo for all of it. Beside it, a console's screen of 1280 × 720 shows the message in each way it can appear, in Pulka or PlayGuard, dark or light, with what is still missing and who cannot read it; what is wrong is said beside its field. The screen follows [measures written down](docs/message-preview.md): the apps do not draw these messages yet. Without scripts, the text takes its marks: `# `, `**…**`, `- `.
- **Drafts, a time, and ten seconds to cancel.** What an operator writes is kept on the bridge as they type, for them alone. *When it leaves* takes a day and a time in the zone of the browser, which the page names; a time the clocks jump over in spring is refused, and one they show twice in autumn is the first. Who receives the message, or which consoles match, is worked out when it leaves. What leaves at once from the editor waits ten seconds first, with *Cancel the sending* on every page. *Messages › To send* lists the drafts, what waits (any administrator can stop it: it becomes their draft) and what did not leave. A bridge that was off at the time sends when it is back, up to an hour late; after that, or when the person has no account any more, it asks, with a warning in *Home*, a `message_missed` line of the journal and a notification. A restart never sends a message twice: the draft and the message have the same identifier.
- **Templates** start a message with a text, buttons and a way to be shown: four come with the bridge, in the language of the page, and *Keep it as a template* adds yours (`message-templates.json`, in the backup).
- **Who saw it, for those who agree.** *Messages sent* lists the announcements and what went to consoles you chose, how many people saw each and what they answered; one opens on who saw it and when, and *Statistics › Messages* sums up the last twelve weeks. A person agrees in their Lantern app or with *Say which messages I saw* on their page, off until then. Their app then says that the account had the whole message on its screen, and the minute: not the console, nor how long. Somebody who did not agree, or agreed after a message was sent, counts as *not known*, never as *not seen*. To stop erases what was said. `views = false`, or turning the messages off, erases every view and every agreement: people have to agree again.
- **An image is redrawn by the browser** before it is sent (at most 1280 × 720 and 512 KiB, so what a photo says of its place is gone); without scripts, choose a PNG or a JPEG that already fits. The bridge keeps it as long as a message shows it, and only those who have that message can read it.
- **The right to write is given, never gained.** New accounts of the presets *Full* and *Child* have it. *Messages* lists the accounts without it, and gives it to those you tick (a line of the journal for each). It works at once on their page; a device already paired keeps the rights it was paired with, and has to pair again. An invitation made before keeps its rights too.
- A message a person writes is a `message` line of the journal (the account and the device), sent to the notifications, to *Alerts on this device* and to MQTT's `event`; the text never is. Several in a row are told once in ten minutes, until somebody answers. An answer to a question is a `message_answered` line, told the same way, without what was answered. What an administrator sends is a `message_sent` line.
- They are in `messages.sqlite3`, their images too, and what was settled without an answer, with when each person agreed to say what they saw, in `messages-handled.json`; how a message to chosen consoles was addressed, without a name, is in `sendings.sqlite3`; the drafts and what waits for its time are in `outbox.sqlite3`. All four are for the bridge's user only. A message is erased after `days`, and with its account; so is a draft nobody touched for as long. None of these files is in the backup. The text is not encrypted: nobody should write a password there, and the page says so.

```toml
[messages]
enabled = true     # false: no page and no route; what was written is still erased in time
days = 90          # 1 to 365
kept = 500         # in each conversation, and as many announcements (1 to 5000)
per_minute = 10    # what one account may write, all its devices together (1 to 60)
per_day = 100      # (1 to 1000)
rich = true        # false: what an administrator sends is a text and its priority, nothing more
views = true       # false: nobody is asked whether they saw a message, and what was said is erased
```

**App backups.** A Lantern app may keep backups of its own data on the server (Lantern spec § 9.5): its settings, what it recorded. The app encrypts them on the console, and the bridge never has the key: it knows which app, which console, when and how large, and nothing more. The person turns it on in their app, and sees and erases what is kept at `/account/app-backups`. *App backups*, in the administration, shows how many each account keeps, their size and the date of the last one.

- **The right to keep them is given, never gained**, as for the messages: new accounts of the presets *Full* and *Child* have it, *App backups* gives it to the others you tick, and a device already paired has to pair again. After the update that brings them, *Home* says so until somebody presses *Got it* (`news.json`).
- The bridge says it takes app backups only while they are on. Turned off, it takes no new one, and those kept can still be taken back and erased by their owners.
- They are in `app-backups/`, for the bridge's user only. They are erased with their account, or all at once from its page in the administration (the account stays; a line of the journal says so), are in its *Download a copy*, and are not in the bridge's backup (a restore would bring back what somebody erased). What a vanished account left is listed in *App backups* until an operator erases it.

```toml
[app_backups]
enabled = true
size_mib = 8         # the largest backup (1 to 64)
kept = 10            # of each app on each console: the oldest goes (1 to 100)
device_mib = 128     # what one console keeps, all its apps together
account_mib = 256    # what one account keeps, all its consoles together
account_kept = 200   # and how many (1 to 5000)
```

**Telemetry.** A console can say things of itself to the server (Lantern spec § 5.10): its system, the games and the homebrew installed, the time played by week. An app asks its user on the console first, part by part, and sends nothing before they agree. *Telemetry*, in the administration, shows what each console said last, and so does the page of its device: the managers and the administrators see it, a read-only operator does not.

- The person sees at `/account/telemetry` what was sent, word for word, and stops there one part, one app or everything. What is stopped is erased at once, and the app has to ask again. The right is `account`, in the presets *Full* and *Child*.
- The bridge asks for several things: to *see* it, to *count* the console with the others, to *choose* by it whom to write to, and to count its games in the *rankings* (all below). A person may agree to one without the others. What an app did not say reads as not known, and what the person kept to themselves as not shared.
- *History* is a choice of its own: for who makes it, the bridge also keeps what changed on the console, by the day it learned of it, and the time played by week beyond the 12 weeks an app sends. It is on the console's page and at `/account/telemetry`, where stopping it erases it. A longer `history_days` waits for the person to agree again; without an end, a silent console is not erased either.
- Turned off, no console is asked and nothing is taken; the histories are erased. What is kept stays hidden from the operators; its owners can erase it, or an administrator erases it all from *Telemetry*.
- It is in `telemetry.sqlite3`, for the bridge's user only. It is erased `days` days after a console's last sending, with the device, and with the account. It is in the person's *Download a copy*, never in the logs nor in the bridge's backup.

```toml
[telemetry]
enabled = true                                    # false: the apps are told nothing of it
sections = ["system", "apps", "homebrew", "play"] # what the bridge asks for; one taken out is erased
days = 180                                        # without news of a console (30 to 366)
messages = true                                   # false: nobody is chosen by it for a message, and no app asks for that
history = true                                    # false: no history is offered, and those kept are erased
history_days = 365                                # how long one is kept (90 to 730), 0 for no end
rankings = true                                   # false: no list of the popular games, and those kept are erased
rankings_accounts = 10                            # how many accounts a game needs to be in one (1 to 1000)
rankings_kinds = ["most-played", "rising", "most-installed", "most-downloaded"]
rankings_without = []                             # title ids no list shows
```

**Statistics.** *Statistics*, in the administration, counts the consoles whose user agreed to be counted, once each however many apps speak for them.

- *Fleet* gives the systems, the modified systems, the models and the apps, now and over 7, 30 or 90 days or between two dates, compared with the period before if you ask. A comparison is only offered when that period was counted whole.
- *Play time* adds up the minutes of the consoles that share them, by week, by game and by console: the last week or the last 4 that are over, the 12 a console sends, or the weeks between two. For the consoles that have a history, the last 26 and 52 weeks are there too, and the last 12 that are over can be compared with the 12 before. A console says neither who played, nor the day, nor the hour. A week it does not cover is left out, never read as zero, and a comparison is between the consoles that cover both periods whole. Nothing of it is kept beyond the telemetry and its histories.
- *Consoles* lists them one by one, sorted by any column; what a console did not say stays last. It shows those whose user also agreed to be *seen*, and says how many others there are.
- *Games and homebrew* gives how many consoles have each game and each homebrew, and how many are outdated. The newest version of a game is the library's or, when it has none, the one [Atlas](https://atlas.boreale.dev) knows; without either, nothing is said. A homebrew is compared by its `build`, with the one this server offers under the same identifier. The two lists are what the consoles said last; the charts give how many consoles had something outdated each day, never what.
- *Since a version*, on each of these pages, starts the period when a version came to this server: one of the last 50 games, updates or homebrew. What was there before the bridge noted arrivals has the date of its file, and a homebrew the day it was published; the page says which.
- *Downloaded* is one more agreement (the `downloads` use of the telemetry): what the console downloaded here is read, from the account's activity, and nothing more is kept. *Games and homebrew* then says how many consoles took each title over the period, and a filter chooses those that downloaded it, or did not, in the last days, since the newest version came or between two times. A console without that agreement is never chosen either way. What the bridge cannot know (before it kept the list, or once a person erased it) is said to be unknown, never none. It needs `activity_days` above 0.
- *Filters* narrow these pages down: a model, a version of the system, of an app or of what runs in the background, a game or a homebrew installed, missing or outdated, how long ago a console was heard. Each figure of today is a link to the consoles behind it. A filter judges what each console said last. One that did not say is never chosen, and the page says how many those are.
- The counts of past days name nobody, so they cannot be filtered: with a filter, the figures are those of today. The chart of *Fleet* is then drawn from the consoles that have a history, each from the day it began (and not known while it was silent for more than 30 days); the page says how many of the chosen ones that is, and a sentence takes its place when there is none. *Games and homebrew* shows today alone.
- The address of a page holds its period, its filters and its order. The filters are a line of JSON with its own `schema`; an address that cannot be read opens the usual page and says so. It holds the identifiers of games and apps, never the name of an account or of a console.
- *Messages*, for the administrators alone, gives the share of the people who saw the announcements, by the way they are shown and by priority. It comes from the messages still kept, not from the telemetry.
- Once an hour the bridge counts the day under way again, by UTC day: how many consoles had each value, without an account, a device or a console's identifier. For the games and the homebrew, it keeps only how many consoles had something outdated. These counts stay 400 days in `statistics.sqlite3`, even after a person stops or erases their telemetry, and their page says so. In a small group, one can still guess whose console it is. A day that was not counted is a gap, never a zero.
- *Write to these consoles*, on each page, takes its filters to a message (administrators only).
- The managers and the administrators see the consoles, a read-only operator does not. There is no setting of its own: turning telemetry off stops the counting, and what was counted stays readable.

**Rankings.** The apps can show every account which games are popular on this server: the most played over the last 4 weeks, those on the rise, the most installed and the most downloaded over the same weeks. It is one more agreement (the `rankings` use of the telemetry), and only the people who gave it are counted, once each.

- A list gives an order: no app is told a name, a number of accounts or a time. A game needs 10 accounts to be in one, and a list needs at least 3 games. An account never gets a game its age limit hides.
- *Settings › Rankings* changes the number: 1 (a household), 3 (friends), 5 (a group), 10 (a public server) or any other up to 1000. The lower it is, the easier it gets to guess who plays what, and with 1 or 2 anyone can; the page says so beside each choice.
- The apps tell the number to each person before they agree. Lowering it asks everybody again, and who has not answered is not counted. Raising it asks nobody, and the lists are counted again at once.
- The most downloaded games come from the accounts' activity, for the people who also agreed to the `downloads` use alone: the game, an update or a DLC counts, and nothing more is kept. The list needs 4 whole weeks, so `activity_days` has to be 29 or more. It is counted on a Monday; after an installation or a change it may come later than the others, and the page says when.
- They are counted once a week, so that nobody can follow a person from one day to the next. Who stops, in the app or at `/account/telemetry`, leaves them at the next count.
- *Statistics › Rankings* shows the managers and the administrators the lists as the apps get them, and an administrator removes a game from them there or puts it back.
- It is on by default like the rest of the telemetry, and nothing is counted before people agree. `rankings = false` in `[telemetry]` erases the lists at once.

**Writing to the consoles you choose.** *Messages › Write to consoles you choose* takes the same filters, then writes to the accounts of the consoles they find (Lantern spec § 5.9): those on an old system, those without a game.

- Only the consoles whose user agreed to be chosen this way are looked at, which an app asks on the console. Without a filter nobody is chosen. By default, a console not heard of for 30 days is left out. The page says how many it leaves out, and why.
- A console is named only if its user also agreed to be *seen*; the others are a number, there and in *Messages sent*.
- Each account receives the message once, whatever the number of its consoles. The message says that it was chosen by what a console shares, and leads to `/account/telemetry`, where the person stops it; an announcement to everyone still reaches them.
- A message sent before chooses too: who has not seen it, who has not answered, who gave an answer. *Messages sent* has a button for each, with how many accounts it reaches, and the message is still yours to write: a reminder is never sent by itself. *Not seen* is said only of a person who shares their views; anybody else is not known, and not chosen. With another filter, the consoles that may not be named are not looked at, since the two together would say who they are.
- If the consoles are not the same any more when you press *Send*, nothing leaves and the page shows the list again. A message planned for later chooses with the filters again when it leaves. The journal says to how many accounts it went, not how they were chosen.
- *Also those that come later* goes on for 7, 30, 60 or 90 days instead of writing once: the bridge looks at the filters again each time a console sends news, and writes to the accounts that come to match. Before you send, the page says how many accounts receive it at once and how many others could later. An account receives it once at most, even if its console stops matching and matches again. It ends on its day, or when you press *Stop* in *Messages sent*, which also says how many accounts it reached; the journal has a `sending_ended` line. At most 20 go on together. A filter about a message chooses once only.
- *Since then*, in *Messages sent*, says how many of the consoles chosen no longer match the filters, how many still do, and how many are not known (silent since the message, or no longer shared). It does not depend on the views. It says what changed after the message, not that the message did it. With filters that change with time alone, like how long ago a console was heard, it says nothing. For this the filters are kept with the message, without a name, until it is erased, and the person is told so on `/account/telemetry`.
- `messages = false` in `[telemetry]` turns it off, and so does turning the messages or the telemetry off; what was going on then ends for good.

**Message of the day.** *Settings › General* (`motd`) sets a short text the Lantern apps show in their catalog. Anyone who reaches the server can read it, without pairing.

**Presentation and logo.** *Settings › Presentation* says who provides the server, in what the Lantern apps read before anyone pairs (`about`, Lantern spec § 4.2). The form comes filled in: one of the logos the bridge comes with, the server's name, a short description and, when you read the page over HTTPS, the address of the `/account` page. Only the website is left to you. None of it is published until you press *Publish this presentation*, and what you leave empty never is.

```toml
[about]
provider = "Camille"                                  # a person or a group; a nickname is enough
text = "The family's shelf."
website = "https://shelf.example.org"
account_url = "https://shelf.example.org/account"     # the bridge's own /account page, or another one
icon = "logo.png"                                     # a relative path is read from the settings' folder
```

- Twelve logos come with the bridge (`src/lantern_bridge/logos/`); the page keeps a copy of the one you pick, like an image of yours.
- The logo is a still PNG or JPEG, square, 64 to 512 pixels a side, 256 KiB at most: the same rules as the apps', which refuse any other. The page accepts a larger image (WebP too): the browser makes it a square of 512 pixels at most and drops its metadata, place included, before sending it. The bridge then checks its headers, and never decodes it.
- A logo sent from the page is kept in `server-icon/` beside the settings, under its SHA-256, and goes with the backup. The one before stays until the next change, so that *Undo* finds it. A file you name yourself in `config.toml` is not in the backup, and is read when the settings are applied: after replacing it, restart the bridge or give it another name.
- A logo that cannot be used is left out of the handshake, with a line in the log and the reason on the page; the library is served all the same.
- A name and a logo prove nothing: a device still compares the fingerprint when it pairs.

**Accounts and rights.** An account is what the devices paired with it act as: none of them goes beyond it. A form sets its rights as a preset, or right by right:

| Preset | Rights |
|---|---|
| Full | library, saves, cheats, requests, sync, account, messages, app_backups |
| Child | the same without cheats, and an age limit (12 when the field is left empty) |
| Guest | the library only |
| Custom | the rights ticked; writing cheats and administration from an app (`cheats.write`, `admin`) only for an administrator |

The age limit is a rating cap for the whole account, applied at once to its devices already paired (where a device has a cap of its own, the stricter holds); *Hide what has no rating* hides the unrated. Changing the rights cuts the devices' scopes back with it. *Freeze* keeps the devices paired and answers them as a frozen account until you thaw it. *Delete* removes the account with its devices, invitations, save backups, app backups, requests, sync data and messages, and its AeroFoil login. A manager may do all this, but neither give nor change a scope it may not give: an account holding `admin` or `cheats.write` is for an administrator. When a pairing is approved, or an invitation made, for an account that does not exist yet, the form's preset makes it; an account that exists keeps its own rights.

**Consoles.** *Devices* lists the consoles paired with the bridge, and each has a page: its account, its rights, the age limit in force (the stricter of its own and its account's), when it paired and was last used, the short fingerprint of its key, the address and the program it last called from, and how much it asked for and was sent. From there you can give it a name of your own, take rights away (untick a right, or give it an age limit of its own: it never gains more than it was paired with), suspend it, or revoke it. A suspended console stays paired and is answered as a frozen account until you lift the suspension, which a revocation does not allow (it has to pair again). When a pairing waits for approval, its code and the fingerprint of the console's key are shown to compare with the ones the console displays.

### 🐳 In a container

Mount the folders read-only: the hashes are then computed in place, which is the recommended way. The configuration and the state (index, pairings) live in `/config`.

```sh
mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
docker run -p 8080:8080 -v ./config:/config -v /srv/games:/games:ro ghcr.io/boreale-labs/lantern-bridge:dev
```

To pair a device: `docker exec <container> lantern-bridge invite`. The image runs as an unprivileged user (uid and gid 10001), so `./config` must be writable by it.

The images are for `linux/amd64` and `linux/arm64`:

| Tag | What it is |
|---|---|
| `dev` | the last change merged: to try what is new, and it can break |
| `sha-<commit>` | one commit of `dev` (the first seven characters), kept for 30 days: to choose when to update, or to go back |
| `stable`, `latest`, `X.Y.Z`, `X.Y` | the releases, from the first one on: none exists yet |

To build it yourself, from a checkout with its `sdk/` submodule: `docker build -t lantern-bridge .`

The bridge writes nowhere but `/config`, so the container can be locked down; the CI runs the image this way on every change:

```yaml
# compose.yaml
services:
  bridge:
    image: ghcr.io/boreale-labs/lantern-bridge:dev
    ports: [ "8080:8080" ]
    volumes:
      - ./config:/config
      - /srv/games:/games:ro
    read_only: true
    tmpfs: [ /tmp ]
    cap_drop: [ ALL ]
    security_opt: [ "no-new-privileges:true" ]
    restart: unless-stopped
```

## 📦 Releases

Coming soon: nothing is released yet. A release will be made by this repository's CI from a tag, with release-please, and published on [the releases page](https://github.com/boreale-labs/lantern-bridge/releases).

## 📖 Documentation

The [Lantern Bridge site](https://bridge.lantern.boreale.dev/?utm_source=github&utm_medium=readme) (15 languages) walks through the sources, pairing and the administration pages; the details above live in this README until they move to `docs/`. To run the bridge in production (hardened install, backups and restores, the index, sources that stop answering, updates, access to the pages), read [docs/operations.md](docs/operations.md) (English; [français](docs/operations.fr.md), [Deutsch](docs/operations.de.md), [Español](docs/operations.es.md), [Español (Latinoamérica)](docs/operations.es-419.md), [Italiano](docs/operations.it.md), [Nederlands](docs/operations.nl.md), [Português](docs/operations.pt.md), [Português (Brasil)](docs/operations.pt-BR.md), [Русский](docs/operations.ru.md), [日本語](docs/operations.ja.md), [한국어](docs/operations.ko.md), [简体中文](docs/operations.zh-Hans.md), [繁體中文](docs/operations.zh-Hant.md), [Français (Canada)](docs/operations.fr-CA.md)). The protocol is on [lantern.boreale.dev](https://lantern.boreale.dev/?utm_source=github&utm_medium=readme).

## 🤝 Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) · [Code of conduct](CODE_OF_CONDUCT.md) · [Security](SECURITY.md)

Issues and pull requests go on this repository. A change to the protocol itself is proposed in [the specification's repository](https://github.com/boreale-labs/lantern). A security flaw is reported privately, as [SECURITY.md](SECURITY.md) says.

## 🧑‍💻 Development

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

## 🧭 How it's made

[![Human-led, AI-assisted](https://raw.githubusercontent.com/boreale-labs/boreale/main/branding/badge-ai.svg)](https://boreale.dev/how/?utm_source=github&utm_medium=readme)

Lantern Bridge is built by [JigSawFr](https://github.com/JigSawFr), a full-stack
engineer who has shipped production software for years, with AI coding
assistants as part of the toolbox.

- **I decide**: architecture, scope, what ships and what doesn't.
- **AI helps write**: first drafts of code and tests, docs, and the translations.
- **I review everything**: every change is read, tested and signed before it
  reaches `main`.

Nothing in the bridge calls an AI service. More on [boreale.dev](https://boreale.dev/how/?utm_source=github&utm_medium=readme).

## 📜 License and credits

**MIT**, see [`LICENSES/MIT.txt`](LICENSES/MIT.txt); every file says its licence ([REUSE](https://reuse.software/)). Maintained by [JigSawFr](https://github.com/JigSawFr), part of [Boréale](https://boreale.dev/?utm_source=github&utm_medium=readme).

# The administration pages

Back to the [README](../README.md). What each page does, and the setting behind it in `config.toml`. To run the bridge in production, read [the operating guide](operations.md).

## The first visit, and each page

Open `http://<host>:8080/admin/`. The first time, the server writes a one-time **setup code** in its log (look for `setup code`); enter it with the name and password you want for the owner. You are then signed in, and the **setup guide** opens (`/admin/start`), one step at a time: it offers the folders of games it can see (`/games`, `/mnt`, `/media`, `/srv`…; only names are read), follows the first read, then shows the address to type on a console, with a QR code, and the console's request to approve. Consoles only accept `https://`: opened over `http://`, the guide says so and leads to [how to add it](https://bridge.lantern.boreale.dev/start/?utm_source=github&utm_medium=docs#https). The pages then let you see the hashing progress and the sources, approve or refuse the devices that ask to pair, revoke a device, follow the logs live, and:

- **Library**: every title the bridge knows, as a shelf or a dense list (search, kind: games, updates, DLC and, when an AeroFoil gives some, the titles that have cheats; source, console, hashing state, sort), each title tagged Switch 1 or Switch 2 from its title id (`01…` or `04…`; a Switch 2 Edition that keeps its Switch 1 id shows as Switch 1; an unknown prefix shows nothing), and the exports carry it as `console` and a page per title: its games, updates and DLC, its files by source with their SHA-256, its cheats, what Atlas says of it, and a button to hash one file or the whole title again (`lantern-bridge rehash --title <id>` does the same). In the list, the Name, Version and Size headers sort both ways, and ticking titles opens a bar to hash them again together or to export them (CSV; the page's filters can be exported too, `/admin/library/export?format=csv&q=…`). The pages are paged, so a catalog of tens of thousands of titles stays light. A folder source can be opened to changes with `writable = true` (a checkbox when adding it, a button on the Sources page; off by default, and then the volume can stay read-only): the title page then offers to delete a file from the disk, with a confirmation, and the journal notes it (a count, never a name). Only a plain file of that folder, listed for that title, can be deleted: a link is never followed out of the folder. In the list, the Name, Version and Size headers sort both ways, and ticking titles opens a bar to hash them again together or to export them (CSV; the page's filters can be exported too, `/admin/library/export?format=csv&q=…`). The pages are paged, so a catalog of tens of thousands of titles stays light.
- **Activity**: what the bridge is doing, live (the transfers, by the name of their title and of their console, the conversions, the hashing), in one line when nothing goes on; under it, for who may read it, the journal, with a search and six filters (files, consoles, accounts, messages, sign-ins, bridge). The line of a scan opens on the names of its files until the bridge restarts: the journal itself keeps no name. The *Traffic* tab has the rates, the last 24 hours, the machines that called the library and the last days; the *Network* tab says [what holds the downloads back](network.md), if anything does, at which place if you gave your networks a name (*Settings › Networks*), and how fast each console usually goes; *Full screen* shows the figures to a screen across the room. Simple requests (the container's health check on `/.well-known/lantern`, a browser on `/` or `/favicon.ico`, a scanner's guesses) are counted apart and never make a machine or a rate; a request with a token is always the library's. (The live blocks arrive over one server-sent stream each, `/admin/live`, sent when the content changes; the server looks again at once when something happens (a pass ends, a file is hashed, a journal line is written, a request starts or ends), every second while a transfer or a rate is moving, and every five seconds otherwise; a browser without `EventSource` asks again every two seconds.)
- **Developer** (off unless `developer = true`): the last requests, the slowest hashing, a title as raw JSON, a few actions.
- **Settings**: a page for each subject, in four groups (the server, the alerts and connections, the people, the safekeeping), with how each one stands said on the first page. A search box finds a setting by its name, its explanation or its key in `config.toml`, and leads to it. A value that cannot be kept is explained beside its field, with what was typed still there; leaving a page with a change that is not saved asks first, and so does a change that erases something or opens the library to everyone. After a save, *Undo* is beside the word that says so. The pages write `config.toml` (keeping the keys it does not know); the bridge applies it as soon as it is saved, **with no restart**: it builds a new server from the file, swaps it in (the administrator stays signed in, a download in progress finishes on the old one), and the settings file is watched, so a hand edit is applied within a few seconds too. A file that does not load, or a server that cannot start, leaves the running one as it is and the pages say why. Only the address and port the server listens on (`--host`, `--port`) need a restart.
- **Sources**: add, remove, reorder and test a folder or a shop; each shows its state (reachable, **degraded**, unreachable) and, for a shop, how long its last read took. For [another Lantern server](sources.md#another-lantern-server-as-a-source), the code to approve over there, then what it is connected to.
- **Home**: the title answers first (*Everything works*, *Something needs a look*, or the name of the source that is down and how many games are still available), with what goes on under it: how many consoles are downloading and the time left, or the last download when nothing moves. The drawing behind it says the same with what the bridge really knows: the lit building is the library, the cover of each game being downloaded crosses the bridge at the pace of its download, with its percentage (three at most, the others are counted), and each house is a paired console, lit while it is online. The lamps of the bridge light up as far as the furthest download; when a source is down, the bridge and the library go dark. A cover steps on without gliding when the system asks for less motion, and with more contrast the drawing gives way to the same facts in words, which a screen reader always reads. Before the first source is added, the page leads to the setup guide. Then *Needs your attention* lists what waits for a decision, the most urgent first, each with its button: a source that does not answer (*Read again*), a certificate to decide on, a console that asks to connect, with its code, a person who wrote. Under it, the state of the bridge, a line for each part: sources, games and how far their verification is, disk, backup, access, version. Then the games most downloaded this week, counted only on the consoles that share their downloads (the page says how many; without one, the block is not there), and what is new in the library. Each role reads only what it may open: a console or a person is named only to who can answer them.
- **Dots on the menu**: a small count marks where something needs a look (*Home*, a source that does not answer, a device waiting to pair, titles to check, a failed conversion; red when broken, amber when worth a look) or is going on (transfers, conversions in progress). An entry of the menu that holds several pages adds up theirs, and so does the phone's *Menu* button. They update live; the read-only account sees only its own pages' dots.
- **Sessions** (in *Settings*): who is signed in to the pages, from where (address and browser) and since when, with a button to end one (yours included) or all the others at once; a session ends by itself after a while without use. A sign-in that is blocked after too many wrong passwords is a line of the journal (no address in it), and so is a session ended from the page.
- **Export and import** (in *Settings*): the settings as one TOML file to keep or give to another bridge (no password in it: a source only names the variable that holds it). To import, choose a file or paste its text: the page lists what would change, and nothing is written until you confirm. The bridge keeps its own identity (`uid`) whatever the file says, and the import is a line of the journal like any save.
- **Install and notifications**: the pages carry a manifest and icons, so a browser can install them as an app (from its menu), and a small service worker that keeps nothing (the pages are private and always read from the bridge). `/account` has its own, so that the people you host can do the same. What each one is told, and on which devices, is on *My notifications* (under your name): see *Notifications on a device* below.
- **Kept games** (in *Library*): the games the consoles take from your shops and your slow folders, read there once and sent from here afterwards. The page lists each one with why it is here (pinned, a new update that so many consoles should ask for, asked for lately), how much of it is, and when it was last taken; above, the room they take, how much of what was sent did not have to be read again, and what is still to be read ahead, with *Read them now* to not wait for the night. A game is pinned from there or from its own page: it then always stays, with its newest update and its add-ons. The room (`0`: a fifth of what is free), the folder and the hours are in *Settings › Kept games*; turning it off, or choosing another folder, asks first, because it deletes them. How it works: [sources.md](sources.md#the-games-of-the-shops-kept-on-the-bridge).
- **Speed and disk** (in *Settings*): hashing already uses the processor's own SHA-256 instructions when it has them (OpenSSL picks them), and `hash_threads` sets how many files are hashed at once (0: half the cores, one to four; one or two is kinder to a spinning disk or a share). `compress_threads` caps the threads nsz converts with (0: its own choice, every core for a block compression). *Diagnostic* says what the machine offers. There is no graphics-card path: neither SHA-256 nor nsz has one.
- **Homebrew** has two parts. The *sources* are lists in [Bivouac's open format](https://github.com/boreale-labs/Bivouac/blob/main/docs/source.md): [Bivouac](https://boreale-labs.github.io/Bivouac/) is there by default, others can be added, and [the consoles see only what you choose](#homebrew-sources). The *GitHub repositories* are followed one by one: add the address of a GitHub repository (or `owner/name`) and the bridge serves its latest release as homebrew, like Sphaira does: it reads the repository through GitHub's API with the ETag of the last answer (an unchanged release costs one light read, and a repository is read every six hours), downloads the `.nro` (or the only `.zip`, or the asset a pattern names) once, keeps it by its SHA-256, and serves it again after a restart without reading GitHub. A project can describe itself with a `lantern.json` among the assets of its release (`id`, `name`, `kind`, `summary`, `description`, `author`, `license`, `tags`, `genres`, `language`); without it the bridge takes the name from the repository, the summary, licence and topics from GitHub, and the version from the tag. The console a program is built for (`consoles`, spec § 6.1) is given when the program itself states it, in its first 4 KiB, and for a zip when all its programs state the same; most Switch 1 programs state nothing. An entry kept by an older bridge gets it at its next release, or with *Read now*. A zip carries its own manifest of files, and one that writes outside `/switch/<id>/`, `/atmosphere/` or `/switch/.overlays/` is refused with a sentence, as the specification asks. Only public repositories and addresses of GitHub are read, and an asset over 256 MiB is refused. Without a token GitHub allows 60 reads an hour; name an environment variable holding one with `github_token_env` for 5 000.
- **Status** (in *Health and logs*): each service of the bridge, whether it works, since when, and the incidents of the last 30 days. It is the page your people read, plus the names of the sources and the way to each one's details; see *The status page* below.
- **Diagnostic**: the state of the bridge as text to paste in a support request (versions, access, sources and their state, integrations on or off, health, the number of warnings), with no password, token, address or path unless you tick *Include addresses, paths and messages*; even then the webhook and notification addresses (they may carry a secret) and any login in an address are left out. `/admin/diagnostic.json` is the same for a machine, to be shared: a shop's host and port but never its path (it may hold a secret), no folder path, no error text, and the time and level of the recent problems without their messages.
- **Accounts**: *Invite someone* makes an account and its invitation in one form; the page of an account has a tab for its consoles, invitations and app backups, one for its messages and one for its access (its rights, its own pages, freeze, delete); with an `aerofoil` source, the AeroFoil user it acts as (only the name of the variable holding the password is kept). See *Accounts and rights* below.
- **Game requests**: the games people ask for from their Lantern app, a line for each with who asked and when, with any source. *Decline* takes a word to explain, *Mark as added* is for a game the bridge does not see, *Write* opens a message, and an answer goes to everybody who asked. A request closes by itself when the game arrives. A line says when the game is not out yet (from Atlas) or is above the age limit of who asks. A person sees and takes back their own on `/account`. The bridge keeps who asked, for what, when, and the answer, in `requests.sqlite3` (for its own user only, not in the backup), and an account that is deleted takes its requests with it. `enabled = false` in `[requests]` turns it all off.
- **Wishes and links from a web site** have no page here: they are the person's own. A site may link to a game at `/.well-known/lantern-title?platform=switch&title_id=…` (Lantern spec § 24, up to eight ids of the same game, comma separated); the page behind it, on `/account`, asks to sign in, then says whether the server has the game and offers to ask for it or to add it to *My wishes*. The address is only read: names and pictures are the bridge's, nothing changes before a button of that page, and a game hidden by an age limit is shown as one the server does not have. The handshake says so to apps and sites (`"pages": ["title"]`), as long as the accounts' pages are on. The wishes are those the consoles sync (spec § 20), in `sync.sqlite3` with what each console says it has installed (for the bridge's own user only, not in the backup); they go with the account.
- **Consoles**: every paired console, with a light on those that are online (being sent a file, or heard within the last five minutes), its account, its rights and when it was last used. For the consoles whose user agreed to be seen, the list also gives the firmware and how many games are outdated; for the others it says *not shared*. The filters keep the consoles online, those with outdated games, those used this week, those not used for 30 days, those suspended and those that share nothing; the search looks in the names, the accounts, the models and the systems. Each console has one page: at the top, the hours played each week when the person shares them, the last four weeks brighter; then its system, its games (those with an update first), its homebrew and its history, each on a tab, and its access. *Change the access* renames it, takes rights away, suspends or revokes it. A console that shares nothing says so and keeps its access.
- **Invitations**: a code that pairs a device without approval, for 1, 7 or 30 days and a number of devices. Its page gives the server's address, the code and a QR code to scan with a phone, and says when the console has paired. The QR code is drawn by the bridge itself, and holds the address the pages were opened at.
- **Diagnostic**: a JSON file with versions, sources, counts and recent warnings, and no secret.

The pages stand in Boréale's drawn landscape, at night or at dawn with the theme (a still picture behind the top of each page, served from the bridge and gone when a browser asks for more contrast), in the fifteen languages of Boréale (the browser's language, or the one chosen under your name in the menu: English, French and Canadian French, German, Spanish and Latin American Spanish, Italian, Dutch, Portuguese and Brazilian Portuguese, Russian, Japanese, Korean, Simplified and Traditional Chinese; a text a language lacks falls back to its base, then to English), with the fonts served from the bridge. The theme is automatic (it follows the browser's own light or dark preference, and when that changes), with a light and a dark choice one click away under your name in the menu (a choice of that browser, kept in a cookie). Both keep to WCAG AA contrast.

## Reading a list

Accounts, consoles, messages, the activity and the library are the same list everywhere: a search box (*/* goes to it) that answers while you type and keeps what you asked in the address, so a list can be bookmarked or sent; columns that sort; pages of 25; and, when nothing matches, a way back to everything. In the accounts and the consoles, ticking rows opens a bar that acts on all of them: suspend, lift the suspension or revoke for the consoles, freeze or thaw for the accounts. *Select all* takes every row the search and the filter find, those of the other pages too; if the list has changed since it was shown, nothing is done and the list is shown again. Each console and each account has its own line in the journal. On a phone a row is a few lines that open wherever they are touched. Moments are written in the time of whoever reads (*5 minutes ago*, *yesterday, 21:04*, then the date and the time), sizes, versions and rights in words. Without script the search has its button, and the moments say the server's zone.

## Finding one's way

The menu at the side has a few entries in four groups: *Content* (library, sources), *People* (accounts, consoles, messages), *Monitoring* (activity, statistics) and *Bridge* (settings, health and logs), and shows only what the role may open. Pages about the same thing are tabs of one entry: the homebrew is with the library, the pairings and the invitations are with the accounts, the tasks with the sources, the journal with the activity, the operators and the sessions with the settings, the status and the logs with the health. On a phone, a bar at the bottom keeps the four everyday pages under the thumb and *Menu* opens all of them. *Ctrl K* (or *Search*) finds everything from one box: the pages, tabs included, the games, the accounts, the consoles and each setting by its name, and begins what you do often (invite someone, write a message, add a source). Accents and capitals do not count, the words come in any order, and it offers only what the role may open. An entry with nothing to show, such as *Kept games* when every source is a folder of this machine, is not in the menu. The menu, the tabs and the box under your name work without script and with the keyboard alone (*Escape* closes them).

The pages answer the local network only (private and loopback addresses). Three settings in `config.toml` fit them to a proxy or a stricter network:

- `admin_allow = ["192.168.1.0/24"]` narrows the allowed addresses to those networks (the machine itself always may).
- `trusted_proxies = ["172.18.0.0/16"]` names the reverse proxies whose `X-Forwarded-For` and `X-Forwarded-Proto` are believed (read from the right, so a client cannot write its own address); the checks above, the sign-in limits and the cookie's `Secure` flag then follow the real client and HTTPS. Without it those headers are ignored.
- `admin_hosts = ["bridge.example.org"]` lists the names the pages answer to (the `Host` header); without it they answer to addresses, one-word names and local ones (`bridge.lan`), which a DNS rebinding page cannot be called. Behind a proxy with a real domain, list it.

`trusted_proxies` also gives the consoles the right address: without it, a bridge behind a proxy that ends the TLS hands out an `http://` QR code and refuses the signed calls of the devices it paired.

Mind that Docker's userland proxy (and Docker Desktop) can show every request as coming from the gateway, a private address: `admin_allow` then protects nothing, and the password is the defence. Publish the port with the default bridge network on Linux, or put a proxy in front and name it in `trusted_proxies`. Wrong passwords are counted per address (5 in 5 minutes) and per name (30 in 15 minutes); a session ends after 30 idle minutes (8 hours at most) and keeps at most 8 live streams. The session cookie is `HttpOnly` and `SameSite=Strict`, and `Secure` over HTTPS. `/metrics`, when the settings turn it on, follows the same rule (the local network only, whatever `admin_lan_only` says). The browser loads nothing from elsewhere.

What an administrator types is trusted: a source's address and the notification address are called from the bridge, `localhost` and a cloud's metadata address included (redirects are not followed); [a webhook](webhooks.md#where-a-call-may-go) is held to more. Keep the pages on a network you trust. The backup holds the settings (names of environment variables, never their values), the index, the journal and the games chosen by hand, nothing secret.

## Homebrew sources

*Homebrew › Choose homebrew* is the catalogue of a source: search (the author too), categories, and for each homebrew the gravest known risk, its level (Valley, Trail, Ridge, Summit), its consoles, and whether it is offered here. Its page gives, in this order: the risks, each with what to do and who says so; what replaces it when nobody maintains it; the button that offers it; captures, what it does, what it needs, what it works with; and the similar ones, the best rated first.

```toml
[[homebrew_sources]]
url = "https://boreale-labs.github.io/Bivouac/api/1/source.json" # there without being written; enabled = false turns it off
mode = "chosen"        # or "all": everything from `level` up
level = "trail"        # "valley", "trail", "ridge", "summit", or "" for any (mode "all")
risky = false          # with "all", also those with a known risk
# consoles = ["switch"]  # or "switch2"; both by default

[[homebrew_sources]]
url = "https://homebrew.example.org/source.json"
# local = true         # its host is a machine of your own network
```

- **What is chosen** is in `homebrew-choices.json` (mode 0600), with the `brick` and `security` risks accepted for each. One that gains such a risk afterwards is withdrawn at once, and *Home*, `/status` and the journal say so. With `mode = "all"`, *Stop offering it* leaves one out for good.
- **What is read.** The source and its lists once a day, with the ETag of the last answer; the sheet of a homebrew when its page is opened or when it is offered; its icon and captures when a page shows them, served from here. Only `https`, a few megabytes at most, five redirects at most, and never an address of your own network unless `local = true`, and then only the host you typed. When a source does not answer, its last copy stays. A `schema` newer than this version reads is left alone.
- **What is served.** Each file is taken once from its author, checked against the size and the SHA-256 of the sheet, and kept in `homebrew/sources/files`; every console takes it from there. Another file at the same address is refused, and the source is read again later. The old version leaves when nothing names it any more. The description the apps show starts with the known risks.
- **What is not served**, with the reason on its page: a homebrew whose source does not say where it goes, a `.7z`, more than 256 MiB, and a zip that writes elsewhere than in `/switch/<id>/`, `/config/<id>/`, `/atmosphere/` or `/switch/.overlays/`, as the specification asks.
- **Two of the same.** A repository followed on its own wins over the same project in a source. A source moves only when you agree to its new address.

## Atlas

By default (`atlas = true`) the bridge fetches one public file once a day, [Atlas](https://atlas.boreale.dev)'s `platforms/switch/games.json` (CC0: names, release dates, developers, publishers, genres, series and modes from Wikidata, themes, keywords, perspectives and the rating from IGDB, Steam's rating), from the jsDelivr CDN (`cdn.jsdelivr.net`, Atlas's documented address) and, when that does not answer, from `raw.githubusercontent.com`. It keeps the file in its state directory (`atlas.json`) and reads it lazily: a game's entry is built the first time its sheet is asked for. It fills in what a source leaves empty, field by field (the order for a game's texts is the source of the configuration, then Atlas, then the file name; a publisher missing from a source's sheet is Atlas's even when the summary is the source's), and the title's page says where each field comes from (`lantern-bridge` keeps this in its own state, the sheet Lantern serves does not carry it; the developer-mode check of a title prints it as JSON): the genres, developer, publisher and release date, the players (from the modes), the tags (genres, themes, perspectives, series and keywords, 32 at most) and the game's Wikidata item (`atlas`, when Atlas publishes it for the game). Three small files beside it (`names.json`, `versions.json`, `editions.json`, built from titledb) are fetched the same way, each kept in its own copy (`atlas-names.json`, `atlas-versions.json`, `atlas-editions.json`) and each optional: `names.json` gives a game's name when neither the source nor Atlas's games file does (the order for the name is the source, Atlas, titledb, then the file name), `versions.json` gives the languages and the most players when nothing better says, and the newest version of each game, so the Library shows an **update out** badge, the title's page a **Newest version known** card, *Home* an information line and the developer-mode check a note when a game has a newer version than the library holds, even when the library holds no update at all, and `editions.json` makes a regional edition (another id of the same game) take the entry, name, languages and versions of the game it is an edition of. A newer `schema` than the bridge reads is treated as absent. Nothing about your library is sent: it is a plain `GET`. Set `atlas = false` (or untick it in the settings) and the bridge contacts nothing outside your sources.

## Covers and artworks from Atlas

Atlas also names the IGDB image of a game's cover (`igdb_cover`) and of an artwork (`igdb_art`). By default (`atlas_images = true`, needs `atlas`) the bridge takes each one **once**, the first time the sheet of a title it serves is made, and serves it itself from `/v1/media/<sha256>` (the content-addressed media of the specification, SPEC.md § 7.1): the cover becomes the sheet's `icon` and the artwork its `banner`, only when no source gives one (a source's image always wins), and the title's page says `atlas` for them. A console or a phone never calls IGDB, so nothing about your network reaches it. The bridge's own requests are plain `GET`s to one address, `images.igdb.com` (no redirect followed), one at a time with a pause between two, and what comes back is judged by its first bytes, never by what the server says, and is refused above 2 MiB. The images are kept in `atlas-images/` of the state directory, named by content, with an `index.json` (`schema` 1; a newer one is read as absent and not written over); the folder holds `atlas_images_mib` MiB at most (512 by default, 16 to 10240), and over it the images used longest ago leave first. An image IGDB does not have is asked for again after a week, one that failed after a day. IGDB's terms for its images are for you to read: the bridge is meant for your own server, for your own library. Set `atlas_images = false` (or untick it in the settings) to keep Atlas's text without its images.

## MQTT

Give the bridge a broker (*Settings › Integrations*, or a `[mqtt]` table: `host`, `port`, `user`, `password_env`, `prefix`, `tls`) and it publishes under `<prefix>/<uid>` (`lantern-bridge` unless you change it): `state`, a retained JSON document of `schema` 1 every 30 seconds (status and checks, titles, files hashed and waiting, traffic, each source up or not, degraded or not, and how long its last read took, whether the index is sound or was rebuilt, and, with scheduled backups on, when the last one was written and whether the last attempt worked; no path and no name of a device), `problems` (how many checks are not good), `event` (one JSON line per journal entry as it happens, not retained: no path, no title), and `availability` (`online`, and `offline` as its last will). An order on `order/rescan` reads every source again now. Home Assistant's [Boréale integration](https://github.com/boreale-labs/boreale-ha) reads these topics.

## Webhooks

In *Settings › Webhooks* the bridge calls Home Assistant, n8n or a script of yours when something happens: each one with its own events, its own secret, and the list of what was sent. A failure that lasts shows on *Home* with its reason, and [one that is dead or keeps failing is turned off](webhooks.md#when-the-bridge-turns-one-off) by itself. [webhooks.md](webhooks.md) says how to add one, with ready recipes for both, what a call holds and how to check it.

## Notifications

Set an address in *Settings › Notifications*, where *Send a test* checks that it reaches you (or `notify` in `config.toml`) and the bridge sends it a short text when a source stops answering (priority high), when it is back, when a newer release is out, and when a person wrote to you (who and from which device, never the text): a POST of plain text with ntfy-style `Title`, `Priority` and `Tags` headers, which ntfy reads as is (`https://ntfy.sh/your-topic`). No path and no title of your library is in it; a call that fails is logged and not repeated.

## E-mail

*Settings › E-mail* lets the server write to people: an invitation, the link of a new account, a forgotten password, a sign-in from an unknown browser and what changes on an account. It is off until an administrator sets it, with [Resend](https://resend.com) or any SMTP server; each person may also choose to get their messages, answers and new games that way, at once or in a summary (*Chosen messages a day, at most* keeps the rest of your service's allowance for links and security); a message you write to many can go [by e-mail too](mail.md#a-message-to-many), and the page says beforehand to how many people and over how many days; the page checks the domain of the sender, sends a test and says what became of the last messages. An address that refuses a message, or whose reader calls one spam, gets no more of them, by the [webhook of Resend](mail.md#the-webhook-of-resend) or the answer of the SMTP server; *Accounts* can show those accounts alone, and the *Access* tab of each writes there again. [mail.md](mail.md) walks through it.

## Notifications on a device

*My notifications* (`/admin/notifications` for an operator, `/account/notifications` for the holder of an account) is where each one chooses what they are told: a line per subject, a box for *On this page* and one for *On my devices*. Everything is off at first. An operator sees only the subjects their role can open, and an account only those of what it has (requests when they are on, messages when it may read them).

- **Subjects.** Accounts: messages, answers to game requests, new games they may see, what they follow (below) (those hidden by the strictest age limit, of the account or of any of its consoles, are neither named nor counted), a new device or browser, their two-factor sign-in turned on, off or reset, a passkey added or removed. Operators: a source down, a disk almost full, a failed backup, a damaged index, anything else the home page lists under *Needs attention*, each when it begins and when it is over ([how](mail.md#when-something-is-wrong)), sign-ins blocked, a new browser on their account, their two-factor sign-in turned on, off or reset, a passkey added or removed, a device waiting to pair, messages, requests, answers, a planned message that did not leave, conversions, a newer bridge.
- **What a person follows.** *What I follow*, on `/account`, finds a game or a series by its name and follows it; the page of a game has the same buttons. A game tells of its updates and its DLC, a series (those of Atlas) of its new games, and a game of *My wishes* of its arrival. A new game that is also followed is told once, unless the two subjects go to different places. The first thing followed turns the subject on, on the page and on the devices of that person. 200 games and series at most each.
- **A big arrival is one message.** While files still wait to be read, what came is held, then told in one notification with a count: once nothing waits any more, or ten minutes after the last thing that came, and after six hours at the latest. What is held outlives a restart.
- **On the screen**, a sentence that names nobody and no game ("A game request was answered."); the names are on the page the notification opens, and in the list, for 30 days.
- **Grouping and quiet hours.** What repeats within a minute is one notification with a count (five seconds for what is urgent). In the quiet hours of a person, in their time zone, everything waits for the end and leaves as one; what is urgent comes through when they allow it.
- **Devices.** Ten at most for each person, with a name, the last use, a test and a way to remove each. One the push service says is gone is removed by itself.
- **By e-mail.** With [e-mail](mail.md#what-each-one-chooses) set and a confirmed address, the holder of an account may also get messages, answers, new games and what they follow by e-mail, at once or in a daily or weekly summary, with a link in each that stops them. An operator confirms an address on *My account* and has the same choice for all they may be told of; when e-mail does not work, their devices are told of the problems instead.
- **HTTPS.** A browser gives notifications only to a page of an `https://` address whose certificate it trusts (or `localhost`): without it, somebody on the way could send false ones. On an iPhone or an iPad (iOS 16.4 or newer), only the page put on the Home Screen may; the page shows how.
- **What goes out.** Web Push: a message encrypted for that browser (RFC 8291), signed with the bridge's own key (VAPID, RFC 8292), sent through the push service of the browser (Google, Mozilla, Apple or Microsoft), which sees that a message goes by but not what it says. No account is needed, and a subscription for any other address is refused. A send that fails for a passing reason is tried again three times, over a little more than an hour.
- **Files**, for the bridge's user only (0600) and in no backup but the complete copy: `push.sqlite3` (the key and the devices, sealed with AES-256-GCM), `notices.sqlite3` (the choices, the quiet hours, what each one follows and the lines of the last 30 days), `seal.key` (what seals the first; `LANTERN_BRIDGE_SEAL_KEY` names another file for it, a Docker secret for instance). Without `seal.key` the devices cannot be read any more, and each one turns notifications on again.

## Compressing and decompressing

In a folder open to changes (`writable = true`), a file of a title can be converted from its page (*Convert…*): NSP to NSZ and XCI to XCZ, or back. The bridge does not compress anything itself: it runs the [`nsz`](https://github.com/nicoboss/nsz) tool, one task at a time, which needs your own console keys. It comes with the bridge (a dependency, and so in the image); you only put your `prod.keys` in the configuration folder (the one with `config.toml`); the bridge never reads them, and the page says what is missing. Choose the level (3 to 22, 18 by default) and the mode (solid, the smallest; or block, readable without decompressing). The result is written next to the original, never over a file of the same name, and the original is kept unless you tick *Delete the original afterwards*: it then goes only once the tool finished and verified the contents. The form shows the size the result should have for the level and mode chosen (from the conversions already done here when there are some, else typical figures, which vary a lot with the game). The *Tasks* page (a tab of *Sources*) and the Activity page show the queue with a real progress bar (the tool's own, read from its machine-readable output), the percent, the time left, the speed and the step, then what was saved; a Cancel button stops one; a task that fails or is cancelled leaves the folder as it was, and a settings reload does not stop it.

## NUP files

A `.nup` (NX Package, the container of decrypted Switch and Switch 2 dumps) in a folder is served like a package, as an app of format `nup` with the token `requires: ["sd-launcher"]`: no console installs it, a launcher the user put on the SD card runs it, and a client places it in `/Games/` (Lantern spec, Annex A.1). Its identity comes from the file, never from its name: the title id, the version code, the name and the display version are read from its header, and `includes` lists the updates and add-ons it holds (so a client does not offer the platform's update over it); a NUP of an update alone is an app of type `update`. Only a complete, valid file is hashed and offered: one still being copied, broken or in the wrong version waits, and *Library › NUP files* says why. The pages list every NUP with its console (Switch 1 or Switch 2, from the title id), title, version and contents. A NUP split into parts for a FAT32 card (`Name.nup.001`, `.002`… in the same folder, numbers without a gap) is one file of the library: the bridge reads its header across the parts, hashes them end to end, and serves them as a single file of the whole size, so the client sees the same NUP whether it is split or not (the same NUP split and unsplit is one app). It is offered only when all its parts are there: the header gives the full size, so a missing or unfinished part waits. There is no setting for it: the bridge serves what it finds.

A `.nup` of a RomM or of a Tinfoil shop is the same app, checked the same way: its header is read with range requests, then the file is hashed and relayed like any other of that shop. It is listed on the same page; until its header is read, and when it is refused, *Library › Ignored files* says so with the reason. A NUP split into parts is only read in a folder. Ownfoil and AeroFoil do not list NUP files.

## Backup

*Settings › Backup* downloads a zip, and `lantern-bridge backup -o file.zip` writes one (the bridge may run): the settings (`config.toml`, no secret in it: passwords are read from the environment) with the logo the pages keep, the index with the hashes already computed, the activity history, the daily counts of *Statistics*, the games chosen by hand and the message templates. Pairings are not in it, so a device pairs again, and neither are the messages, the app backups nor the telemetry: they are in the [complete copy](#complete-copy), like everything this page says is not in the backup. To restore, stop the bridge and run `lantern-bridge restore file.zip` (in a container, with the file in the `./config` volume: `docker run --rm -v ./config:/config lantern-bridge restore file.zip`); it refuses an archive of a newer schema, and keeps what it replaces beside it as `.before-restore`.

## Scheduled backup

Off by default, because it writes to the disk: turn it on in *Settings › Backup*, or in `config.toml`:

```toml
[backup]
enabled = true
every = "daily"      # or "weekly" (Mondays)
hour = 3             # local time of the machine, 0 to 23
keep = 7             # archives kept, 1 to 365
directory = "backups" # optional; relative to the settings' folder, which is the default
# key = "age1…"      # written by Settings › Backup: the archives are complete copies, sealed for your recovery key
# app_backups = true # with a key: hold the backups of the consoles' apps too
```

At the hour, the bridge writes the same archive as above to `lantern-bridge-backup-YYYYMMDD-HHMMSS.zip` (first as a hidden `.partial` file), then **reads it back as a restoration would**: the manifest and its `schema`, the settings, the integrity of the zip and of each database (`PRAGMA integrity_check`). Only a good archive is kept, and only then are the oldest ones beyond `keep` deleted; the schedule only ever deletes files named like its own, so nothing else in the folder is touched. A bridge that was off at the hour makes the missed backup when it starts. A failure leaves the old archives alone, is tried again an hour later, and shows as a `backup_failed` line of the journal (also sent to the notification address), a `backup` warning in the health (`/healthz` goes to `warn`) and an item of *Home*'s list of what needs a look; a bridge whose last archive is two days old (two weeks for a weekly one) warns too. Each good one is a `backup_done` line. A token of the [API](api.md#change-the-settings) can ask for one at any moment, kept in the same folder and counted among the same `keep`, with or without a schedule. The archives are on this machine like the files they copy: send them elsewhere (a synchronized folder, a NAS) if the disk is what you fear. They hold no secret (see above). With a recovery key, the archives are [complete copies](#complete-copy) instead, sealed.

## Complete copy

A copy of everything that nothing else gives back: the settings, the accounts and their access, the pairings, the invitations, the API tokens, the messages and drafts, the game requests, the wishes and sync data, the save backups, the app backups (unless `app_backups = false`), the telemetry, the webhooks, the mail and notification choices, what each one follows, the activity, the index, and `seal.key` with what it seals. A bridge restored from one, on this machine or another, is the same bridge for the consoles: none pairs again.

- **The recovery key.** *Settings › Backup* makes it, or `lantern-bridge recovery-key` (`--replace` for another one). It is shown once and has to be pasted back; the bridge keeps only the public half, in `config.toml` (`[backup] key = "age1…"`), which seals and cannot open. **Without the recovery key nobody can read the copies: not a thief, not the bridge, not you.** Keep it in a password manager or on paper, away from the machine. After a change of key, the copies made before still open with the old one only.
- **The file** is in the [age](https://age-encryption.org/v1) format, version 1 (X25519, HKDF-SHA256, ChaCha20-Poly1305), so the `age` tool opens it too: a zip with a `manifest.json` (`schema` 1) in it.
- **When.** Once there is a key, the schedule above writes complete copies (`lantern-bridge-backup-YYYYMMDD-HHMMSS.age`) with the same `keep`. *Make a copy now* and *Download a copy* are on the page, and `lantern-bridge backup --complete -o file.age` writes one. The zips of before stay readable, and count among the `keep`.
- **Checked by a restoration.** Each copy is restored in a scratch folder before it is kept: every file, every database opened and checked. The page says when, and what the copy holds. What the bridge cannot check alone is the key you kept: *Try a restoration with my key*, or `lantern-bridge restore --check FILE`, does the same with it and changes nothing.
- **The accesses, apart.** `lantern-bridge-access.age`, beside the copies and sealed for the same key, holds only who may come in (accounts, pairings, tokens, feeds), and is written again within a minute of a change. Restored with an older copy, it keeps revoked what was revoked since, and keeps the consoles paired since. Take it with the copies.
- **To restore**, stop the bridge, put the copy and `lantern-bridge-access.age` in the same folder, and run `lantern-bridge restore FILE.age` (in a container, `docker run --rm -it -v ./config:/config lantern-bridge restore /config/FILE.age`). It asks for the recovery key, or reads it from `--key-file`. The whole state is built and checked beside the present one before anything moves, and what it replaces is kept as `<name>.before-restore`. `--as-it-was` ignores the newer accesses.
- **Nothing leaves twice.** The e-mails, webhooks, notifications and scheduled messages that waited in the copy may have left since: they are not sent, and the pages say why. A message that went on being sent to new consoles is ended. A new source scan does not announce the whole library as new.
- **What cannot be known.** Without `lantern-bridge-access.age`, the bridge cannot know what was taken back after the copy. It closes the invitations and first-access links of the copy, and *Home* asks to look at the accounts, the consoles and the API tokens until you say that you have. What was written after the copy is lost.
- **Never two at once.** Two bridges with one identity would both answer the consoles. The restoration refuses while the bridge of the copy still answers at its address or on the local network (`--anyway` passes over it). Each bridge then looks for a twin every hour in the same places: *Home* and `/healthz` (`twin`) say so, and which of the two is probably the old one. A twin that neither place reaches is not seen, so stop the old bridge first.
- **Not in it**, on purpose: the games, `prod.keys` and `keys.txt`, the certificate of your reverse proxy, the environment variables (the passwords of the sources), a logo file you named yourself, and what the bridge finds or measures again (the kept games, Atlas data, pictures, `network.sqlite3`, `status.sqlite3`).
- **Where.** A folder on another disk is what saves you when this one dies: `directory` may name one, and the page warns when the copies are on the same disk as the bridge. The files say nothing without the key, but their names and sizes do show, so keep the folder to yourself.
- **What was erased** stays in the copies made before, until newer ones replace them: with `keep = 7` and one a day, a week.

## Announcement

On by default; *Settings › General* (`announce = false`) turns it off. The bridge answers Lantern's "who is there" datagram on UDP 47115 and advertises itself over multicast DNS as `_lantern._tcp` (spec § 4.1), so Lantern clients list it without an address typed. It says only its name and its uid, and only to addresses of local networks; a client still trusts it only through TLS and pairing. The port it announces is the HTTPS port clients must use, that is your reverse proxy's: `announce_port = 443` by default, set it if the proxy answers elsewhere. In a container, Docker's default network keeps the multicast inside: use the host network (`network_mode: host`, or `--network host`) for the announcement to reach the LAN, or leave it off and type the address.

## Updates

On by default; *Settings › General* (`update_check = false`) turns it off. The bridge reads GitHub's latest release once a day and says on *Home* when it is newer (and `update` in the MQTT state). It sends only the request, so GitHub sees the machine's address as for any download, and it downloads and installs nothing.

## Disk space

*Sources* shows the room left on the volume of each folder, *Home* the room left for the bridge itself, and the health warns when the volume of the state (the index) has less than `low_disk_mb` free (500 MiB by default, *Settings › Speed and disk*; it fails below 20 MiB). A folder full of games is not a fault, so a folder's room is shown and not judged.

## Integrity of the index

The index (`index.sqlite3`, the SHA-256 of every file served) is checked when the bridge starts and then once a day: SQLite's own `quick_check`, and the rules a row must follow (a size is not negative, a hash is 64 lowercase hexadecimal digits). A file that fails at start is never served: it is set aside beside the state as `index.sqlite3.corrupt-<date>` (kept for you to look at, delete it when you are done), an empty index is created and the next pass reads the sources again and hashes the files again (the journal says *Index rebuilt*, and the health warns until the next start). A damage found while the bridge runs fails the health (`index`, the journal says *Index damaged*, and ntfy and Web Push tell you when they are on); restart the bridge to rebuild. A newer schema is not a damage: that file is left as it is.

## Changing the settings safely

Each save keeps the file it replaces beside it (`config.toml.previous`, one level, same permissions); *Undo*, beside the word that says it was saved or under *Last change* on the first page of *Settings*, brings it back, and pressing it again brings the change back. What a change erased does not come back. *Try it first*, under *Add a source*, reads a folder or asks a shop for its listing without saving anything, and a refused form keeps what was typed. *Setup guide* (`/admin/start`) walks an empty bridge through its first source, its first read and its first pairing.

## Journal

*Journal* lists what happened to the bridge, newest first: it started, a scan found changes (`+added ~changed -removed` for a source), a source stopped answering and came back, or turned slow or unstable (`source_degraded`) and recovered (`source_recovered`) (the turn, not every pass), a newer release came out, settings were saved or taken back, a device was paired, refused or revoked, a backup was restored (`lantern-bridge restore` writes that line itself). Each line made from the pages carries the operator who did it (shown after the line, with its own column in the downloads and an `actor` key in the MQTT event); the bridge's own lines, a scan or a source going down, have none. A source read again, a file checked again, converted, given another game or deleted has its line too, whether a page or a token of the API asked for it (the line then starts with `API: ` and the name of the token). A device paired, refused, changed or revoked names its account and its device. It can be downloaded as CSV or JSON (cells that a spreadsheet would run as a formula are quoted). It is kept in `activity.sqlite3` for 90 days (50 000 lines at most), holds no path and no title, and is for managers and above. It is in the backup with the rest of that file. Every save of the settings (and every undo) leaves a line that says who made it (the account and its role), from which address, and what changed: a switch or a number as `public: false -> true`, a text (a name, an address, a path) only by its name, and a source that comes or goes by its id, so that no value that may be private reaches the journal.

## Operators and roles

The first account, made with the setup code, is the owner. *Operators* (the owner's page) adds the others, each with one of four roles, every role able to do what the ones before it can:

| Role | Opens |
|---|---|
| Read-only | *Home*, the library (with its checks and exports) and the activity |
| Manager | also the journal, the pairings, the devices, the accounts and the invitations: who may use the bridge and with which consoles |
| Administrator | also the sources, the settings, the tasks, the logs, the diagnostic and the developer page, the messages, and the AeroFoil login of an account (it names a secret) |
| Owner | also the operators, the backup, and the export and import of the settings |

A role is checked on the server for every request, not only hidden in the menu, and a page that nothing names needs an administrator. Changing a role, setting a password or removing an operator acts on the sessions already open, at once. Everybody changes their own password from *My account* (a link in the footer), which ends their other sessions; too many wrong guesses of the current password are slowed down like a wrong sign-in. An owner who lost the password runs `lantern-bridge operator reset <name>` on the machine that runs the bridge (it asks for the new password twice, without showing it, or reads one line on the standard input; `lantern-bridge operator list` lists the operators). The last owner cannot be demoted or removed.

## Two-factor sign-in

After the password, a six-digit code from an authenticator app or a password manager (TOTP, RFC 6238: SHA-1, six digits, 30 seconds, what every app reads). It is the same for an operator (*My account*) and for the holder of an account (*Security*, on their own pages): scan the QR code, or open its address in an app of the same device, type the first code, and keep the ten recovery codes, shown once. A code serves once, and so does a recovery code. Turning it on ends the person's other sessions.

- **Who must have it.** *Settings › Two-factor sign-in*, the owner's: whoever wants to (the default), the operators, or the operators and the accounts, with the days they have to set it up. Until then their pages say from when; after that, nothing else opens before it is done, and nobody turns it off.
- **Whichever way in.** An account's code is asked after its password, its single sign-on and its first-access link alike. An operator who comes from a proxy or a provider has no password here: that service checks them, and its own second factor counts.
- **Not concerned.** Consoles, their pairing, the invitations, the API's tokens and the feeds: none of them signs in with a password.
- **A fresh check.** Ten minutes after the sign-in, a change that opens doors asks for the code again, or for the password without a second factor, or a passkey: the operators, the access and two-factor settings, the API and its tokens, the webhooks, an import, a restore or an undo, an account's access, its removal, the address of a feed, one's own or on an account's page, and one's own second factor. What was filled in waits in memory for five minutes and goes on once.
- **A lost phone.** A recovery code opens the account, and the pages then say that one did. Without any, the owner resets an operator in *Operators*, and an administrator resets an account on its *Access* tab: the passkeys go too, the sessions end, the journal has a line, and the person is told at their next sign-in. On the machine, `lantern-bridge operator reset-two-factor <name>` and `lantern-bridge account reset-two-factor <name>` do the same. A new first-access link sets a password, and never takes the second factor away.
- **Too many tries.** Five wrong codes end a sign-in, and ten in fifteen minutes stop that person's codes for a while.
- **On the disk.** The secrets are sealed (AES-256-GCM) with a key of the bridge, `seal.key`, in the folder of the settings and readable by its user only; the recovery codes are kept as hashes. None of it is in a backup or an export. `LANTERN_BRIDGE_SEAL_KEY` names another file to read the key from (32 random bytes in base64: `openssl rand -base64 32`), such as a secret of your container. If the key is lost, codes are refused, never waved through; the recovery codes still work, and so do the commands above.
- **The clock.** Codes follow the time: keep the machine's clock right (NTP). At the first code, the page says by how much the two clocks differ.

```toml
[two_factor]
required = "operators"   # nobody (the default) | operators | everyone
days = 14                # what the pages counted `starts` from
starts = 2027-01-31      # from this day, nothing else opens before it is set up
```

### With a password manager

The forms follow what password managers look for (1Password's guidance for websites, and the `autocomplete` values of HTML): each sign-in fills its name, its password, then its code; a change of password carries the name it is for and the rules of a new one, so that the manager updates the right entry and makes a password that is accepted; pasting works everywhere. `/.well-known/change-password` leads to the page that changes it. A passkey is saved and offered by the manager itself (below). With 1Password in the browser, *Scan QR code* reads the code on the page and keeps it with the sign-in, under the name of your server.

## Passkeys

A passkey (WebAuthn) signs in with a fingerprint, a face or a PIN: nothing to type, and nothing a false page can take, since the browser only answers the name the passkey was made for. It is the same for an operator (*My account*) and for the holder of an account (*Security*): *Add a passkey*, then say yes to the window of the browser, the phone or the password manager. Each person keeps up to ten, which the page names (after the password manager or the device that holds them, when it says which it is), dates, renames and removes.

- **Signing in.** The passkeys are offered in the field of the name, and by *Sign in with a passkey* below the form. It takes the place of the password and of the two-factor code: the device checks who holds it, and the server refuses an answer that does not say so. Every sign-in with one is checked against a challenge that serves once.
- **Beside the password.** The password stays, and still opens the pages by itself: turn two-factor sign-in on, so that a stolen password is not enough. Where the server makes a second factor compulsory, a passkey counts as one: the password alone then opens nothing, and the last passkey cannot be removed before another one, or the codes, takes its place.
- **Where it works.** The pages have to be opened over https, by a name, with a certificate the browser trusts without a warning (Let's Encrypt, or your own authority once it is installed on the device); `http://localhost` also does. At an IP address or over plain http, the page says why there is none. Behind a reverse proxy, list it in `trusted_proxies`, and let it pass `Host` or `X-Forwarded-Host` and `X-Forwarded-Proto`; with OpenID Connect, the name of `public_url` counts too.
- **If the name changes.** A passkey belongs to the name it was made at, without the port. At another name it is neither offered nor accepted, and the page shows *only at …* beside it. Before a move, make sure everybody knows their password; after it, sign in with it and add a new passkey.
- **A fresh check.** Adding or removing one asks who you are when the sign-in is more than ten minutes old, and a passkey answers that question everywhere it is asked.
- **Lost.** Sign in with the password, or with another passkey, and remove the lost one. If the server asks for more than the password, *Reset passkeys and two-factor sign-in* (*Operators*, or the *Access* tab of an account) and the two `reset-two-factor` commands remove them all; the person is told.
- **Who has none.** A person who only comes through a proxy or a provider: that service checks them, with its own passkeys if it has some. Consoles and API tokens are not concerned.
- **On the disk.** Only the public half of each passkey, which signs nothing, beside the operators and the accounts. They are in no backup, like the accounts themselves.

Password managers find the page that manages them through `/.well-known/passkey-endpoints`, and are told which passkeys still open something, so that those that listen forget the others. 1Password keeps them, with its post-quantum signatures (ML-DSA) when it offers them, and proposes them in the browser and on the phone.

## Signing in through a proxy or a provider

Besides the operators' own passwords, the pages can let in the people of an authentication proxy (Authelia, Authentik, oauth2-proxy…) or of an OpenID Connect provider. Both are set in `config.toml` (the pages do not edit them), and both turn a person's **groups** into a role; someone none of whose groups is listed does not get in (the journal says *Sign-in refused*, with their name):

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

## Accounts and consoles from a terminal

For an installation without a browser, or a script, the same store as the pages (the bridge may run): `lantern-bridge account list|create|freeze|unfreeze|delete` (`create <name> --preset full|child|guest --age 12 --hide-unrated`; `delete <name> --yes` takes the account's consoles, invitations and what is kept for it, and its AeroFoil login, with it) and `lantern-bridge device list|suspend|resume|revoke` (`device list --account <name>`; `suspend|resume|revoke <id>` with the id the list shows). `list` prints a table, or JSON of `schema` 1 with `--json`; neither shows a token or its hash. Each change is a line of the journal whose actor is `(command line)`. Add `--config <file>` when the bridge's files are not in the current folder (in a container: `docker exec <container> lantern-bridge account list`).

## The API

For a script or another tool, off by default. *Settings › API* turns it on (the owner), says whether it answers outside the local network and what the holders of accounts may give to tokens of their own, and lists every token: what it opens, its last use, its end. The owner makes them there, an administrator can revoke any of them. `lantern-bridge token` does the same from a terminal. It reads and manages the library, the accounts, the consoles, the game requests and the messages, never further than a manager may on the pages; how people sign in stays on the pages. [Its guide](api.md) says what a token may do and where the API answers.

## Approving a device

A device that pairs shows a code, a QR code and the short fingerprint of the server's key. The QR code opens `/pair`, which shows the code and the server's key to compare with the device, then leads to the administration: the operator signs in (a manager at least), sees the device, what it asks for, the code and the server's key, and approves or refuses. Opening the page approves nothing; a code works once, for ten minutes, and ten wrong codes from an address close the page to it for a while. From where the administration does not answer (`admin_lan_only`, `admin_hosts`), `/pair` shows the server's key and says what to do, never whether the code is a good one.

The bridge does not end the TLS, so name the certificate your proxy serves in `config.toml` for the pages to show its key; the file is read again each time, so a renewal is followed:

```toml
tls_certificate = "/certs/fullchain.pem"   # the PEM file, or instead the SHA-256 of the key (hex):
# tls_spki = "3f9a1c07…"   # openssl x509 -in cert.pem -pubkey -noout | openssl pkey -pubin -outform der | sha256sum
```

## The accounts' own pages

On the *Access* tab of an account's page, *Make a link* gives a link that works once, within seven days. The person opens it, chooses a password or signs in through your OpenID Connect provider, and from then on signs in at `/account`. Their pages have four places, at the top of the screen, and under the thumb on a phone:

- *Home*: the same bridge as on yours, with their own consoles alone: a lit house is one that is online, and what they download crosses it, said in words too. Under it, their devices (rename one, sign one out) and what is new in the library.
- *Games*: the covers of the library, with a search, the genres, what arrived over the last 30 days, what is on their consoles and the updates left to install (known only for a console that shares its games). A game's page says what it is, its versions, and on which of their consoles it is. A search that finds nothing here proposes games Atlas knows, to ask for or to keep as a wish. Their wishes and their requests are the two other tabs.
- *Messages*, when you turned them on.
- *My account*: what they are told of, their password, passkeys and e-mail address, their activity, their app backups, what their consoles share, their feeds, the status of the server, their rights, and the copy of their data. They make tokens for [the API](api.md#tokens-of-members) there when you allow it.

An account sees in *Games* exactly what its consoles see: nothing its age limit hides, not even the number of games hidden, and an account with an age limit is proposed no game from elsewhere. A frozen account sees no library.

They approve a device for themselves: its QR code leads to *Sign in with my account*, the page shows the device's code and the server's key to compare, and only the rights the account holds can be given (never `admin`, which an operator approves). *I run this server* on the same page keeps the operator's way. *Close their pages* closes the pages to that account; its devices stay paired.

- An account never opens `/admin/`: its sessions (24 hours, 2 hours idle), cookies, form tokens and sign-in limits are its own.
- The pages answer wherever the library does, over HTTPS; `http://` only from the machine itself. Serve a certificate browsers accept: [the operating guide](operations.md#the-accounts-own-pages) says how. After a browser's warning, nobody should type a password: use an invitation code, or approve the device yourself.
- With [e-mail](mail.md) set, a person may give an address on their *Security* page. It is optional, only they see it, and it lets them choose a new password by themselves when they forget theirs.
- With OpenID Connect, register `<public_url>/account/login/oidc/callback` as well at the provider. The person is linked by the provider's own identifier when they use the link, so a name given again to somebody else does not open the account.
- A Lantern app shows the same on the console: the account, its devices and its activity, which it can erase (Lantern spec § 5.8). It needs the right `account`, in the presets *Full* and *Child*, not in *Guest*; a device paired before its app asked for it pairs again. A device that signs itself out loses its access on the server at once, whatever its rights.
- The activity holds the devices paired and signed out, the downloads (with their titles), the save backups and the requests, for 30 days. For each download it also keeps the versions and when each was last downloaded, which goes with it. It holds no address. The person can erase it, everybody who shares the account sees the same list, and deleting the account erases it. The administration pages do not show it. When a person agreed to it in an app, they count what that console downloaded and can choose it by that (see *Statistics*). It is a file on your machine (`diary.sqlite3`), and the page tells people so.
- *Download a copy*, on the account's page, gives its person everything the bridge keeps about the account: a ZIP with `account.json` (a versioned document: devices, activity with the versions, messages, requests, the journal's lines about it), the save backups, the app backups, still encrypted, and the last telemetry of its consoles. No password, token or code is in it, nor anybody else's data or an operator's name. It holds the last network address of each device; everybody who shares the account can download it. [What each part holds](account-export.md).

```toml
[account_pages]
enabled = true       # false: /account does not answer
activity_days = 30   # 0 to 90; 0 keeps nothing
```

The access of each account (a hashed password or the provider's identifier) is in `people.json`, with its second factor. Neither file is in the backup: after a restore, give new links.

## RSS feeds

*Settings › RSS feeds* (`[feeds]`, `enabled`, off by default) lets people follow the new games and the answers to their requests in a feed reader, and operators [what needs attention](feeds.md#what-needs-attention): one entry for each problem, which says when it is over. Each feed has a private address, made on *My account*. The page lists everybody's feeds, without their address, and deletes any. [The guide](feeds.md) says who can read one, and what to leave out of the log of a reverse proxy.

## Maintenance

*Health and logs › Maintenance* lets the consoles wait while you work on the server, without stopping the bridge: they are told, keep their library, and go on by themselves afterwards. Choose now or an hour to come, how long, whether it ends by itself, a few words for the players (one text, or one a language) and how long the downloads under way may still go on. The page says how many consoles are downloading, and shows the words as a console does. Meanwhile, and a day before one that is planned, every page of the administration says so at its top, with *30 more minutes* and *End it*. Only administrators begin, change or end one; the others read it.

`lantern-bridge maintenance on|off|status` does the same without the pages. `on` begins now or `--at` an hour, until `--until` an hour or `--for` a length (`90m`, `2h`, `1d`); run again, it changes the maintenance there is. `--text "Back at 11 pm"` is what the consoles show, `--text-in fr="De retour à 23 h"` the same in a language. `status --json` prints JSON of `schema` 1. The bridge follows within two seconds, or is in maintenance when it starts.

- The consoles come back over a minute, and one second more for each ten consoles past 600, so that a big bridge is not asked for everything at once.
- It is kept in `maintenance.sqlite3`, which is not in the backup. Restoring a [complete copy](#complete-copy) ends the one of then; one planned for later still comes. Its start, its end and each change are lines of the journal, with who did it.
- Changing the settings during one neither ends it nor stops the downloads that may still go on.
- The rest is in [the operating guide](operations.md#while-you-work-on-the-server), and for a script or Home Assistant in [the API](api.md#put-the-bridge-in-maintenance).

## The status page

`/status` answers one question for the people who use your bridge: does it work? It opens `/account/status`, a line for each service (the web pages, the access of the consoles, the downloads, the library and each source, the accounts, messages and requests, Atlas, homebrew, the database, the disk…), with its state in words, since when, and the incidents of the last 30 days. By default, whoever signed in to an account sees it, from *My account*. *Settings › Access* opens it to everyone (no account asked, and over `http://` too) or keeps it for the operators:

```toml
status_page = "accounts"   # "everyone", "accounts" or "admins"
```

- It holds no address, path, version, person's name or error text. A source is *Source 1*, *Source 2*, in the order of your settings. The operators read the same page at `/admin/status`, with the names and a link to the details.
- It says what the health checks say, no more: `/healthz`, *Home* and this page never disagree. A service that is turned off is listed as not used, never as down.
- The bridge looks at its services every 30 seconds, whoever reads: a thousand people on the page cost no more than one.
- An incident is what lasted five minutes or more. The time the bridge itself was stopped is one too. What stops during a [maintenance](#maintenance) is none. The page says that one is under way or planned, until when and your words; without an account, only that one is under way. They are kept 90 days in `status.sqlite3` (services, states and times, nothing else), which is not in the backup.
- When the accounts' pages are closed (`[account_pages]` with `enabled = false`), only the operators have it.

## Messages

An account and whoever runs the server write to each other (Lantern spec § 5.9): the person from their Lantern app or `/account/messages`, the administrators from *Messages*. There an administrator reads each conversation, answers, says that there is *Nothing to answer*, or announces something to every account, for a day, a week, a month or as long as it is kept. An account sees its own conversation only; a manager and a read-only operator see none, but *Home*'s count of those that wait.

- **What an administrator sends can be more than a text.** A title, bold words, headings and lists, an image, a priority (*Quiet*: in no count and no alert), how the apps show it (in the list, as a notification, as a banner or on the full screen, these two until a date), and up to three buttons: a game, an update or a homebrew this server offers, a screen of the app, an `https` link, or a question with two to four answers. *Messages* counts the answers and says who gave each; a person can change theirs, from the app or their page, where the buttons for the apps alone are not shown. The text is always sent too, for an app that shows nothing else, and the server names to each app only what it has on. `rich = false` turns all of it off: the form is then a text and its priority. *Send it to me first* gives the message to the account you choose, before the others get it.
- **The editor shows what will be read.** *New message* writes the text as it will look: a toolbar and the usual shortcuts, the text of a page or a document pasted with its bold words, headings and lists, and undo for all of it. Beside it, a console's screen of 1280 × 720 shows the message in each way it can appear, in Pulka or PlayGuard, dark or light, with what is still missing and who cannot read it; what is wrong is said beside its field. The screen follows [measures written down](message-preview.md): the apps do not draw these messages yet. Without scripts, the text takes its marks: `# `, `**…**`, `- `.
- **Drafts, a time, and ten seconds to cancel.** What an operator writes is kept on the bridge as they type, for them alone. *When it leaves* takes a day and a time in the zone of the browser, which the page names; a time the clocks jump over in spring is refused, and one they show twice in autumn is the first. Who receives the message, or which consoles match, is worked out when it leaves. What leaves at once from the editor waits ten seconds first, with *Cancel the sending* on every page. *Messages › To send* lists the drafts, what waits (any administrator can stop it: it becomes their draft) and what did not leave. A bridge that was off at the time sends when it is back, up to an hour late; after that, or when the person has no account any more, it asks, with a warning in *Home*, a `message_missed` line of the journal and a notification. A restart never sends a message twice: the draft and the message have the same identifier.
- **Templates** start a message with a text, buttons and a way to be shown: four come with the bridge, in the language of the page, and *Keep it as a template* adds yours (`message-templates.json`, in the backup).
- **Who saw it, for those who agree.** *Messages sent* lists the announcements and what went to consoles you chose, how many people saw each and what they answered; one opens on who saw it and when, and names eight accounts at most: *See every account* has them all, with a search, filters and pages. *Statistics › Messages* sums up the last twelve weeks. A person agrees in their Lantern app or with *Say which messages I saw* on their page, off until then. Their app then says that the account had the whole message on its screen, and the minute: not the console, nor how long. Somebody who did not agree, or agreed after a message was sent, counts as *not known*, never as *not seen*. To stop erases what was said. `views = false`, or turning the messages off, erases every view and every agreement: people have to agree again.
- **An image is redrawn by the browser** before it is sent (at most 1280 × 720 and 512 KiB, so what a photo says of its place is gone); without scripts, choose a PNG or a JPEG that already fits. The bridge keeps it as long as a message shows it, and only those who have that message can read it.
- **The right to write is given, never gained.** New accounts of the presets *Full* and *Child* have it. *Messages* lists the accounts without it, and gives it to those you tick (a line of the journal for each). It works at once on their page; a device already paired keeps the rights it was paired with, and has to pair again. An invitation made before keeps its rights too.
- A message a person writes is a `message` line of the journal (the account and the device), sent to the address of *Settings › Notifications*, to who chose it in *My notifications* and to MQTT's `event`; the text never is. Several in a row are told once in ten minutes, until somebody answers. An answer to a question is a `message_answered` line, told the same way, without what was answered. What an administrator sends is a `message_sent` line.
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

## App backups

A Lantern app may keep backups of its own data on the server (Lantern spec § 9.5): its settings, what it recorded. The app encrypts them on the console, and the bridge never has the key: it knows which app, which console, when and how large, and nothing more. The person turns it on in their app, and sees and erases what is kept at `/account/app-backups`. *App backups*, in the administration, shows how many each account keeps, their size and the date of the last one.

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

## Telemetry

A console can say things of itself to the server (Lantern spec § 5.10): its system, the games and the homebrew installed, the time played by week, how fast it downloads from here. An app asks its user on the console first, part by part, and sends nothing before they agree. *Consoles* shows what each one said last, and its page the whole of it: the managers and the administrators see it, a read-only operator does not.

- The person sees at `/account/telemetry` what was sent, word for word, and stops there one part, one app or everything. What is stopped is erased at once, and the app has to ask again. The right is `account`, in the presets *Full* and *Child*.
- The bridge asks for several things: to *see* it, to *count* the console with the others, to *choose* by it whom to write to, and to count its games in the *rankings* (all below). A person may agree to one without the others. What an app did not say reads as not known, and what the person kept to themselves as not shared.
- *History* is a choice of its own: for who makes it, the bridge also keeps what changed on the console, by the day it learned of it, and the time played by week beyond the 12 weeks an app sends. It is on the console's page and at `/account/telemetry`, where stopping it erases it. A longer `history_days` waits for the person to agree again; without an end, a silent console is not erased either.
- Turned off, no console is asked and nothing is taken; the histories are erased. What is kept stays hidden from the operators; its owners can erase it, or an administrator erases it all from *Settings › Telemetry*.
- *Download speeds* (`transfers`) hold, over four weeks at most, how many downloads of 200 MB and one minute or more, their usual speed by link and by storage, and what slowed them: never the game nor the day. The device's page and `/account/telemetry` say in one sentence whether anything slows this console, and what helps; [*Activity › Network*](network.md#what-the-consoles-say) puts them together. No history keeps them.
- It is in `telemetry.sqlite3`, for the bridge's user only. It is erased `days` days after a console's last sending, with the device, and with the account. It is in the person's *Download a copy*, never in the logs nor in the bridge's backup.

```toml
[telemetry]
enabled = true                                                 # false: the apps are told nothing of it
sections = ["system", "apps", "homebrew", "play", "transfers"] # what the bridge asks for; one taken out is erased
days = 180                                                     # without news of a console (30 to 366)
messages = true                                                # false: nobody is chosen by it for a message, and no app asks for that
history = true                                                 # false: no history is offered, and those kept are erased
history_days = 365                                             # how long one is kept (90 to 730), 0 for no end
rankings = true                                                # false: no list of the popular games, and those kept are erased
rankings_accounts = 10                                         # how many accounts a game needs to be in one (1 to 1000)
rankings_kinds = ["most-played", "rising", "most-installed", "most-downloaded"]
rankings_without = []                                          # title ids no list shows
```

## Statistics

*Statistics*, in the administration, counts the consoles whose user agreed to be counted, once each however many apps speak for them.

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

## Rankings

The apps can show every account which games are popular on this server: the most played over the last 4 weeks, those on the rise, the most installed and the most downloaded over the same weeks. It is one more agreement (the `rankings` use of the telemetry), and only the people who gave it are counted, once each.

- A list gives an order: no app is told a name, a number of accounts or a time. A game needs 10 accounts to be in one, and a list needs at least 3 games. An account never gets a game its age limit hides.
- *Settings › Rankings* changes the number: 1 (a household), 3 (friends), 5 (a group), 10 (a public server) or any other up to 1000. The lower it is, the easier it gets to guess who plays what, and with 1 or 2 anyone can; the page says so beside each choice.
- The apps tell the number to each person before they agree. Lowering it asks everybody again, and who has not answered is not counted. Raising it asks nobody, and the lists are counted again at once.
- The most downloaded games come from the accounts' activity, for the people who also agreed to the `downloads` use alone: the game, an update or a DLC counts, and nothing more is kept. The list needs 4 whole weeks, so `activity_days` has to be 29 or more. It is counted on a Monday; after an installation or a change it may come later than the others, and the page says when.
- They are counted once a week, so that nobody can follow a person from one day to the next. Who stops, in the app or at `/account/telemetry`, leaves them at the next count.
- *Statistics › Rankings* shows the managers and the administrators the lists as the apps get them, and an administrator removes a game from them there or puts it back.
- It is on by default like the rest of the telemetry, and nothing is counted before people agree. `rankings = false` in `[telemetry]` erases the lists at once.

## Writing to the consoles you choose

*Messages › Write to consoles you choose* takes the same filters, then writes to the accounts of the consoles they find (Lantern spec § 5.9): those on an old system, those without a game.

- Only the consoles whose user agreed to be chosen this way are looked at, which an app asks on the console. Without a filter nobody is chosen. By default, a console not heard of for 30 days is left out. The page says how many it leaves out, and why.
- A console is named only if its user also agreed to be *seen*; the others are a number, there and in *Messages sent*.
- Each account receives the message once, whatever the number of its consoles. The message says that it was chosen by what a console shares, and leads to `/account/telemetry`, where the person stops it; an announcement to everyone still reaches them.
- A message sent before chooses too: who has not seen it, who has not answered, who gave an answer. *Messages sent* has a button for each, with how many accounts it reaches, and the message is still yours to write: a reminder is never sent by itself. *Not seen* is said only of a person who shares their views; anybody else is not known, and not chosen. With another filter, the consoles that may not be named are not looked at, since the two together would say who they are.
- If the consoles are not the same any more when you press *Send*, nothing leaves and the page shows the list again. A message planned for later chooses with the filters again when it leaves. The journal says to how many accounts it went, not how they were chosen.
- *Also those that come later* goes on for 7, 30, 60 or 90 days instead of writing once: the bridge looks at the filters again each time a console sends news, and writes to the accounts that come to match. Before you send, the page says how many accounts receive it at once and how many others could later. An account receives it once at most, even if its console stops matching and matches again. It ends on its day, or when you press *Stop* in *Messages sent*, which also says how many accounts it reached; the journal has a `sending_ended` line. At most 20 go on together. A filter about a message chooses once only.
- *Since then*, in *Messages sent*, says how many of the consoles chosen no longer match the filters, how many still do, and how many are not known (silent since the message, or no longer shared). It does not depend on the views. It says what changed after the message, not that the message did it. With filters that change with time alone, like how long ago a console was heard, it says nothing. For this the filters are kept with the message, without a name, until it is erased, and the person is told so on `/account/telemetry`.
- With [e-mail](mail.md#a-message-to-many) set, *By e-mail too* also sends the text to those of them who chose messages at once by e-mail, those that come later included.
- `messages = false` in `[telemetry]` turns it off, and so does turning the messages or the telemetry off; what was going on then ends for good.

## Message of the day

*Settings › General* (`motd`) sets a short text the Lantern apps show in their catalog. Anyone who reaches the server can read it, without pairing.

## Presentation and logo

*Settings › Presentation* says who provides the server, in what the Lantern apps read before anyone pairs (`about`, Lantern spec § 4.2). The form comes filled in: one of the logos the bridge comes with, the server's name, a short description and, when you read the page over HTTPS, the address of the `/account` page. Only the website is left to you. None of it is published until you press *Publish this presentation*, and what you leave empty never is.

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

## Accounts and rights

An account is what the devices paired with it act as: none of them goes beyond it. A form sets its rights as a preset, or right by right:

| Preset | Rights |
|---|---|
| Full | library, saves, cheats, requests, sync, account, messages, app_backups |
| Child | the same without cheats, and an age limit (12 when the field is left empty) |
| Guest | the library only |
| Custom | the rights ticked; writing cheats and administration from an app (`cheats.write`, `admin`) only for an administrator |

The age limit is a rating cap for the whole account, applied at once to its devices already paired (where a device has a cap of its own, the stricter holds); *Hide what has no rating* hides the unrated. Changing the rights cuts the devices' scopes back with it. *Freeze* keeps the devices paired and answers them as a frozen account until you thaw it. *Delete* removes the account with its devices, invitations, save backups, app backups, requests, sync data and messages, and its AeroFoil login. A manager may do all this, but neither give nor change a scope it may not give: an account holding `admin` or `cheats.write` is for an administrator. When a pairing is approved, or an invitation made, for an account that does not exist yet, the form's preset makes it; an account that exists keeps its own rights.

## Consoles

*Devices* lists the consoles paired with the bridge, and each has a page: its account, its rights, the age limit in force (the stricter of its own and its account's), when it paired and was last used, the short fingerprint of its key, the address and the program it last called from, and how much it asked for and was sent. From there you can give it a name of your own, take rights away (untick a right, or give it an age limit of its own: it never gains more than it was paired with), suspend it, or revoke it. A suspended console stays paired and is answered as a frozen account until you lift the suspension, which a revocation does not allow (it has to pair again). When a pairing waits for approval, its code and the fingerprint of the console's key are shown to compare with the ones the console displays.

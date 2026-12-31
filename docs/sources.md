# The places where your games are

Back to the [README](../README.md). Each place is a source: a `[[sources]]` table in `config.toml`, or *Add a source* on the [administration pages](administration.md). Several at once are merged by SHA-256.

## Folders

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

## The arrival folder

Drop the copies of your own cartridges and games in one folder, and the bridge names them and files them in a folder of the library. It only handles what you put there: it looks for no game and downloads none, opens no archive, and changes nothing inside a file. Off until you add the table:

```toml
[[sources]]
id = "games"
kind = "folder"
path = "/data/games"
writable = true

[inbox]
path = "/data/arrival"
to = "games"                 # the id of a folder source with writable = true
# wait = 120                 # seconds a file stays unchanged before it is taken (30 to 3600)
# template = "{name}/{name} [{app_id}][v{version}].{ext}"
# mode = "auto"              # "ask": show what would be done, and wait for a click
```

The same settings are in *Settings > Games > Arrival folder*, with an example of the names as you type them. *Library > Arrivals* (the administrators, the owner, and the roles that hold *Manage the arrival folder*) shows what waits and why, what was set aside, and what was filed, with *Undo*. With `mode = "ask"` nothing moves before you click there.

The two folders, and the folder of the settings, cannot contain one another. In a container, mount **one parent folder**, both readable and written (`-v /srv/lantern:/data`): with two mounts every file is copied instead of renamed.

- **A file still being copied waits**: one with a temporary name (`.part`, `.tmp`, `.filepart`, `.crdownload`, `~`, hidden) is not touched; another is taken once its size and date stayed unchanged for `wait` seconds. A package that does not hold all its header announces waits an hour.
- **The content is checked.** Each NCA of a NSP or a XCI is named after what it holds, so it is compared with its name, with no key, in the one read that also hashes the file for the library. The compressed contents of a NSZ or a XCZ are checked by `nsz --verify` when the tool is installed and your `prod.keys` are in the folder of the settings (as for conversion); else only the structure of the file is looked at, and `lantern-bridge inbox` says `structure only`. So does a package cut in parts that is compressed, and a `.nup`. Signatures are not checked, and the bridge looks for no key.
- A content that does not match waits until the file stayed unchanged for 15 minutes (a copy may reserve the whole size first), then it is set aside as **damaged or modified**: a dump rebuilt by some tool does not match either. If you know it is good, choose *File it anyway* on the page.
- **The name** comes from the game's sheet, then Atlas, then the package, then the file you dropped. The template takes `{name}`, `{title_id}`, `{app_id}`, `{version}`, `{type}`, `{console}` (`switch1`, `switch2`) and `{ext}`; the file name needs `[{app_id}]`, `[v{version}]` and `.{ext}`. A `.nup` keeps its name; the parts of a cut package move together.
- **What cannot be filed goes to `_a-voir/`** in the arrival folder: not a game package, incomplete, damaged or modified, a game nothing names, a file the library has already, another file of a version it has, or a name already taken. Nothing is deleted or written over. Put the file back at the root of the arrival folder to have it looked at again, or use the page: *Choose the game* for one that names none, *Keep both* or *File under another name* (the new file is called `Name (2) [id][v0].nsp`; a `.nup` keeps its name and stays aside), *Look at it again* or *File it again* for the others.
- **You are told.** In *My notifications*, *Arrivals that are filed* and *Arrivals that are set aside* (the administrators and the owner for the second): one notification for all the files that come together, with the games and why they were set aside. The [webhooks](webhooks.md#the-events) send `inbox.filed`, `inbox.set_aside` and `inbox.undone`, MQTT has its lines of the journal on `event`, and the [API](api.md#the-arrival-folder) lists the arrivals and undoes a filing.
- **Whoever asked for the game is told** when it enters the library, as for any new game. An update or an add-on that arrives alone leaves the request open until the game itself is there.
- Nothing moves during a maintenance. Only one tool should file: leave the organiser and clean-up of Ownfoil off, and have no other tool watch the arrival folder.

```sh
lantern-bridge inbox              # what waits, and what was done with what came
lantern-bridge inbox --dry-run    # what would be done with what is there now; nothing moves
lantern-bridge inbox undo 12      # put filing number 12 back into _a-voir
```

A filing is undone only if the file is still where it was put and unchanged. The moves are written in `inbox.sqlite3` (`schema` 1) before a file is touched, so that a stop in the middle is finished at the next start; it is in the complete copy. The general journal only says which game, never a path or a file name. Whoever asked for a filed game is told as for any game that reaches the library; undoing does not take that back.

## A Tinfoil shop as a source

```toml
[[sources]]
id = "shop"
kind = "tinfoil"
url = "http://nas.lan:8465/"
user = "me"                 # optional; the password is read from this variable, never from the file
password_env = "SHOP_PASSWORD"
```

The bridge reads the shop's JSON index (and the directories it names), then reads each file **once**, in the background and at `remote_rate` megabytes per second (10 by default, `0` for no limit, shared by the shops being hashed at the same time), to compute its SHA-256, and serves the shop's bytes afterwards, ranges included, [kept on its disk](#the-games-of-the-shops-kept-on-the-bridge) once a console asked for them. The first pass therefore moves the whole library through the bridge: **mounting the games read-only in the bridge and using a `folder` source is faster and recommended**. The shop is treated as untrusted: the bridge follows nothing outside its origin, caps what it reads and ignores names that would leave a folder. A file present in a folder and in a shop is one app, served by the folder.

### A shop with a self-signed certificate

A shop on `https://` is read only if its certificate passes the usual check. Otherwise (self-signed, expired, made for another name…) the bridge sends it **nothing, not even the login**, and the *Sources* page shows the fingerprint of its key (SHA-256 of the certificate's public key, the form Lantern uses) with three choices: trust it until the bridge restarts, pin it, or refuse it. Refusing is the default, and every choice can be changed there. The last two are kept with the source, and can be written by hand:

```toml
pin_spki = "<64 hexadecimal digits>"      # accept this key, and only this one
# refuse_spki = "<64 hexadecimal digits>" # or: never accept it, and stop asking
```

With an accepted key, the certificate is compared at the end of each TLS handshake, before a byte of the request is written; another key, even under a recognised certificate, blocks the shop and the bridge asks again. A certificate renewed with the same key stays accepted. Without a decision the usual check applies: it is never turned off for all shops. This applies to `tinfoil`, `ownfoil`, `aerofoil`, `romm` and `lantern` sources; it is a rule of the bridge, outside the Lantern specification (which covers a client and its Lantern server). For a `lantern` source, the link of an invitation may carry the key, which is then pinned.

## An Ownfoil as a source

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

## An AeroFoil as a source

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

- **Saves.** The bridge keeps [each account's game saves](administration.md#game-saves) with or without an AeroFoil;
  with one, it mirrors the plain ones both ways: a backup made
  through Lantern is uploaded (`account` and `device` kinds, as AeroFoil's save types), and one that only
  AeroFoil has (from CyberFoil, say) is brought over, zip archives only. A backup deleted on one side is
  deleted on the other. An encrypted backup stays on the bridge, since AeroFoil keeps plain archives.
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

### An AeroFoil that keeps its index encrypted

If the shop's encryption has to stay on, the bridge can have a key of its own, which AeroFoil then encrypts for:

```sh
lantern-bridge aerofoil-key -o /config/aerofoil-index.pem
```

It writes the private key (readable by you only, never over an existing file) and prints the public key: paste it in AeroFoil under *Settings › Shop › Public key*, keep the encryption on, and name the file in the source:

```toml
index_key_file = "/config/aerofoil-index.pem"
```

**Tinfoil can then no longer read that AeroFoil**: the key is one for the whole shop, and Tinfoil's private key is in the console. Use it only when the bridge (so Lantern clients) is what reads the library. The key is not in the backup of the bridge's settings; keep a copy of the file, as without it the source reads nothing.

## A RomM as a source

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

## An S3, a WebDAV or an SFTP server as a source

Games that stay on a storage, with nothing to mount: S3 and what speaks like it (MinIO, SeaweedFS, Garage, Ceph, Backblaze, R2…), a WebDAV server such as Nextcloud, or an SFTP server. **The bridge never writes there**: it lists and reads. Give it an account that can do no more. **If you can mount it read-only on the bridge's machine, a `folder` source is faster**, and costs no first pass over the network.

```toml
[[sources]]
id = "cloud"
kind = "webdav"                # or "s3", "sftp"
url = "https://cloud.example.org/remote.php/dav/files/me/Games"
user = "me"                    # S3: the access key id
password_env = "CLOUD_PASSWORD" # the password or the S3 secret key: the variable that holds it, never the value
# region = "eu-west-3"          # S3
# key_file = "/config/sftp_key" # SFTP, instead of a password (`password_env` is then its passphrase)
```

The address of an S3 is `https://host[:port]/bucket[/folder]` (path style), of an SFTP server `sftp://host[:port]/folder` (`/~/folder` from the user's own). Folders inside are read too, 16 deep; files whose name starts with a dot are left alone.

**Nothing is downloaded before you say so.** The bridge lists the files and the *Sources* page shows how many there are and their size, with *Read the files* (`read = true` in the file). Reading means downloading each one **once, in full**, to compute its SHA-256: count the whole volume against your line, and against your bill if the storage charges what leaves it. It goes on at `remote_rate` (10 MB/s by default), one file at a time, and each game appears as it is done. After a restart, the files already done are not read again; the one being read starts over. A read cut in the middle is taken up where it was, as long as the bridge keeps running. From then on, what consoles take is [kept on the bridge](#the-games-of-the-shops-kept-on-the-bridge), so that it is downloaded once.

**What tells a file changed.** Its size, its date and, on S3 and WebDAV, its ETag: any of them differing makes the bridge hash it again before it lists it. This is the storage's word, not a proof: a file rewritten with the same size, date and ETag (SFTP has no ETag) would not be seen by the list. So each read asks for the version listed and stops at another one, and every part kept or sent through the cache is compared with the SHA-256 computed from the file: bytes that differ are not passed on. With the cache turned off, only the version is checked.

**What has to be agreed to.** An address of your own network is called only once you allow it on the *Sources* page (`agreed = ["192.168.1.20"]`), and plain `http` works only there. The key of an SFTP server is shown once, to be compared, then trusted (`host_key = "SHA256:…"`), before any password is sent; a key that changes stops the source. A certificate nobody vouches for is handled [as a shop's](#a-shop-with-a-self-signed-certificate).

Package files only: `.nsp`, `.nsz`, `.xci`, `.xcz`, `.nup`. Packages cut in parts, archives and homebrew are listed under *Library › Ignored files*; a file without `[id]` in its name is known by its header, as a shop's. No sheets, saves or cheats come from a storage (Atlas still describes the games). Measured on one machine, SFTP gives about 75 MB/s, whatever the number of consoles; S3 and WebDAV several times more.

## Another Lantern server as a source

The bridge of a relative, your own in another place, or any server that speaks [Lantern](https://lantern.boreale.dev/?utm_source=github&utm_medium=docs):

```toml
[[sources]]
id = "lakeside"
kind = "lantern"
url = "https://games.example.org/"
```

**It is let in as a console is.** Adding the source on the page asks the server at once: the page shows a code, that somebody approves over there for the account of their choice. With the link or the code of an invitation there is nothing to approve. A source written in the file by hand waits for *Ask to be let in* on the *Sources* page. The bridge asks for the right to see the library and no other. The token, and the key every request is signed with, are sealed in `links.json` of the state directory (with `seal.key`): never in the settings, their export, a log or the backup zip, so connect again after restoring one. The [complete copy](operations.md#complete-copy-with-the-accounts-and-the-pairings) holds them. Removing the source gives the access back.

**What the account may do over there is what counts.** An age limit, a hidden game or an account that is suspended have their effect here by the next read. When the access is taken back, its games leave the library at once, those kept on the bridge included. When the server does not answer, its games stay listed and those kept here are still sent. A server that asks for time (`429`, `503` with `Retry-After`, a maintenance) is left alone that long, and consoles are told the same.

**What is read.** The list with its hashes, so a library is shown without reading a single file; what a console takes is compared with the hash before it is kept, and a file that differs is not served any more until it was read whole and found right. When the server gives the hash of each part (see below), a damaged part is found as it arrives and read again; the whole file is still compared with its own hash. *Hash again* reads every file of the source. Changes are followed: the server says when something is new. Its sheets and images fill what no other source of yours says. Four pieces at most are read at a time from one server. Saves, cheats, requests, messages and rankings are not read, and nothing is sent about your people or your consoles: the other server sees one device, your bridge.

**A game goes through one bridge, never two.** A bridge says which of its games come from another Lantern server, and these are not taken from it; it also refuses them to a bridge that asks. Two bridges can therefore read each other, and three in a ring, with no file going round. To have the games of a third server, connect the bridge to it. A bridge does not read itself, and one open to everybody (`public = true`) reads no Lantern server: it would give the games of somebody else to anybody.

**Whose bridge it is.** `friend = true`, or *This bridge is somebody else's* on the page: its games are shown to nobody until you choose who, and it is neither a mirror nor a standby. What your bridge gives to others is chosen on the same page. See [Linked bridges](linked-bridges.md).

**The other bridge of the same person.** `companion = true`, or *When this bridge is down* on its page: this bridge names that one to its consoles, which can then add it without typing anything, and the accounts of one can be copied to the other. See [Linked bridges](linked-bridges.md#when-your-bridge-is-down-go-on-with-the-other-one).

**When it moves.** A bridge whose settings give its address (*Settings › E-mail*, or `public_url` of OpenID Connect) says it to those that read it. The page then offers *Use this address*; the token is sent there only once you accept and the same server answered. An address changed in the file by hand needs a new connection, since a token only goes to the address that gave it.

**As its mirror.** *Serve its files as a mirror*, on its card, or `mirror = "https://…"` in the file: this bridge then gives its consoles what they ask for the most, once somebody accepted it there. See [Mirrors](mirrors.md).

**As its standby.** `copies = "light"` or `"whole"`, chosen in *Sources › Standby*: this bridge leaves sealed copies of itself with that one, which can start it again the day this machine breaks. See [Standby](standby.md).

## Checked as it is downloaded

An app can check a game part by part while it downloads it, know at once which part is wrong, and take the parts of the same file from two servers. For that it needs the SHA-256 of each part, which the bridge gives: the `chunks` of an app or of a homebrew, and `GET /api/lantern/v1/chunks/sha256/{hash of the file}` (Lantern spec, § 22; `lantern-fixed-1`, parts of 4 MiB), for whoever may take the file. A file of 4 MiB or less has none: its own SHA-256 says as much.

- **A new file** gets them from the very read that gives its hash. It is listed with them.
- **The files hashed by an older bridge** are read once more, by the bridge itself, one at a time and the smallest first. After each part the disk rests as long as the read took, nine times as long while a file is being sent, and new files are hashed first. A restart goes on with the next file; only the one being read is begun again.
- **A shop or a [slow folder](#a-slow-folder) is never read for this.** Its files hashed by an older bridge get theirs once the bridge [keeps them whole](#the-games-of-the-shops-kept-on-the-bridge).
- **Announced together.** What was learned is added to the library in one change when nothing is left to read, or once a day while there is, so that the consoles do not read their list again after each file. The address of a file does not change, and a download under way goes on.
- **Where.** In `cache.sqlite3`, whether games are kept or not: about 8 MB for a terabyte of games. It is not in the backup: after a restore, the files are read once more. *Diagnostic* and `/metrics` (`chunk_indexes`, `chunk_indexes_left_bytes`) say how far it is.

## The games of the shops, kept on the bridge

A shop is far and slow, and the bridge is near the consoles: what a console takes from a shop (`tinfoil`, `ownfoil`, `aerofoil`, `romm`, `lantern`) is read there once, kept on the bridge's disk, and sent from there to everybody. The files of a `folder` source are here already and are never copied, unless the folder is [slow](#a-slow-folder).

```toml
[cache]
enabled = true               # false: every download is read at its shop again
gib = 0                      # the most room, in GiB; 0: a fifth of what is free
ahead = true                 # the new updates are read before the consoles ask for them
ahead_from = 1               # what is read ahead is between these two hours, on the
ahead_to = 7                 # clock of the machine; the same one twice: at any time
directory = "/data/games"    # optional, a whole path; the bridge makes `lantern-bridge-cache` in it
```

- **Read once, even by many at the same time.** A game is taken in parts of 4 MiB. Thirty consoles that ask for the same part wait for the same reading, and one that comes later starts on what is already here while the rest arrives. At most 16 parts are read from one shop at once, and a few ahead of each game. An app that only looks at the start of a file (its header) makes nothing be kept.
- **Checked before it is sent.** When the bridge hashes a shop's file, it also works out the SHA-256 of each part. A part that arrives is compared with it before anybody gets it, read again once when it differs, and compared again the first time it is read after a restart. A file hashed before this existed has no such list: its parts are passed on as before, and the whole is checked once it is here. One exception: a part that takes more than ten seconds is given as it arrives, except its end, so that the console does not give up; if it proves wrong, the download is cut there.
- **When the shop's file is not the same any more,** the download stops, and the file is hashed again: the library then lists the new one.
- **When the shop goes away,** a game that is here whole is still served, and one that is here in part goes as far as it can. A shop that does not answer for a game that is not here gives a `502`, not a download that never moves.
- **The room.** `gib`, or a fifth of what is free; whatever it says, a tenth of the disk stays free. Each console that takes a game counts for one, once a day, and that count loses half its weight every two weeks: the games with the lowest count go first, never one being downloaded. A game asked for less than all those that are kept, or larger than the room, is passed on without being kept. A game that left the library goes a day later.
- **What cannot be kept is still read once** by those that take it together: a game larger than the room, a full disk, the cache turned off. They share the parts in memory (32 at most, for all the games); a console alone gets its bytes straight from the shop.
- **What is here never waits.** Waiting for a shop, or for room to be made, happens apart from what sends the kept games and answers everything else, however many consoles wait.
- **Read ahead: the pinned games.** A game pinned on its page in the library is read before anybody asks (the game, its newest update and its add-ons) and never makes room. The pins are in `pinned-games.json` (0600, `schema` 1), and in the backup. After a restart, nothing makes room before the bridge knows again what is pinned.
- **Read ahead: the new updates.** An update is read when three consoles or more should ask for it: those that say they have the game in an older version (telemetry, for the people who agreed to be counted), or those that took the game itself lately. It is worth as many consoles, a number that halves every two weeks after the update came, and it takes the place only of games asked for less.
- **At night, slowly, and after everybody.** What is read ahead is read between `ahead_from` and `ahead_to`, two parts at a time from a shop, at `remote_rate`, and only while no console waits for that shop. *Read them now* does not wait for the hours. A shop that fails is left alone for a quarter of an hour. What has arrived is kept through a restart, and the rest goes on.
- **On the disk.** One file for each game, named by its SHA-256, in `cache/` of the state folder or in the folder you give; what is known of them is in `cache.sqlite3` (0600, `schema` 1), beside the settings. Any of it can be lost: it is read again. Turning the cache off, or choosing another folder, deletes the files. None of it is in the backup.

### A slow folder

A folder on a NAS over a slow network (Wi-Fi, a VPN, another site) is as far as a shop. Say so, and its games go through the bridge's own disk like a shop's: read there once, served while the NAS is off, pinned, read ahead.

```toml
[[sources]]
id = "nas"
kind = "folder"
path = "/mnt/nas/switch"
slow = true
```

Or *This folder is slow* on the Sources page. The same file in a fast folder is still served from there, and one in a slow folder before a shop's. The state folder, or `directory`, has to be on a disk of the bridge's own machine for this to help. A folder has no list of the SHA-256 of its parts: they are passed on as they are, and the whole is checked once it is here. Turned back to fast, its files are served from it again, and what was kept of them goes a day later.

The list of what is kept, with why each is and what is still to come, is on *Library › Kept games*, and in the [API](api.md) (`/cache`). The state of the whole is there and on *Home*, in `/healthz` (a `cache` warning when nothing can be kept) and in `/metrics` (`lantern_bridge_kept_*`). *Activity › Network* says how much of what is sent came from there, and what was [read again](network.md) for want of room.

## Slow or unstable shops

Each shop is read in a thread of its own: a shop that is slow, or never answers, does not hold back the folders, the other shops or the pages, nor the hashing of another shop's files (a pass waits five seconds for the shops it starts and takes what they found at the next one). A read that fails makes the source *degraded*; three failures in a row make it *down* (`source_down`, the alerts). A failed shop is read again after 30 seconds, then 1, 2, 4 minutes… up to 30, each wait stretched or shrunk by a fifth at random, and a shop that answers but takes more than 15 seconds is degraded too. The Sources page, `/healthz` (a warning), `/metrics` (`source_degraded`, `source_read_seconds`) and MQTT (`degraded`, `latency` of each source) show it; the journal gets `source_degraded` and `source_recovered`, and no alert is sent for a degraded source.

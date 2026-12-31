# The API of the bridge

For a script, an automation or another tool. It is the bridge's own, under
`/api/bridge/v1`, beside the Lantern protocol the consoles speak
(`/api/lantern`). Today it reads the state of the bridge, the library, the
journal and the statistics, gives the events as they happen,
[acts on the library](#act-on-the-library), [changes the sheets of games](#change-the-sheets), [manages the accounts, the
consoles, the game requests and the messages](#manage-the-people), and
[changes the settings and makes backups](#change-the-settings). The form of `v1` may still change until a release holds it.

## Turn it on

It is off by default, and its address then answers `404`. The owner turns it
on in *Settings › API*, which writes this in `config.toml`:

```toml
[api]
enabled = true
lan_only = true       # false: also from outside, over HTTPS only
member_rights = []    # what the holders of accounts may give to tokens of their own
```

With `lan_only`, it answers where the administration pages may: the local
network or `admin_allow`, under the names of `admin_hosts`. Behind a reverse
proxy, name it in `trusted_proxies`, as for the pages: the bridge then knows
the address of the caller, and that it came over HTTPS.

## Make a token

On the pages: *Settings › API*, then *Create a token* (the owner). Give it a
name, what it may do (*Read only*, *Automation*, or *Custom*, right by right,
each with what it opens) and a lifetime. A right that can do harm (deleting
files, managing the accounts, letting consoles in, the messages, changing the
settings, opening games to younger people) and a token without an end are asked twice. The token is then shown, that once: copy it
before you leave the page. The list says what each token opens, who made it,
when and from where it was last used and when it ends; an administrator can
revoke any of them, those of the accounts included. The home page tells the
owner and the administrators a week before a token of the bridge ends.

In a terminal:

```sh
lantern-bridge token create "Status screen"                      # the template read, 90 days
lantern-bridge token create "Nightly job" --template automation --days 365
lantern-bridge token create "Shelf" --right library.read --days 30
lantern-bridge token create "Home" --from 192.168.1.20 --days 365 # taken from that address only
lantern-bridge token list
lantern-bridge token narrow t_0123456789abcdef --from 192.168.1.20 --drop sources.scan
lantern-bridge token revoke t_0123456789abcdef
```

The command prints the token (`lbr_…`) once, alone on the standard output. The bridge
keeps only its SHA-256, in `api-tokens.sqlite3`, which is not in the backup:
after a restore on another machine, make new ones. `--days` takes 30, 90, 365
or `never`. Revoking works at once, and both are lines of the journal.

To replace a token before it ends, or once it was seen by somebody: make another
with the same rights, give it to the script, then revoke the first. Both work
in between. `GET /token` says when the one in use ends.

## Limit a token to some addresses

A token may carry a list of addresses and networks (`192.168.1.20`,
`192.168.1.0/24`, `fd00::/8`, sixteen at most): *Allowed addresses* in the form,
`--from` in a terminal. Without one, it is taken from wherever the API answers.
A list only narrows that: `lan_only` and HTTPS still apply. From any other
address the answer is `403`, `forbidden`. The address is the one the bridge
sees: behind a reverse proxy that `trusted_proxies` does not name, that is the
proxy's. The card of the token shows the address it was last used from.

## Limit a token to some sources or accounts

A token of the bridge may be limited to some sources, to some accounts, or
both: *Limit to some sources or accounts* in the form, `--source` and
`--only-account` in a terminal (repeated). Nothing ticked, nothing is limited. A
member's token is limited to its account already.

- **Sources.** The library, its sheets, files, issues, ignored files, tasks and
  what is kept read as if the other sources did not exist: a game held only
  elsewhere answers `404`, a copy elsewhere is no duplicate, and reading "every
  source" reads those of the token. The text of a sheet is the game's, whichever
  source gave it; homebrew is closed. Accounts are not concerned.
- **Accounts.** The accounts, their consoles, invitations, requests and messages
  are those of the list: another one answers `404` or `not_found`, and no list
  nor total counts it. It creates no account, writes to nobody else (nor to
  everyone), and sees the consoles that wait for nobody. The library is not
  concerned. An account that is deleted leaves the token limited: another one
  made later under the same name does not come in.

Whatever speaks of the whole bridge at once is closed to a limited token (`403`):
the status, the traffic, the events, the journal, the statistics, the arrival
folder, the waiting line, the settings, the backups, the webhooks, the mirrors
and the maintenance.
The card of the token says which of its rights open nothing for that reason.
An address added to the API is closed to limited tokens until it says that it
keeps to them. `GET /token` gives `sources` and `accounts`.

## The card of a token, and narrowing it

On the pages, the name of a token opens its card: its rights, its limits,
its last use, its latest lines in the journal, and *Revoke*. There, or with
`token narrow`, a token loses rights, or is limited to fewer addresses, sources
or accounts, at once and with the same secret. It never gains any: for more, make another one.

The journal keeps what was refused to a token that is good: one line a day for a
right it lacks, one for an address it is not taken from, and one for what its
limits keep closed.

## Rights

A token has one right for each kind of action, and nothing is ticked until you
tick it: give it what its script does, and no more.

| Template | Rights |
| --- | --- |
| `read` | `status.read`, `library.read`, `requests.read` |
| `automation` | the same, and `sources.scan` |

| Right | Opens |
| --- | --- |
| `status.read` | how the bridge is, its tasks, backups and mirrors |
| `sources.scan` | reading the sources again, trying one, looking for homebrew releases |
| `sources.hash` | hashing files again |
| `mirrors.run` | pausing a mirror, resuming it, having it copy again |
| `maintenance.write` | planning, changing and ending a maintenance |
| `journal.read`, `statistics.read` | the journal; the statistics |
| `library.read` | the games and what comes or goes |
| `library.match` | saying which game an ignored file is |
| `library.convert` | converting files, and stopping a conversion |
| `library.pin` | pinning a game |
| `homebrew.write` | following repositories, offering homebrew |
| `sheets.write` | writing the sheets of games |
| `sheets.age` | with `sheets.write`, [opening a game to younger people](#change-the-sheets) |
| `files.delete` | erasing game files |
| `inbox.read` | [the arrival folder](#the-arrival-folder): what waits, what was filed or set aside |
| `inbox.undo` | undoing a filing |
| `people.read` | the accounts, consoles, pairings and invitations |
| `accounts.write` | creating and changing accounts |
| `people.delete` | deleting accounts |
| `devices.write` | changing consoles, signing them out |
| `pairings.approve` | letting a console that waits in, or refusing it |
| `invitations.write` | making and ending invitations |
| `queue.write` | arranging the waiting line |
| `requests.read`, `requests.answer` | the game requests; answering them |
| `messages.read`, `messages.send` | the messages; writing |
| `settings.read`, `settings.write` | the settings; changing them |
| `backup.run` | making a backup |
| `webhooks.run` | testing a webhook, sending a call again, pausing and resuming it |

A member's token may also hold `requests.ask`, and no token of the bridge does.

A bridge that had tokens before these rights takes them over when it starts:
each keeps exactly what it could do, under the new names (`status.run` became
`sources.scan`, `sources.hash` and `mirrors.run`, for example). `GET /token`
says what one holds now.

## Tokens of members

A member is the holder of an account. They have no token unless
`member_rights` names what theirs may do: `library.read`, `requests.read`,
`requests.ask`, and nothing else is possible (*What the tokens of the
accounts may do*, in *Settings › API*). Each person then makes and revokes
their own on the *Security* page of `/account`, ten in an hour at most;
`lantern-bridge token create "My script" --account lea --right library.read`
makes one for the account `lea` from a terminal.

Such a token never does more than the account itself, nor more than
`member_rights`; both are looked at on every request, so taking a right away
from either takes it from the token. It always has an end, and an account has
five at most. It stops while the account is frozen or `member_rights` is
empty, and it is erased with the account.

## Call it

```sh
curl -H "Authorization: Bearer $TOKEN" http://bridge.lan:8080/api/bridge/v1/status
```

| Address | Right | What it gives |
| --- | --- | --- |
| `GET /status` | `status.read` | health, what the library offers, hashing still to do, a newer release |
| `GET /events` | by event | [what happens, as it happens](#follow-what-happens) |
| `GET /token` | any token | what this token may do now, and when it ends |
| `GET /library/titles` | `library.read` | the titles by name; narrow with `q`, `type` (`base`, `update`, `dlc`), `genre`, `console` (`switch1`, `switch2`), `source`, `state` (`pending`, `hashed`, `check`, `unmirrored`), `sheet` ([by what its sheet holds](#change-the-sheets)); not `source`, `state` nor `sheet` for a member |
| `GET /library/titles/{id}` | `library.read` | a title and its files |
| `GET /library/titles/{id}/sheet` | `library.read` | [its sheet](#change-the-sheets): what was written by hand, what the sources say, what is missing |
| `GET /library/arrivals` | `library.read` | the versions by the date they came, the last first; `since` |
| `GET /library/homebrew` | `library.read` | the homebrew the bridge follows |
| `GET /library/issues` | `library.read` | doubles, an add-on without its game, a name that says another game |
| `GET /library/ignored` | `library.read` | the files left out, and why |
| `GET /sources` | `status.read` | how each source is, and what it holds |
| `GET /mirrors`, `GET /mirrors/{id}` | `status.read` | the [mirrors](mirrors.md) and how each does: `state`, `load`, `rate`, `line`, its copies, its networks, whether it takes the [passes](mirrors.md#while-your-bridge-is-down); never its address. The list also says what `library` they hold: the games on no mirror (`alone`), which `GET /library/titles?state=unmirrored` names |
| `GET /queue` | `status.read` | the [waiting line](queue.md): whether it is open, how many download and wait, and about how long; it names nobody |
| `GET /queue/places`, `GET /queue/ranks` | `people.read` | who has a turn and who waits, in their order; who always goes first or last |
| `GET /cache` | `status.read` | the games kept from the shops and the slow folders: the room they take, what is still to be read ahead |
| `GET /cache/files` | `library.read` | each file that is kept or is to be, and why |
| `GET /traffic` | `status.read` | what goes out now and day by day, all machines together; `days`, 90 at most |
| `GET /tasks`, `GET /tasks/{id}` | `status.read` | the conversions, and how far they are |
| `GET /journal` | `journal.read` | what happened, the last first; narrow with `family`, `kind`, `subject`, `since`, `until` |
| `GET /statistics` | `statistics.read` | the consoles added up, on one `day` |
| `GET /statistics/days` | `statistics.read` | the same totals day by day; `days`, 400 at most |
| `GET /library/homebrew/repositories` | `library.read` | the repositories of GitHub the bridge follows, and how each is |
| `GET /library/homebrew/sources` | `library.read` | the sources of homebrew, Bivouac first, and how each is |
| `GET /library/homebrew/sources/{source}/homebrew` | `library.read` | what a source lists: level, gravest risk, consoles, whether it is offered here |
| `GET /accounts`, `GET /accounts/{name}` | `people.read` | the accounts: rights, age limit, consoles; `q`, `state` |
| `GET /devices`, `GET /devices/{id}` | `people.read` | the consoles that are paired; `q`, `account`, `state`, `idle_since` |
| `GET /pairings` | `people.read` | the consoles that wait to be let in |
| `GET /invitations` | `people.read` | the invitations that still work; `account` |
| `GET /requests` | `requests.read` | the games people ask for, the last first; `status`, `account`, `since` |
| `GET /messages` | `messages.read` | the messages and the announcements, the newest first; `account`, `from`, `since` |
| `GET /messages/{id}/recipients` | `messages.read` | whom a message of the server was sent to, who saw it, who answered what |
| `GET /conversations` | `messages.read` | the accounts that wrote or were written to; `waiting` |
| `GET /settings` | `settings.read` | [the settings](#change-the-settings), by topic |
| `GET /backup` | `status.read` | the backups kept on the bridge's machine: the last one, how many, whether one is being made |
| `GET /openapi.json` | none | this API in OpenAPI 3.1, also in [`openapi.json`](openapi.json) |

- A token goes in the `Authorization` header only, never in an address. No
  cookie is read, and no page of another site can call it (no CORS).
- Every document carries `schema`. Skip the fields you do not know. A field
  with nothing to say is absent.
- A filter the address does not know is refused, and so is one given twice: a
  misspelt one would answer with everything.
- An answer has an `ETag`: send it back in `If-None-Match`, and what did not
  change answers `304`.
- An error is an `application/problem+json`, whose `code` is the field to test:

| Status | `code` | Why |
| --- | --- | --- |
| 400 | `bad_request` | a filter, a date, a cursor or a field the address does not know, or a `confirm` that is not the right one |
| 401 | `unauthorized` | no token, or one that is wrong, expired or revoked |
| 403 | `forbidden` | the token lacks the right, is not taken from this address, is limited, or the caller is not on the local network |
| 403 | `https_required` | from outside, without HTTPS |
| 403 | `account_frozen` | the account of a member's token is frozen |
| 403 | `protected` | only an administrator may change this account, or give this right, on the pages |
| 403 | `read_only` | the settings do not open this folder to changes |
| 404 | `not_found` | no such address, or nothing of that id for this token |
| 409 | `conflict` | what is there now does not allow it; `detail` says why |
| 409 | `to_confirm` | a change of the settings erases something that `confirm` does not name |
| 409 | `turned_off` | the settings turn the requests or the messages off |
| 409 | `not_accepted` | nobody accepted this mirror, or its address changed since |
| 409 | `not_ready` | nothing can be converted now: no tool, no keys, or 50 conversions already waiting |
| 410 | `gone` | the `Last-Event-ID` of a stream is too old: events may be missing |
| 408 | `too_slow` | the body of a request did not come within 15 seconds (60 for an image) |
| 413 | `too_large` | the body of a request is over 64 KiB, or an image over 8 MiB |
| 429 | `slow_down` | one of [the limits](#how-much-it-may-be-asked), too many streams, a source that is already being tried, or a backup less than ten minutes after the last; `Retry-After` says when to come back |
| 500 | `not_done` | the disk or the settings refused the change |
| 503 | `unavailable` | the bridge has too much to do (`Retry-After`); the file of the tokens or of the events cannot be read, or a newer bridge wrote it; or the settings were changed at that moment |

## With Home Assistant, n8n and RomM

*Settings › Connections › Recipes* gives what to paste, with the address of
your bridge in it, to act from a program you already have. Each was tried with
the real program: Home Assistant 2026.12.4, n8n 3.7.8 and RomM 5.5.2. Make one
token for each, with these rights and no other:

| Recipe | What it does | Rights of its token |
| --- | --- | --- |
| Home Assistant | reads the sources again, shows the games asked for and answers the oldest | `sources.scan`, `requests.read`, `requests.answer` |
| n8n | a form that lists the games asked for and answers one | `requests.read`, `requests.answer` |
| RomM | reads the RomM source as soon as a scan of RomM has ended | `sources.scan` |

- **RomM sends no token.** Its webhook has no header of its own, and its Apprise
  channel drops the ones written in an address. Its call therefore goes to Home
  Assistant (or to a webhook of n8n), which holds the token and calls the bridge.
  The id of that webhook is its only secret: take a long random one.
- **A scan of RomM that nobody started** (scheduled, or its watcher) tells the
  administrators only when it found something new or failed. A game removed is
  seen at the bridge's own next reading.
- **An answer to a request is final**, and who asked is told.

## How much it may be asked

| Limit | For | `RateLimit` name |
| --- | --- | --- |
| 120 requests a minute | a token | `token` |
| 10 a minute | a token, for what is heavy: a group, invitations, answers to requests, hashing a source or a list of files again, trying a source, having a mirror copy everything again, changing the settings or the repositories followed, planning a maintenance | `heavy` |
| 240 a minute | all the tokens of an account together | `account` |
| 600 a minute | an address, whatever its tokens | `address` |
| 10 wrong tokens in 5 minutes | an address; a good token still passes, and the journal has a line for it, once a day | |
| 4 requests at work at once | a token | |
| 16 requests at work at once | the whole API | |

- **An answer says what is left**, in the two fields of the
  [IETF's draft](https://datatracker.ietf.org/doc/draft-ietf-httpapi-ratelimit-headers/):
  `q` is the limit and `w` its seconds, then `a` is what is left and `w` the
  seconds before there is more.

  ```
  RateLimit-Policy: "token";q=120;w=60, "address";q=600;w=60
  RateLimit: "token";a=113;w=48, "address";a=593;w=48
  ```

- **Over a limit**, the answer is a `429`, whose `Retry-After` says when to come
  back. What is refused is not counted.
- **Requests sent together wait for their turn**, ten seconds at most, then
  `429` or `503`. So a script that asks for a hundred things at once takes
  nothing from the consoles.
- **The consoles are not counted here**: they do not use this API. However many
  there are, these limits stay the same, and there is no setting for them. To
  act on many, use [the groups](#manage-the-people): 500 accounts or consoles
  in one request.
- An IPv6 address counts with its whole network (`/64`). Behind a reverse
  proxy, name it in `trusted_proxies`, or everybody has the proxy's address.
- `GET /openapi.json`, which takes no token, is given 30 times a minute to an
  address.

## Read a long list

A list comes by pages of 100 lines, or `page_size` up to 500. `total` counts
them all; `next`, absent on the last page, goes back as `cursor`:

```sh
curl -H "Authorization: Bearer $TOKEN" "$BRIDGE/library/titles?type=update&page_size=500"
curl -H "Authorization: Bearer $TOKEN" "$BRIDGE/library/titles?type=update&page_size=500&cursor=$NEXT"
```

A cursor lasts an hour, and serves the same list, with the same filters, for
the same reader. To follow what is new, ask `/library/arrivals` or `/journal`
again with `since`.

The library is as it was two minutes ago at most; a file renamed, deleted or
hashed again in the pages or by a token shows at once.

## Act on the library

| Address | Right | What it does |
| --- | --- | --- |
| `POST /sources/read` | `sources.scan` | reads every source again now |
| `POST /sources/{id}/read` | `sources.scan` | reads one again |
| `POST /sources/{id}/test` | `sources.scan` | tries whether a source can be read, and says what is wrong in a word |
| `POST /sources/{id}/rehash` | `sources.hash` | hashes every file of a source again; `confirm`: the id of the source |
| `POST /library/rehash` | `sources.hash` | hashes files again, first in line: `titles`, `files`, 500 in all; `dry_run` |
| `POST /library/files/{id}/convert` | `library.convert` | compresses a file, or decompresses it: `level` (3 to 22), `mode` (`solid`, `block`), `delete_original` |
| `POST /tasks/{id}/cancel` | `library.convert` | stops a conversion |
| `DELETE /library/files/{id}` | `files.delete` | deletes a file from the disk, for good; `?confirm=`: its name |
| `PUT /library/files/{id}/game` | `library.match` | says which game an ignored file is: `kind`, `game`, `version`, `dlc`, and the `size` it was listed with |
| `DELETE /library/files/{id}/game` | `library.match` | forgets it |
| `PUT /library/homebrew/repositories/{owner}/{name}` | `homebrew.write` | follows a repository of GitHub: `asset`, `kind`, `prerelease` |
| `DELETE /library/homebrew/repositories/{owner}/{name}` | `homebrew.write` | stops following it |
| `PUT /library/homebrew/sources/{source}/homebrew/{homebrew}` | `homebrew.write` | offers a homebrew of a source to the consoles; `accept`: the grave risks somebody read, `brick` or `security`, else 409 |
| `DELETE /library/homebrew/sources/{source}/homebrew/{homebrew}` | `homebrew.write` | stops offering it |
| `POST /library/homebrew/check` | `sources.scan` | asks GitHub again for the last releases, and reads the sources of homebrew again |
| `PUT /cache/pins/{title_id}` | `library.pin` | pins a game of a shop or of a slow folder: it always stays on the bridge |
| `DELETE /cache/pins/{title_id}` | `library.pin` | unpins it |
| `POST /cache/read` | `sources.scan` | reads what is pinned or new and not here yet, without waiting for the night |

```sh
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"titles": ["0100ABCD00020000"], "dry_run": true}' "$BRIDGE/library/rehash"
```

- **The rules are the pages'.** A file is deleted or converted only in a folder
  the settings open to changes (`writable = true`), never through a link, and
  never over a file of the same name. A token can do no more than an
  administrator there.
- **What a page asks to confirm, say again** in `confirm`: the name of the
  file, or the id of the source. Files to hash again leave the library until
  that is done, which takes hours for a big source.
- **`delete_original` deletes a file**: it asks for `files.delete` as well as
  `library.convert`.
- **Several files at once**: `/library/rehash` gives the result of each line,
  `queued` or `not_found`, and one that is not found stops none of the others.
  With `dry_run`, it says the same and does nothing.
- **What goes on after the answer** is a `202`. That of a conversion is its
  task, with its address in `Location`: read it again, or follow `task` in
  [the stream](#follow-what-happens). One runs at a time.
- **Asking again is safe.** The same conversion is the same task while it waits
  or runs, and a `409` once its result is there. A source asked for again within
  ten seconds is read once. The game of a file or a repository given again the
  same way changes nothing. What is already deleted answers `404`.
- **The journal** has a line for each, with `API: ` and the name of the token
  as its author, as it has for the pages. Trying a source leaves none.
- Following a repository, or no longer, changes the settings: the streams of
  events start again, as after any change of the settings.

No member's token opens any of these.

## Change the sheets

What [the page](administration.md#changing-the-sheet-of-a-game) does. A token needs `sheets.write` to write; no member's token opens these.
Writing or removing an age rating so that the game opens to younger people also
needs `sheets.age` (`403` without it): a lower age, a rating removed, or a first
rating under 18 for a game that had none, which a limit that hides unrated games
kept out.

| Address | Right | What it does |
| --- | --- | --- |
| `GET /library/titles/{id}/sheet` | `library.read` | the sheet: `mine` (written by hand), `sources` (what they say without it), `origin` of each field shown, `images`, `missing` |
| `PATCH /library/titles/{id}/sheet` | `sheets.write` | writes `name`, `summary`, `description`, `developer`, `publisher`, `release`, `genres`, `tags`, `languages`, `players`, `ratings` |
| `DELETE /library/titles/{id}/sheet` | `sheets.write` | leaves the whole sheet to the sources again, images included |
| `PUT /library/titles/{id}/sheet/images/{kind}` | `sheets.write` | puts the `icon` or the `banner`; the body is the image |
| `POST /library/titles/{id}/sheet/images/screenshots` | `sheets.write` | adds one screenshot, 8 at most; the body is the image |
| `DELETE /library/titles/{id}/sheet/images/{kind}` | `sheets.write` | removes the `icon`, the `banner` or all the `screenshots` put by hand |
| `DELETE /library/titles/{id}/sheet/images/screenshots/{file}` | `sheets.write` | removes one, by the `file` the sheet lists |

```sh
curl -X PATCH -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "Moss Garden", "genres": ["puzzle"], "players": {"min": 1, "max": 4}}' \
  "$BRIDGE/library/titles/0100ABCD00020000/sheet"
curl -X PUT -H "Authorization: Bearer $TOKEN" --data-binary @icon.png \
  "$BRIDGE/library/titles/0100ABCD00020000/sheet/images/icon"
```

- **Only what is given changes.** `null`, or an empty text or list, leaves that
  field to the sources again. `release` is a day (`2026-12-24`), `ratings` one
  rating (`PEGI:12`, `ESRB:E10+`…), `players` a `min` and a `max`.
- **A lower age rating than the sources' is said twice**: give it again in
  `confirm`, or the answer is `409`, `to_confirm`, and nothing of the request is
  kept.
- **An image is judged by its bytes**: a PNG, a JPEG or a GIF, 8 MiB and 4096
  pixels a side at most (`413`, `400`), 512 MiB for all of them together (`409`).
  It comes within 60 seconds.
- Each write answers with the sheet, and `changed` names what it changed: asked
  twice, it is empty. The journal has a line with `API: ` and the name of the token.

**To find what to complete**, `GET /library/titles?sheet=incomplete`: the games
that lack an icon, screenshots, a description, a publisher, a release date, a
genre or an age rating. `sheet=edited` lists those with something written by
hand, and `no_icon`, `no_banner`, `no_screenshots`, `no_description`,
`no_publisher`, `no_release`, `no_genres`, `no_age` those that lack that one. A
game none of whose files is offered yet has no sheet, and none of these lists it.

## Put the bridge in maintenance

| Address | Right | What it does |
| --- | --- | --- |
| `GET /maintenance` | `status.read` | the maintenance planned or under way: `state` (`none`, `planned`, `active`), `start`, `end`, and how many `downloads` go on |
| `PUT /maintenance` | `maintenance.write` | puts the bridge in maintenance, now or at `start`, or changes the one there is: `end` or `minutes`, `resume`, `grace_minutes`, `text`, `warn_minutes` |
| `DELETE /maintenance` | `maintenance.write` | ends it, or calls off the one planned |

```sh
curl -X PUT -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"minutes": 120, "text": {"en": "A larger disk.", "fr": "Un disque plus grand."}}' "$BRIDGE/maintenance"
```

- **The consoles wait, this API does not**: the script that began the
  maintenance can end it. `downloads` at 0 says that nothing is read any more.
- **It is over by itself** at its end (`"resume": false`: only when somebody
  ends it), and after 24 hours without one.
- **A `PUT` gives it whole**: what is left out takes its usual value. A
  `DELETE` with none under way changes nothing.
- **`warn_minutes`** says how long before the start the people who chose to hear
  of it are told: 1440, a day, when it is left out, and `null` for never.
- What the consoles and the alerts do meanwhile is in
  [the operating guide](operations.md#while-you-work-on-the-server).

No member's token changes it.

## Act on the mirrors

| Address | Right | What it does |
| --- | --- | --- |
| `POST /mirrors/{id}/pause` | `mirrors.run` | sends no more console there; it keeps its copies |
| `POST /mirrors/{id}/resume` | `mirrors.run` | sends consoles there again |
| `POST /mirrors/{id}/copy-again` | `mirrors.run` | has it erase its copies and take them again; also how one that is `wrong` is taken back |

A mirror is accepted, or refused, on its page only: whoever does it reads its address there. Before that, or when its address changed since, these answer 409, `not_accepted`.

## Manage the people

| Address | Right | What it does |
| --- | --- | --- |
| `POST /accounts` | `accounts.write` | creates an account: `name`, then a `preset` (`full`, `child`, `guest`) or `scopes`; `rating_cap`, `state` |
| `PATCH /accounts/{name}` | `accounts.write` | changes its `scopes`, its `rating_cap`, or its `state` (`active`, `frozen`); with `frozen`, a `suspension` |
| `POST /accounts/group` | `accounts.write` | `freeze`, `thaw` or `scopes` (`add`, `remove`) on 500 accounts; `dry_run` |
| `DELETE /accounts/{name}` | `people.delete` | deletes an account and everything kept of it, for good; `?confirm=`: its name |
| `PATCH /devices/{id}` | `devices.write` | changes the `name` of a console, its `scopes` (fewer only), its `rating_cap`, or its `state` (`active`, `suspended`); with `suspended`, a `suspension` |
| `POST /devices/group` | `devices.write` | `suspend`, `resume`, `revoke` or `scopes` (`remove`) on 500 consoles; `dry_run` |
| `DELETE /devices/{id}` | `devices.write` | signs a console out |
| `POST /pairings/{id}/approve` | `pairings.approve` | lets a console in: `account`, and the `code` it shows; `scopes`, `rating_cap` |
| `POST /pairings/{id}/refuse` | `pairings.approve` | refuses it |
| `POST /invitations` | `invitations.write` | an invitation for each of 200 accounts: `devices`, `days`, `note`; `dry_run` |
| `DELETE /invitations/{id}` | `invitations.write` | ends an invitation |
| `POST /requests` | `requests.ask`, a member's | asks for a game: `title_id` |
| `DELETE /requests/{id}` | `requests.ask`, a member's | withdraws one of its account |
| `POST /requests/answers` | `requests.answer` | answers 1,000 requests: `done`, or `declined` with a `reason`; `dry_run` |
| `POST /messages` | `messages.send` | writes to an `account`, or to `everyone`: `client_id`, `body` |
| `POST /conversations/{account}/settle` | `messages.send` | says that nothing is left to answer, `up_to` a message |

A `suspension` is `{"reason", "language", "until", "messages"}`, all optional: the text the person suspended reads (512 bytes), its language, when it ends by itself (`2027-01-07T18:00:00Z`), and whether their messages stay open (they do unless `false`). It replaces what was said before. A sheet gives it back while it holds, and `state` is `active` again once `until` has passed. The group operations take none.

```sh
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"do": "freeze", "accounts": ["mia", "tom"], "dry_run": true}' "$BRIDGE/accounts/group"
```

- **A token goes no further than a manager of the pages.** It gives neither
  `admin` nor `cheats.write`, and changes nothing of an account that holds one,
  its consoles and invitations included: `protected`. `GET /accounts` says
  which they are.
- **A group gives the result of each line**, and one that is not found stops
  none of the others. With `dry_run`, it says the same and does nothing.
- **Deleting an account has a right of its own**, `people.delete`, which the
  owner gives under the check the pages ask for that gesture. One account at a
  time, its name said again in `confirm`.
- **A code lets somebody in.** A console that waits is listed without its code,
  and approving it takes the one on its screen. The code of an invitation is in
  the answer that makes it, that once: keep it as a secret. Asking again makes
  another invitation.
- **A console gets no right back** by the API, nor by the pages: that takes a
  new pairing.
- **A message is sent once.** Draw a `client_id` (16 to 64 letters, digits,
  `-` or `_`) for each: the same one with the same text answers `200` and sends
  nothing, and with another text `409`.
- **An answer to a request is final**, and who asked is told. A game that comes
  to the library answers its requests by itself.
- **The journal** has the same lines as for the pages, with `API: ` and the
  name of the token as their author. Settling a conversation leaves none.
- The accounts and the consoles carry no date of change: to follow them, listen
  to `account` and `device` in [the stream](#follow-what-happens).

**What stays on the pages.** How a person signs in to their own pages (the first
link, the password, the second factor, the passkeys) and their address for the
e-mails are neither changed nor told here: the pages ask who does it for a
password or a code again, which a script cannot give. An account that is
`protected` is changed there, by an administrator. So are the messages that are
more than a text: a picture, a question, a template, a date to leave at, and
the consoles chosen by what they say of themselves.

## The waiting line

[How it works](queue.md). A place has the `id` that `GET /queue/places` gives it.

| Address | Right | What it does |
| --- | --- | --- |
| `POST /queue/places/{id}/pass` | `queue.write` | gives a place a fast pass, this time; none is taken from those of its account |
| `POST /queue/places/{id}/move` | `queue.write` | puts it before all the others, or after them: `to`, `first` or `last` |
| `DELETE /queue/places/{id}` | `queue.write` | takes a place or a turn away; what is on its way is not cut, and a console that asks again waits after the others |
| `PUT /queue/ranks/{kind}/{name}` | `queue.write` | has an `account`, by its name, or a `console`, by its id, always go before the others or after them: `rank`, `fast` or `last` |
| `DELETE /queue/ranks/{kind}/{name}` | `queue.write` | has it wait like everybody again |

A place whose turn just came can neither be moved nor have a pass: `409`, `conflict`. Who goes first is no right of an account, so these also work for one that is `protected`. Each gesture that changed something leaves a line in the journal.

## Change the settings

| Address | Right | What it does |
| --- | --- | --- |
| `PATCH /settings` | `settings.write` | changes the settings given, by topic: all of them or none; `confirm`, `dry_run` |
| `POST /backup` | `backup.run` | makes a backup now, on the bridge's machine |

```sh
curl -X PATCH -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"messages": {"days": 30}, "speed": {"line_mbps": 500}, "dry_run": true}' "$BRIDGE/settings"
```

```json
{"schema": 1, "changed": ["speed.line_mbps", "messages.days"], "erases": ["messages"], "dry_run": true, "applied": false}
```

| Topic | What a token reads and changes |
| --- | --- |
| `general` | `name`, `motd`, `announce`, `update_check`, `developer` |
| `about` | `provider`, `text` |
| `speed` | `hash_threads`, `remote_rate`, `compress_threads`, `low_disk_mb`, `line_mbps` |
| `offline` | `days` (0 to 30), `peers`: [while this bridge is down](mirrors.md#while-your-bridge-is-down) |
| `limits` | `total_mbps`, `hours` (`start`, `end`, `mbps`), `places` (by the name of the network), `account_mbps`, `console_mbps`, `shops_mbps` |
| `queue` | `mode`, `consoles`, `least_mbps`, `turn_minutes`, `keep_minutes`, `small_mib`, `small_percent`, `passes_a_week`, `pass_percent`, `tell_place` |
| `cache` | `enabled`, `gib`, `ahead`, `ahead_from`, `ahead_to` |
| `atlas` | `enabled`, `images`, `images_mib`, `nlib` (the eShop's description and screenshots, read at Nlib; off by default), `nlib_mib` |
| `mail` | `chosen_a_day`; `enabled` is only read |
| `integrations` | `metrics`; `mqtt` and `ntfy`, whether they are on, are only read |
| `feeds`, `requests`, `pickups` | `enabled` |
| `messages` | `enabled`, `rich`, `views`, `days` |
| `app_backups` | `enabled`, `size_mib`, `kept`, `device_mib`, `account_mib`, `account_kept` |
| `telemetry` | `enabled`, `sections`, `days`, `messages`, `history`, `history_days` |
| `rankings` | `enabled`, `lists`, `accounts`, `without` |
| `backup` | `enabled`, `every`, `hour`, `keep`, `app_backups` (whether a complete copy holds them) |

- **Only what is given changes.** `null` empties `motd`, `provider` or `text`,
  and nothing else takes it. The bounds are those of the pages; one value that is
  refused leaves everything as it was.
- **What erases something has to be named.** The change is refused
  (`to_confirm`) until `confirm` lists what `erases` says: `messages` (the older
  ones), `views` (who saw them), `telemetry`, `telemetry_sections`, `histories`,
  `older_histories`, `cache` (the games kept from the shops) or `archives` (the
  oldest backups). Ask with `dry_run` first: it says so and does nothing.
- **The bridge takes the change at once**, without a restart, and the streams of
  events start again. `applied` is false when it could not start with it: the
  change is saved, the bridge runs with the former settings, and the pages say why.
- **The pages can take it back**, as the last change made there. The journal has
  a line for it, with the name of the token. The same settings given again change
  nothing and leave no line.
- **A backup** goes in the folder of the scheduled ones, with or without a
  schedule, and is read back before it is kept. It is a [complete copy](administration.md#complete-copy) when the
  bridge has a recovery key (`complete`). The answer is a `202`; `GET
  /backup` says when it is done, and so does `backup` in
  [the stream](#follow-what-happens). It counts among the `keep` archives, and the
  oldest beyond that are deleted: there is one every ten minutes at most.

**What stays on the pages, and why.**

- **Who gets in, and how**: the open library, the local network, the pages of the
  accounts and the status page, the web sites that may get a list of games, the second factor, the operators, the sign-in, the
  API and its tokens. A token would open the door wider for whoever stole it, or
  shut you out; the pages ask for a password or a code again there, which a script
  cannot give. An answer does not even say how they are set.
- **Where the bridge writes, calls or sends people**: the folders, the sources, the
  addresses of the webhooks (how they do is [below](#follow-the-webhooks)), the broker of MQTT, the address of the alerts, the service of the
  e-mails and what their links start with, the logo and the addresses of the
  presentation. A link to reset a password must not be made to lead elsewhere.
- **Secrets**: no key, no password, and not the name of the variable that holds one.
- **The archive of a backup**, and going back to one: it holds the settings whole.
  Download it from the pages. So do the export, the import and *Undo*.

## Follow the webhooks

| Address | Right | What it does |
| --- | --- | --- |
| `GET /webhooks` | `settings.read` | The [webhooks](webhooks.md) and how each one does: `state`, since when, why (`problem`, `code`), what it took and lost over seven days, and `trouble` when somebody is to look at it |
| `GET /webhooks/{id}` | `settings.read` | One of them |
| `GET /webhooks/{id}/deliveries` | `settings.read` | What was sent to it, the latest first, with the tries and the next one |
| `POST /webhooks/{id}/test` | `webhooks.run` | Sends a test |
| `POST /webhooks/{id}/deliveries/{n}/again` | `webhooks.run` | Makes one call again now |
| `POST /webhooks/{id}/pause` | `webhooks.run` | Pauses it: what waits is given up |
| `POST /webhooks/{id}/resume` | `webhooks.run` | Turns it on again. One the bridge had [turned off](webhooks.md#when-the-bridge-turns-one-off) is sent a test at once, and nothing old |

No answer says where a webhook sends, not even its host, nor its secret, nor what a
receiver answered beyond the code. Adding one, changing its address and allowing a
machine of your network stay on the pages.

## What an answer never says

- **No path and no address**: a file has its name, its source and an id, and a
  source its id, its kind and what is wrong with it in a word (`problem`). The
  settings and the backups say no folder either.
- **Nobody's downloads**: the traffic is totals, without a machine.
- **The journal** names accounts, consoles and operators. The `detail` of a
  line is there only for the kinds whose detail the bridge writes itself; an
  error or a change of the settings has none.
- **The statistics** count the consoles whose user agreed to it, and nothing
  else. Under five consoles there is only `minimum`; a version, a model or an
  app that fewer than five have is counted in `others`, without its name.
- **What a console says of itself** (its games, its system, how long it is
  played): its user agreed to show it to who runs the server, not to a program.
  A message sent to consoles chosen that way is left out for the same reason.
- **Who does not say what they saw**: they are `unknown` among those who
  received a message, never `not_seen`.

**A member's token** reads the titles, the arrivals and the homebrew, as their
console would: what the bridge offers, under the strictest age limit there is on
the account or on any of its consoles, as a token does not say which console it
stands for ([the feeds](feeds.md) follow the same rule). It gets no source, no file name and nothing of what waits or is left
out, and the filters `source` and `state` are refused. It also reads, makes and
withdraws the game requests of its account, and nothing else of the people.

## On a big bridge

The time of one request over HTTP, on a machine with four cores, with 5 000
titles and 50 journal lines per console (`tools/bench_api.py`, 2026-12-24;
pages of 500, middle of twelve requests):

| Consoles | 100 | 200 | 500 | 1 000 | 2 000 |
| --- | --- | --- | --- | --- | --- |
| `/library/titles` | 9 ms | 10 ms | 10 ms | 10 ms | 12 ms |
| `/journal` | 5 ms | 5 ms | 5 ms | 6 ms | 6 ms |
| `/statistics` | 2 ms | 2 ms | 2 ms | 3 ms | 5 ms |
| `/statistics/days`, 400 days | 10 ms | 10 ms | 10 ms | 10 ms | 11 ms |
| `/traffic`, 90 days | 4 ms | 6 ms | 14 ms | 26 ms | 53 ms |
| `/accounts` | 3 ms | 4 ms | 9 ms | 14 ms | 23 ms |
| `/devices` | 3 ms | 4 ms | 8 ms | 11 ms | 18 ms |
| `/requests`, two per console | 3 ms | 4 ms | 7 ms | 11 ms | 20 ms |
| `/messages`, ten per console | 7 ms | 7 ms | 7 ms | 9 ms | 9 ms |

With eight requests at once, each takes about ten times as long. What weighs
is the library: with 50 000 titles and 1 500 consoles a page of titles takes
30 ms (76 ms for a member with an age limit), and up to two seconds while the
bridge reads its library again. The first list after a start takes six.

The writes answer without waiting for the work they start: asking for the hashes
of 500 titles again, or of a whole source, takes 20 ms, and 300 ms just after the
library changed. Deleting a file reads the folder again before it answers: 240 to
290 ms. Both with 3 000 titles (5 000 files) and 1 500 consoles, and more as the
folder grows. With 2 000 consoles, a gesture on 500 accounts or consoles takes 1
to 2 seconds, and 200 invitations half a second.

1 000 answers to game requests, of 1 000 accounts whose consoles are all
connected, take 1.3 seconds with 4 000 requests kept, and 500 take 0.6; the last
console has heard of its own by then, and another request waits 80 ms at most
(`tools/bench_answers.py`, 2026-12-24). A webhook gets them as one event, whose
`count` is right and whose `items` are the first 50.

## The arrival folder

With an [`[inbox]` table](sources.md#the-arrival-folder) in the settings; else both answer `409 turned_off`. Files are told by their names, never by where they are.

| Address | Right | What it does |
| --- | --- | --- |
| `GET /library/inbox` | `inbox.read` | `waiting` and `waiting_files`, `problem` when nothing moves, and the moves, the last first (1000 at most): `number`, `kind` (`filed`, `aside`), `state` (`returning` and `returned` for what was put back to be looked at again), `why`, `checked`, `title_id`, `files` |
| `POST /library/inbox/{number}/undo` | `inbox.undo` | puts a filed file aside again (`_a-voir`); `409` when that cannot be done safely |

## Follow what happens

```sh
curl -N -H "Authorization: Bearer $TOKEN" "http://bridge.lan:8080/api/bridge/v1/events?types=source,backup.failed"
```

The answer is a stream of
[server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html)
that does not end: the same events as the [webhooks](webhooks.md#the-events),
for a program that cannot be called. No webhook needs to exist.

```
id: 5f0c1be2a97d-41
event: source.down
data: {"schema":1,"type":"source.down","timestamp":"2026-12-24T12:00:00Z","bridge":{…},"data":{"count":1,"items":[{"source":"games"}]}}
```

- `types` names events or whole families, with commas. Without it, a stream
  has all that the token may have. Events of a type are gathered for ten
  seconds, as for a webhook.
- `ready` comes first, and again now and then: it gives the types of the
  stream and an `id` to keep, nothing else. Lines that begin with `:` are signs
  of life, every 15 seconds at most.
- **After a cut**, send the last `id` back in `Last-Event-ID`: what came
  since follows, nothing missing and nothing twice. Most libraries do it by
  themselves. The bridge keeps seven days or 100,000 events. An id older than
  that, or from before the API was last turned off, answers `410`: read again
  what you follow, then connect without it.
- The bridge ends a stream when the token is revoked or expires (within a
  second), when the settings change, or when nothing of what it sent was read
  for 30 seconds. A last `:` line says why.
- A token has 4 streams at once, and a fifth takes the place of the oldest.
  There are 100 in all; one more answers `429`.

| Right | Events it opens |
| --- | --- |
| `status.read` | `source`, `task`, `mirror`, `backup`, and of `bridge`: `started`, `update_available`, `health_changed` |
| `library.read` | `library`, `homebrew` |
| `requests.read` | `request` |
| `people.read` | `pairing`, `device`, `account` |
| `inbox.read` | `inbox` |
| `messages.read` | `message` (that there is one, never its text) |
| `settings.read` | `bridge.settings_changed`, `bridge.webhook_off` |
| `journal.read` | `bridge.signin_blocked`, `bridge.token_created`, `bridge.token_revoked` |

A member's token opens no stream.

While the API is on, every event is kept for those seven days, and some name
an account or a device. An account that is deleted is taken out of them.
Behind a reverse proxy, let the answer through as it comes (nginx does, told
by a header) and allow a minute without data.

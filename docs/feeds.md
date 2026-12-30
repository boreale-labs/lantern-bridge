<!--
SPDX-FileCopyrightText: 2026 JigSawFr
SPDX-License-Identifier: MIT
-->

# RSS feeds

A person can follow the server in the feed reader they already use: what comes to the library, the answers to the games they asked for, and when the server is in maintenance. An operator can follow [what needs attention](#what-needs-attention). Off by default: turn it on in *Settings › RSS feeds*, or in `config.toml`:

```toml
[feeds]
enabled = true
```

The people's feeds also need [the accounts' own pages](administration.md#the-accounts-own-pages), where they make them. The operators' feed does not.

## Making one

On *My account › My RSS feeds* (`/account/feeds`), choose a feed and copy its address into the feed reader:

- **New in the library**: the new games, updates and DLC, or only some of these. What comes for one game within an hour is one entry.
- **Answers to my requests**: a game that was asked for is there, or the request was declined, with the reason given.
- **Maintenance of the server**: one entry for each [maintenance](administration.md#maintenance), from when people are told of it until thirty days after it. Its title and its hours change with it: planned, under way, over or called off.

An account has five feeds at most. The address is shown once. *New address* replaces it: the old one stops at once, and the reader that gets the new one shows nothing twice. A feed is written in the language the page had when its address was made. Ten minutes after the sign-in, making or renewing an address asks for the password or the code again.

## Who can read it

A feed reader cannot sign in, so the address is the secret: `https://<server>/feeds/<43 random characters>.atom`. Whoever has it reads that feed, and nothing else: no file, no picture, no API. The links lead to the account's pages, which ask to sign in.

- **The strictest age limit counts**: the one of the account, or of any of its consoles. An address does not say which console it stands for, so a feed shows only what every one of them would. The [API's tokens](api.md) of a member follow the same rule. When a child's console is on a parent's account, the parent's feed hides what that console hides: give the child an account of their own.
- A frozen or deleted account, a right taken away, or feeds turned off: the address answers `404` at once, as an address that never was.
- The bridge keeps only a hash of the address, in `feeds.sqlite3`, which is not in [the backup](administration.md#backup): after a restore on another machine, everyone makes their feeds again.
- The address is in no log of the bridge, nor in its activity, its diagnostic or [the copy of an account's data](account-export.md).
- Over a network, a feed answers over HTTPS only.

**The log of a reverse proxy is another matter**: most write the path of every request, so the addresses of the feeds too. Leave `/feeds/` out of it. With nginx:

```nginx
location /feeds/ {
    access_log off;
    proxy_pass http://127.0.0.1:8080;   # and the same proxy_set_header lines as for /
}
```

An online reader (one that runs on somebody else's server) sees the names of the games, and reaches the bridge only if it answers from the internet. A reader on the same network needs neither.

## What needs attention

On *My account › Alerts by e-mail and RSS* (`/admin/me/feed`), an administrator makes the feed of what the home page of the administration would show them: a source that does not answer, a certificate that changed, a backup that failed or is missing, a disk nearly full, alerts or e-mails that do not leave, consoles, requests and messages that wait, API tokens that end soon, a newer version. Each operator has one, whatever their role.

- **One entry for each problem**, however long it lasts and however often the bridge meets it. Its title starts with *Over:* once the problem is gone, and its text says how long it lasted. It ends five minutes after it was last met; one that comes back within the hour goes on in the same entry.
- What waits for somebody is one entry with a number, for three requests or for a thousand. A number that moves does not mark the entry as new.
- **It names no person, no console and no game**, and holds no path, address or error. It gives the names of your sources, as you wrote them. For the rest, its links lead to the administration, which asks to sign in.
- It follows the role of its operator at each reading: an observer is not told of the requests that wait, and an operator who was removed has no feed any more. One who comes from a proxy or a provider keeps it for 30 days after their last sign-in.
- It answers where the administration does. While that is [the local network only](administration.md), an online reader does not reach it.

The problems are kept in `problems.sqlite3`, for the bridge's user only: 30 days after their end, and not in the backup.

## Ending a feed

Its person does it on their own page. *Settings › RSS feeds* lists everybody's, the operators' included, with when each address was made and the day it was last read, never the address itself: *Delete* stops one at once, for example when an address got out. The journal has a line for each feed that is made or deleted.

## For a feed reader

The documents are Atom 1.0 (RFC 4287), which every reader takes, with fifty entries at most. An entry keeps its `id` when it changes, for example when a DLC joins a game that just came. What left the library leaves the feed, and a problem leaves it 30 days after its end. `rel="self"` is left out on purpose, as it would write the secret in the document: a validator says it is recommended.

An answer may be kept for fifteen minutes, and carries an `ETag`: a reader that sends it back gets a `304` without a body when nothing changed. One feed can be read 60 times in ten minutes; past that, `429` with `Retry-After`.

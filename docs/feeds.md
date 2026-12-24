<!--
SPDX-FileCopyrightText: 2026 JigSawFr
SPDX-License-Identifier: MIT
-->

# RSS feeds

A person can follow the server in the feed reader they already use: what comes to the library, and the answers to the games they asked for. Off by default: turn it on in *Settings › RSS feeds*, or in `config.toml`:

```toml
[feeds]
enabled = true
```

It also needs [the accounts' own pages](administration.md#the-accounts-own-pages), where people make their feeds.

## Making one

On *My account › My RSS feeds* (`/account/feeds`), choose a feed and copy its address into the feed reader:

- **New in the library**: the new games, updates and DLC, or only some of these. What comes for one game within an hour is one entry.
- **Answers to my requests**: a game that was asked for is there, or the request was declined, with the reason given.

An account has five feeds at most. The address is shown once. *New address* replaces it: the old one stops at once, and the reader that gets the new one shows nothing twice. A feed is written in the language the page had when its address was made. Ten minutes after the sign-in, making or renewing an address asks for the password or the code again.

## Who can read it

A feed reader cannot sign in, so the address is the secret: `https://<server>/feeds/<43 random characters>.atom`. Whoever has it reads that feed, and nothing else: no file, no picture, no API. The links lead to the account's pages, which ask to sign in.

- A feed shows what its person sees on their consoles. The age limit of the account applies, and so does the limit of the consoles when each one has one.
- A frozen or deleted account, a right taken away, or feeds turned off: the address answers `404` at once, as an address that never was.
- The bridge keeps only a hash of the address, in `feeds.sqlite3`, which is not in [the backup](administration.md#backup): after a restore on another machine, people make their feeds again.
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

## For a feed reader

The documents are Atom 1.0 (RFC 4287), which every reader takes, with fifty entries at most. An entry keeps its `id` when it changes, for example when a DLC joins a game that just came. What left the library leaves the feed. `rel="self"` is left out on purpose, as it would write the secret in the document: a validator says it is recommended.

An answer may be kept for fifteen minutes, and carries an `ETag`: a reader that sends it back gets a `304` without a body when nothing changed. One feed can be read 60 times in ten minutes; past that, `429` with `Retry-After`.
